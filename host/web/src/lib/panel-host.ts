import { device } from "#core/contract.ts";
import type { FileEntry } from "#core/bundle.ts";
import type { Manifest } from "#core/mod/manifest.ts";

export interface PanelVideo {
  send(bytes: Uint8Array): Promise<void>;
  recv(): Promise<Uint8Array>;
  close(): Promise<void>;
}

/** One captured frame as it moves to a panel: an ImageBitmap crosses into the panel's sandbox even
 * when the browser runs that in another process, where a VideoFrame can't be cloned. */
export interface PanelFrame {
  image: ImageBitmap;
  timestamp: number;            // µs, the VideoFrame's
}

/** A screen share the app opened for a panel; it reads a frame only when the panel asks for one. */
export interface PanelCaptureSource {
  frames: ReadableStream<PanelFrame>;
  frameRate: number | null;
  width: number | null;
  height: number | null;
  readonly active: boolean;
  stop(): void;
}

export interface PanelOperations {
  readAsset(path: string): Promise<Uint8Array>;
  getStatus(): Promise<{ installed: boolean; version: string; running: boolean }>;
  getConfig(): Promise<Record<string, string>>;
  setConfig(values: Record<string, string>): Promise<void>;
  readData(slot: string, limit: number): Promise<Uint8Array | null>;
  writeData(slot: string, bytes: Uint8Array): Promise<void>;
  removeData(slot: string): Promise<void>;
  readFile(path: string, limit: number): Promise<Uint8Array>;
  getPreference(key: string): Promise<string | null>;
  setPreference(key: string, value: string): Promise<void>;
  requestRestart(): Promise<boolean>;
  launch(index: number, args: string[]): Promise<void>;
  openVideo(): Promise<PanelVideo>;
  openCapture(options: { fps: number; width: number; height: number }): Promise<PanelCaptureSource>;
}

/** The browser's screen picker, for a panel: a panel's sandbox has no origin, and Chromium refuses
 * getDisplayMedia there ("Invalid security origin"); a MediaStreamTrack can't be transferred to it
 * (DataCloneError), so its frames go one at a time (PanelFrame). */
export async function openScreenCapture({ fps, width, height }: { fps: number; width: number; height: number }): Promise<PanelCaptureSource> {
  const Processor = (globalThis as unknown as {
    MediaStreamTrackProcessor?: new (init: { track: MediaStreamTrack }) => { readable: ReadableStream<VideoFrame> };
  }).MediaStreamTrackProcessor;
  if (!Processor || !navigator.mediaDevices?.getDisplayMedia)
    throw new Error("this browser can't share a screen with a mod's panel: use Chrome or Edge on a computer");
  const media = await navigator.mediaDevices.getDisplayMedia({
    video: { frameRate: { ideal: fps, max: fps }, width: { ideal: width }, height: { ideal: height } }, audio: false,
  });
  const stop = () => media.getTracks().forEach((track) => track.stop());
  const track = media.getVideoTracks()[0];
  if (!track) { stop(); throw new Error("the screen share has no video"); }
  try { track.contentHint = "motion"; } catch { /* not supported */ }
  let source: ReadableStreamDefaultReader<VideoFrame>;
  try { source = new Processor({ track }).readable.getReader(); }
  catch (error) { stop(); throw error; }
  // no read ahead (high-water mark 0): the processor keeps only the newest frames, so a frame is
  // taken when the panel can use it and is never older than the capture's own buffer
  const frames = new ReadableStream<PanelFrame>({
    async pull(controller) {
      const { value, done } = await source.read();
      if (done) { controller.close(); return; }
      try { controller.enqueue({ image: await createImageBitmap(value), timestamp: value.timestamp }); }
      finally { value.close(); }
    },
    cancel: (reason) => source.cancel(reason),
  }, { highWaterMark: 0 });
  const settings = track.getSettings();
  return {
    frames, frameRate: settings.frameRate ?? null, width: settings.width ?? null, height: settings.height ?? null,
    get active() { return track.readyState === "live"; },
    stop,
  };
}

/** A result whose objects move to the panel instead of being copied (a MessagePort can't be copied);
 * `cancel` undoes it if the panel never receives it. */
export class PanelTransfer {
  constructor(readonly value: unknown, readonly list: Transferable[], readonly cancel: () => void) {}
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === "object" && !Array.isArray(value);
const has = (value: object, key: string) => Object.hasOwn(value, key);
const MAX_PENDING = 8;
const MAX_VIDEO_BYTES = 4 * 1024 * 1024;
const MAX_PREFERENCES_LENGTH = 4096;
const PREFERENCE_KEY = /^[a-zA-Z0-9_-]{1,64}$/;
const whole = (value: unknown, min: number, max: number): value is number =>
  typeof value === "number" && Number.isSafeInteger(value) && value >= min && value <= max;

const MAX_FRAME_CREDIT = 2;

/** Frames to a panel's capture port: one for each "pull" it sends (at most MAX_FRAME_CREDIT ahead),
 * then "end" when the share ends. Returns what ends it early. */
function sendFrames(frames: ReadableStream<PanelFrame>, port: MessagePort): () => void {
  const reader = frames.getReader();
  let credit = 0, sending = false, ended = false;
  const end = () => {
    if (ended) return;
    ended = true;
    reader.cancel().catch(() => {});
    try { port.postMessage({ type: "end" }); } catch { /* closed */ }
    port.close();
  };
  const send = async () => {
    if (sending) return;
    sending = true;
    try {
      while (credit > 0 && !ended) {
        const { value, done } = await reader.read();
        if (done) { end(); break; }
        if (ended) { value.image.close(); break; }
        credit--;
        try { port.postMessage({ type: "frame", image: value.image, timestamp: value.timestamp }, [value.image]); }
        catch (error) { value.image.close(); throw error; }
      }
    } catch { end(); }
    finally { sending = false; }
  };
  port.onmessage = (event: MessageEvent<unknown>) => {
    if (isRecord(event.data) && event.data.type === "pull" && credit < MAX_FRAME_CREDIT) { credit++; void send(); }
  };
  port.start();
  return end;
}

export class PanelPreferences {
  private readonly storageKey: string;

  constructor(private readonly storage: Storage, id: string) {
    this.storageKey = `rotorlink.panel.${id}.preferences`;
  }

  private read(): Record<string, string> {
    const raw = this.storage.getItem(this.storageKey);
    if (raw === null) return {};
    if (raw.length > MAX_PREFERENCES_LENGTH) throw new Error("panel preferences exceed size limit");
    const value: unknown = JSON.parse(raw);
    if (!isRecord(value)) throw new Error("invalid panel preferences");
    const entries: [string, string][] = [];
    for (const [key, item] of Object.entries(value)) {
      if (!PREFERENCE_KEY.test(key) || typeof item !== "string" || item.length > 1024)
        throw new Error("invalid panel preferences");
      entries.push([key, item]);
    }
    return Object.fromEntries(entries);
  }

  get(key: string): string | null {
    const values = this.read();
    return has(values, key) ? values[key] : null;
  }

  set(key: string, value: string): void {
    const values = this.read();
    const raw = JSON.stringify({ ...values, [key]: value });
    if (raw.length > MAX_PREFERENCES_LENGTH) throw new Error("panel preferences exceed size limit");
    this.storage.setItem(this.storageKey, raw);
  }
}

export function installedPanelAsset(id: string, files: FileEntry[], path: string): FileEntry | undefined {
  if (!path.startsWith("assets/") || path.length > device.limits.max_path ||
      !/^[A-Za-z0-9._/-]+$/.test(path) ||
      path.split("/").some((part) => !part || part === "." || part === "..")) return undefined;
  return files.find((file) => file.path === `mods/${id}/${path}` &&
    file.size <= device.limits.ram_bytes && file.mode === "0644" && file.label === "file");
}

/** The panel operations of one installed mod, scoped to its manifest; panels may use all of them. */
export class PanelSession {
  private closed = false;
  private video: PanelVideo | null = null;
  private videoOpening = false;
  private videoOpened: Promise<void> | null = null;
  private videoClosing: Promise<void> | null = null;
  private videoStop: Promise<void> | null = null;
  private videoCancel = false;
  private closing: Promise<void> | null = null;
  private videoReading = false;
  private videoWriting = false;
  private capture: PanelCaptureSource | null = null;
  private captureEnd: (() => void) | null = null;
  private captureOpening = false;

  constructor(
    private readonly manifest: Manifest,
    private readonly ops: PanelOperations,
  ) {}

  private slot(value: unknown): { name: string; max: number } {
    if (typeof value !== "string" || !this.manifest.data || !has(this.manifest.data, value))
      throw new Error("unknown data slot");
    const slot = this.manifest.data[value];
    const max = Math.floor(slot.max_kb * 1024);
    if (!Number.isFinite(slot.max_kb) || max < 1 ||
        max > device.limits.ram_bytes ||
        slot.file === "." || slot.file === "..")
      throw new Error("invalid data slot");
    return { name: value, max };
  }

  async request(method: string, params: unknown): Promise<unknown> {
    // a panel's teardown may still close its video after the session ended; everything else is refused
    if (this.closed) {
      if (method === "video.close" || method === "capture.close") return null;
      throw new Error("panel closed");
    }
    if (!isRecord(params)) throw new Error("invalid request parameters");
    switch (method) {
      case "asset.get":
        if (typeof params.path !== "string" || params.path.length > device.limits.max_path)
          throw new Error("invalid panel asset path");
        return this.ops.readAsset(params.path);
      case "status.get":
        return this.ops.getStatus();
      case "config.get":
        return this.ops.getConfig();
      case "config.set": {
        if (!isRecord(params.values)) throw new Error("invalid config values");
        const values: Record<string, string> = {};
        for (const [key, value] of Object.entries(params.values)) {
          if (!this.manifest.config || !has(this.manifest.config, key) ||
              typeof value !== "string" || value.length > 1024 || /[\r\n\0]/.test(value))
            throw new Error("invalid config value");
          values[key] = value;
        }
        if (!Object.keys(values).length) throw new Error("no config values");
        await this.ops.setConfig(values);
        return null;
      }
      case "data.get": {
        const slot = this.slot(params.slot);
        const bytes = await this.ops.readData(slot.name, slot.max);
        if (bytes && bytes.byteLength > slot.max) throw new Error("data exceeds slot limit");
        return bytes;
      }
      case "data.set": {
        const slot = this.slot(params.slot);
        if (!(params.bytes instanceof Uint8Array) || params.bytes.byteLength > slot.max)
          throw new Error("invalid data payload");
        await this.ops.writeData(slot.name, params.bytes);
        return null;
      }
      case "data.remove":
        await this.ops.removeData(this.slot(params.slot).name);
        return null;
      case "file.get": {
        const path = params.path;
        if (typeof path !== "string" || path.length > device.limits.max_path ||
            !path.startsWith("/") || path.includes("\0") ||
            path.slice(1).split("/").some((part) => !part || part === "." || part === ".."))
          throw new Error("invalid file path");
        const bytes = await this.ops.readFile(path, device.limits.ram_bytes);
        if (!(bytes instanceof Uint8Array) || bytes.byteLength > device.limits.ram_bytes)
          throw new Error("file exceeds size limit");
        return bytes;
      }
      case "preference.get":
        if (typeof params.key !== "string" || !PREFERENCE_KEY.test(params.key))
          throw new Error("invalid preference key");
        return this.ops.getPreference(params.key);
      case "preference.set":
        if (typeof params.key !== "string" || !PREFERENCE_KEY.test(params.key) ||
            typeof params.value !== "string" || params.value.length > 1024)
          throw new Error("invalid preference");
        await this.ops.setPreference(params.key, params.value);
        return null;
      case "restart.request":
        return this.ops.requestRestart();
      case "launch": {
        if (!Number.isSafeInteger(params.index) || typeof params.index !== "number" ||
            params.index < 0 || params.index >= (this.manifest.menu?.length ?? 0) ||
            !Array.isArray(params.args) || params.args.length > 8 ||
            params.args.some((arg) => typeof arg !== "string" || !/^[A-Za-z0-9._,:=/+-]{1,64}$/.test(arg)))
          throw new Error("invalid launch request");
        await this.ops.launch(params.index, params.args);
        return null;
      }
      case "video.open": {
        if (this.video || this.videoOpening || this.videoStop) throw new Error("video already open");
        this.videoOpening = true;
        let finished!: () => void;
        this.videoOpened = new Promise((resolve) => { finished = resolve; });
        try {
          const video = await this.ops.openVideo();
          if (this.closed || this.videoCancel) { await this.releaseVideo(video); throw new Error("video opening cancelled"); }
          this.video = video;
        } finally { this.videoOpening = false; finished(); }
        return null;
      }
      case "video.send": {
        if (!this.video || this.videoWriting) throw new Error("video not open or write pending");
        if (!(params.bytes instanceof Uint8Array) || params.bytes.byteLength > MAX_VIDEO_BYTES)
          throw new Error("invalid video payload");
        this.videoWriting = true;
        try { await this.video.send(params.bytes); } finally { this.videoWriting = false; }
        return null;
      }
      case "video.recv": {
        if (!this.video || this.videoReading) throw new Error("video not open or read pending");
        this.videoReading = true;
        try {
          const bytes = await this.video.recv();
          if (bytes.byteLength > MAX_VIDEO_BYTES) throw new Error("video response too large");
          return bytes;
        } finally { this.videoReading = false; }
      }
      case "video.close":
        await this.stopVideo();
        return null;
      case "capture.open": {
        const { fps, width, height } = params;
        if (!whole(fps, 1, 240) || !whole(width, 16, 7680) || !whole(height, 16, 4320))
          throw new Error("invalid capture request");
        if (this.captureOpening || this.capture?.active) throw new Error("screen share already open");
        this.stopCapture();                                 // one the user ended: let go of its port
        this.captureOpening = true;
        try {
          const capture = await this.ops.openCapture({ fps, width, height });
          if (this.closed) { capture.stop(); throw new Error("panel closed"); }
          const channel = new MessageChannel();
          this.capture = capture;
          this.captureEnd = sendFrames(capture.frames, channel.port1);
          return new PanelTransfer({
            frames: channel.port2, frameRate: capture.frameRate, width: capture.width, height: capture.height,
            timeOrigin: performance.timeOrigin,
          }, [channel.port2], () => this.stopCapture());
        } finally { this.captureOpening = false; }
      }
      case "capture.close":
        this.stopCapture();
        return null;
      default:
        throw new Error("unknown panel operation");
    }
  }

  private stopCapture(): void {
    const capture = this.capture, end = this.captureEnd;
    this.capture = null; this.captureEnd = null;
    end?.();
    capture?.stop();
  }

  private async releaseVideo(video: PanelVideo): Promise<void> {
    const closing = video.close();
    this.videoClosing = closing;
    try { await closing; } finally { if (this.videoClosing === closing) this.videoClosing = null; }
  }

  private stopVideo(): Promise<void> {
    if (this.videoStop) return this.videoStop;
    this.videoCancel = true;
    const stop = (async () => {
      await this.videoOpened;
      const video = this.video;
      this.video = null;
      if (video) await this.releaseVideo(video);
      if (this.videoClosing) await this.videoClosing;
    })();
    this.videoStop = stop;
    return stop.finally(() => {
      if (this.videoStop === stop) this.videoStop = null;
      this.videoCancel = false;
    });
  }

  close(): Promise<void> {
    if (this.closing) return this.closing;
    this.closed = true;
    this.stopCapture();
    this.closing = this.stopVideo();
    return this.closing;
  }
}

/** One port belongs to one installed release and never receives a Device or USBDevice. */
export class PanelHost {
  private closed = false;
  private closing: Promise<void> | null = null;
  private pending = new Set<number>();
  private readonly session: PanelSession;

  constructor(
    private readonly port: MessagePort,
    manifest: Manifest,
    ops: PanelOperations,
    private readonly onclose?: () => void,
  ) {
    this.session = new PanelSession(manifest, ops);
    port.onmessage = (event: MessageEvent<unknown>) => { void this.receive(event.data); };
    port.start();
  }

  private async receive(message: unknown): Promise<void> {
    if (this.closed || !isRecord(message) || message.version !== 1 ||
        !Number.isSafeInteger(message.id) || typeof message.id !== "number" || message.id < 1 ||
        typeof message.method !== "string" || message.method.length > 32) return;
    const id = message.id;
    if (message.method === "panel.close") {
      try { await this.close(); }
      catch (error) { console.error("panel close failed", error); }
      return;
    }
    if (this.pending.has(id)) return;
    if (this.pending.size >= MAX_PENDING) {
      this.port.postMessage({ version: 1, id, ok: false, error: "too many requests" });
      return;
    }
    this.pending.add(id);
    try {
      const result = await this.session.request(message.method, message.params);
      if (result instanceof PanelTransfer) {
        if (this.closed) { result.cancel(); return; }
        try { this.port.postMessage({ version: 1, id, ok: true, result: result.value }, result.list); }
        catch (error) { result.cancel(); throw error; }
      } else if (!this.closed) {
        if (result instanceof Uint8Array) {
          const bytes = new Uint8Array(result);
          this.port.postMessage({ version: 1, id, ok: true, result: bytes }, [bytes.buffer]);
        } else this.port.postMessage({ version: 1, id, ok: true, result });
      }
    } catch (error) {
      if (!this.closed) this.port.postMessage({ version: 1, id, ok: false, error: error instanceof Error ? error.message : String(error) });
    } finally { this.pending.delete(id); }
  }

  close(): Promise<void> {
    if (this.closing) return this.closing;
    this.closed = true;
    this.port.close();
    this.onclose?.();
    this.closing = this.session.close();
    return this.closing;
  }
}
