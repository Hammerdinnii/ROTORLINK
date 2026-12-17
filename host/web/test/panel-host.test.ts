import assert from "node:assert/strict";
import { test } from "node:test";
import { validateManifest } from "../../core/src/mod/manifest.ts";
import { device } from "../../core/src/contract.ts";
import {
  installedPanelAsset, PanelHost, PanelPreferences, type PanelCaptureSource, type PanelFrame, type PanelOperations, type PanelVideo,
} from "../src/lib/panel-host.ts";
import { panelDocument, panelHeight } from "../src/lib/panel-frame.ts";

test("panel height messages are scoped to the current frame and bounded", () => {
  const source = {} as Window;
  const event = (data: unknown, from = source) => ({ source: from, data }) as MessageEvent<unknown>;
  assert.equal(panelHeight(event({ type: "rotorlink-panel-height", height: 420.1 }), source), 421);
  assert.equal(panelHeight(event({ type: "rotorlink-panel-height", height: 0 }), source), 1);
  for (const height of [-1, Infinity, NaN, 1_000_001, "500"])
    assert.equal(panelHeight(event({ type: "rotorlink-panel-height", height }), source), null);
  assert.equal(panelHeight(event({ type: "other", height: 500 }), source), null);
  assert.equal(panelHeight(event({ type: "rotorlink-panel-height", height: 500 }, {} as Window), source), null);
  assert.equal(panelHeight(event({ type: "rotorlink-panel-height", height: 500 }), null), null);
});

test("panel document keeps the doctype and safely embeds host styles", () => {
  const html = '<!doctype html><html><head></head><body><p>panel</p></body></html>';
  const result = panelDocument(html, 'p::after { content: "</script>"; }');
  assert.match(result, /^<!doctype html><script>/);
  assert.ok(result.endsWith(html.slice("<!doctype html>".length)));
  assert.equal((result.match(/<\/script>/gi) ?? []).length, 1);
  assert.ok(result.includes("\\u003c/script>"));
  assert.ok(panelDocument("<div>panel</div>", "").endsWith("<div>panel</div>"));
});

function fixture(openVideo?: () => Promise<PanelVideo>, readFile?: (path: string) => Promise<Uint8Array>,
  getPreference?: (key: string) => Promise<string | null>, restartApproved = false, onclose?: () => void,
  openCapture?: PanelOperations["openCapture"]) {
  const manifest = validateManifest({
    schema: 3, id: "alpha", name: "Alpha", version: "1.0.0", summary: "test",
    platforms: { zv902: "1.0.1600" },
    sdk: "^1.0.0", build: { bins: { tool: { src: ["main.c"] } } },
    menu: [{ label: "Tool", run: "tool" }],
    config: { value: { type: "string", label: "Value", default: "" } },
    data: {
      image: { label: "Image", accept: "image/*", file: "image.jpg", max_kb: 1 },
      small: { label: "Small", accept: "application/octet-stream", file: "small.bin", max_kb: 0.5 },
    },
    web: { panel: "web/Panel.svelte" },
  });
  const calls: string[] = [];
  let releaseRead: ((bytes: Uint8Array) => void) | undefined;
  const ops: PanelOperations = {
    readAsset: async () => new Uint8Array([3]),
    getStatus: async () => ({ installed: true, version: "1.0.0", running: true }),
    getConfig: async () => ({ value: "saved" }),
    setConfig: async (values) => { calls.push(`config:${values.value}`); },
    readData: async () => new Uint8Array([1, 2]),
    writeData: async (slot) => { calls.push(`write:${slot}`); },
    removeData: async (slot) => { calls.push(`remove:${slot}`); },
    readFile: readFile ?? (async (path) => { calls.push(`read:${path}`); return new Uint8Array([1, 2]); }),
    getPreference: getPreference ?? (async (key) => { calls.push(`get:${key}`); return "nv12"; }),
    setPreference: async (key, value) => { calls.push(`set:${key}:${value}`); },
    requestRestart: async () => { calls.push("restart"); return restartApproved; },
    launch: async (index, args) => { calls.push(`launch:${index}:${args.join(",")}`); },
    openVideo: openVideo ?? (async () => ({
      send: async () => { calls.push("send"); },
      recv: async () => new Promise<Uint8Array>((resolve) => { releaseRead = resolve; }),
      close: async () => { calls.push("close"); },
    })),
    openCapture: openCapture ?? (async () => { throw new Error("no screen in this test"); }),
  };
  const channel = new MessageChannel();
  const host = new PanelHost(channel.port1, manifest, ops, onclose);
  let next = 1;
  const request = (method: string, params: object = {}) => new Promise<Record<string, unknown>>((resolve, reject) => {
    const id = next++;
    const timer = setTimeout(() => {
      channel.port2.removeEventListener("message", listener);
      channel.port2.close();
      reject(new Error(`panel request timed out: ${method}`));
    }, 5000);
    const listener = (event: MessageEvent<Record<string, unknown>>) => {
      if (event.data.id === id) { clearTimeout(timer); channel.port2.removeEventListener("message", listener); resolve(event.data); }
    };
    channel.port2.addEventListener("message", listener);
    channel.port2.start();
    channel.port2.postMessage({ version: 1, id, method, params });
  });

  return { host, port: channel.port2, calls, request, releaseRead: () => releaseRead?.(new Uint8Array([7])) };
}

test("panel preferences validate requests and propagate storage failures", async () => {
  const f = fixture();
  const failed = fixture(undefined, undefined, async () => { throw new Error("storage denied"); });
  try {
    assert.equal((await f.request("preference.get", { key: "../other" })).ok, false);
    assert.equal((await f.request("preference.set", { key: "format", value: "x".repeat(1025) })).ok, false);
    assert.equal((await f.request("preference.get", { key: "format" })).result, "nv12");
    assert.equal((await f.request("preference.set", { key: "format", value: "h264" })).ok, true);
    assert.deepEqual(f.calls, ["get:format", "set:format:h264"]);
    assert.match(String((await failed.request("preference.get", { key: "format" })).error), /storage denied/);
  } finally {
    for (const panel of [f, failed]) { await panel.host.close(); panel.port.close(); }
  }
});

test("panel restart returns whether the user approved it", async () => {
  const cancelled = fixture();
  const approved = fixture(undefined, undefined, undefined, true);
  try {
    assert.equal((await cancelled.request("restart.request")).result, false);
    assert.equal((await approved.request("restart.request")).result, true);
  } finally {
    for (const panel of [cancelled, approved]) { await panel.host.close(); panel.port.close(); }
  }
});

test("browser preferences persist per mod and reject oversized or corrupt storage", () => {
  const values = new Map<string, string>();
  const storage: Storage = {
    get length() { return values.size; },
    clear: () => values.clear(),
    getItem: (key) => values.get(key) ?? null,
    key: (index) => [...values.keys()][index] ?? null,
    removeItem: (key) => { values.delete(key); },
    setItem: (key, value) => { values.set(key, value); },
  };
  const first = new PanelPreferences(storage, "alpha");
  const second = new PanelPreferences(storage, "beta");
  first.set("format", "nv12");
  first.set("__proto__", "safe");
  assert.equal(new PanelPreferences(storage, "alpha").get("format"), "nv12");
  assert.equal(first.get("__proto__"), "safe");
  assert.equal(second.get("format"), null);
  first.set("a", "x".repeat(1024));
  first.set("b", "x".repeat(1024));
  first.set("c", "x".repeat(1024));
  assert.throws(() => first.set("d", "x".repeat(1024)), /size limit/);
  values.set("rotorlink.panel.alpha.preferences", '{"format":1}');
  assert.throws(() => first.get("format"), /invalid panel preferences/);
});

test("panel file reads validate paths and bounds and report device errors", async () => {
  const panel = fixture();
  const oversized = fixture(undefined, async () => new Uint8Array(device.limits.ram_bytes + 1));
  const failed = fixture(undefined, async () => { throw new Error("device read failed"); });
  try {
    for (const path of ["relative", "/data/../vendor/x", "/data//x", "/data/x\0", "/"])
      assert.equal((await panel.request("file.get", { path })).ok, false);
    assert.deepEqual(panel.calls, []);
    assert.deepEqual((await panel.request("file.get", { path: "/system/example" })).result, new Uint8Array([1, 2]));
    assert.deepEqual(panel.calls, ["read:/system/example"]);
    assert.match(String((await oversized.request("file.get", { path: "/data/x" })).error), /size limit/);
    assert.match(String((await failed.request("file.get", { path: "/data/x" })).error), /device read failed/);
  } finally {
    for (const f of [panel, oversized, failed]) { await f.host.close(); f.port.close(); }
  }
});

test("video opened after panel teardown is immediately released", async () => {
  let resolveOpen!: (video: PanelVideo) => void;
  let opened!: () => void;
  const started = new Promise<void>((resolve) => { opened = resolve; });
  const f = fixture(() => {
    opened();
    return new Promise((resolve) => { resolveOpen = resolve; });
  });

  let closed!: () => void;
  const released = new Promise<void>((resolve) => { closed = resolve; });
  try {
    f.port.postMessage({ version: 1, id: 100, method: "video.open", params: {} });
    await started;
    let finished = false;
    const closing = f.host.close().then(() => { finished = true; });
    let finishedAgain = false;
    const closingAgain = f.host.close().then(() => { finishedAgain = true; });
    await new Promise((resolve) => setTimeout(resolve, 5));
    assert.equal(finished, false);
    assert.equal(finishedAgain, false);
    resolveOpen({ send: async () => {}, recv: async () => new Uint8Array(), close: async () => { closed(); } });
    await released;
    await closing;
    await closingAgain;
  } finally { await f.host.close(); f.port.close(); }
});

test("video close waits for a pending open and releases its claim", async () => {
  let resolveOpen!: (video: PanelVideo) => void;
  let opened!: () => void;
  const started = new Promise<void>((resolve) => { opened = resolve; });
  let count = 0;
  const f = fixture(() => {
    if (count++) return Promise.resolve({ send: async () => {}, recv: async () => new Uint8Array(), close: async () => {} });
    opened();
    return new Promise((resolve) => { resolveOpen = resolve; });
  });
  let released = false;
  try {
    const opening = f.request("video.open");
    await started;
    let finished = false;
    const closing = f.request("video.close").then((response) => { finished = true; return response; });
    await new Promise((resolve) => setTimeout(resolve, 5));
    assert.equal(finished, false);
    resolveOpen({ send: async () => {}, recv: async () => new Uint8Array(), close: async () => { released = true; } });
    assert.equal((await opening).ok, false);
    assert.equal((await closing).ok, true);
    assert.equal(released, true);
    assert.equal((await f.request("video.open")).ok, true);
    assert.equal((await f.request("video.close")).ok, true);
  } finally { await f.host.close(); f.port.close(); }
});

test("panel close notification releases video", async () => {
  let closed!: () => void;
  const released = new Promise<void>((resolve) => { closed = resolve; });
  const f = fixture(async () => ({
    send: async () => {}, recv: async () => new Uint8Array(), close: async () => { closed(); },
  }));
  try {
    assert.equal((await f.request("video.open")).ok, true);
    f.port.postMessage({ version: 1, id: 100, method: "panel.close", params: {} });
    await released;
  } finally { await f.host.close(); f.port.close(); }
});

test("panel operations are scoped to declared settings and slots", async () => {
  const f = fixture();
  try {
    assert.deepEqual((await f.request("config.get")).result, { value: "saved" });
    assert.equal((await f.request("config.set", { values: { other: "x" } })).ok, false);
    assert.equal((await f.request("config.set", { values: { value: "new" } })).ok, true);
    assert.equal((await f.request("data.set", { slot: "image", bytes: new Uint8Array(1025) })).ok, false);
    assert.equal((await f.request("data.set", { slot: "../other", bytes: new Uint8Array(1) })).ok, false);
    assert.equal((await f.request("data.set", { slot: "image", bytes: new Uint8Array(1024) })).ok, true);
    assert.equal((await f.request("data.set", { slot: "small", bytes: new Uint8Array(513) })).ok, false);
    assert.equal((await f.request("data.set", { slot: "small", bytes: new Uint8Array(512) })).ok, true);
    assert.equal((await f.request("launch", { index: 1, args: [] })).ok, false);
    assert.equal((await f.request("launch", { index: 0, args: [] })).ok, true);
    assert.equal((await f.request("restart.request")).result, false);
    assert.deepEqual(f.calls, ["config:new", "write:image", "write:small", "launch:0:", "restart"]);
  } finally { await f.host.close(); f.port.close(); }
});

test("panel assets use indexed installed paths, including flattened source globs", () => {
  const entry = { path: "mods/alpha/assets/foo.dpf", size: 1, sha256: "0".repeat(64),
    mode: "0644" as const, label: "file" as const };
  assert.equal(installedPanelAsset("alpha", [entry], "assets/foo.dpf"), entry);
  for (const path of ["assets/subdir/foo.dpf", "../secret", "assets/../foo.dpf", "/assets/foo.dpf", "assets/other.dpf"])
    assert.equal(installedPanelAsset("alpha", [entry], path), undefined, path);
  assert.equal(installedPanelAsset("beta", [entry], "assets/foo.dpf"), undefined);
  assert.equal(installedPanelAsset("alpha", [{ ...entry, label: "exec" }], "assets/foo.dpf"), undefined);
});

test("video uses one bounded read and closes on panel teardown", async () => {
  const f = fixture();
  try {
    assert.equal((await f.request("launch", { index: 0, args: ["-1"] })).ok, true);
    assert.equal((await f.request("video.open")).ok, true);
    assert.equal((await f.request("video.open")).ok, false);
    assert.equal((await f.request("video.send", { bytes: new Uint8Array(4 * 1024 * 1024 + 1) })).ok, false);
    const read = f.request("video.recv");
    await new Promise((resolve) => setTimeout(resolve, 10));
    assert.equal((await f.request("video.recv")).ok, false);
    f.releaseRead();
    assert.deepEqual((await read).result, new Uint8Array([7]));
    await f.host.close();
    assert.deepEqual(f.calls, ["launch:0:-1", "close"]);
  } finally { await f.host.close(); f.port.close(); }
});

test("panel close notification invokes onclose callback", async () => {
  let closed = 0;
  let resolved!: () => void;
  const done = new Promise<void>((resolve) => { resolved = resolve; });
  const f = fixture(undefined, undefined, undefined, false, () => { closed++; resolved(); });
  try {
    f.port.postMessage({ version: 1, id: 100, method: "panel.close", params: {} });
    await done;
    assert.equal(closed, 1);
  } finally { await f.host.close(); f.port.close(); }
});

/** A screen share whose frames are made only when read; an image is an ArrayBuffer (transferable in Node). */
function screen() {
  const state = { reads: 0, stops: 0, cancelled: false, live: true, closedImages: 0, hold: null as Promise<void> | null };
  const frames = new ReadableStream<PanelFrame>({
    async pull(controller) {
      state.reads++;
      await state.hold;
      if (!state.live) { controller.close(); return; }
      const image = Object.assign(new ArrayBuffer(8), { close() { state.closedImages++; } }) as unknown as ImageBitmap;
      controller.enqueue({ image, timestamp: state.reads * 1000 });
    },
    cancel() { state.cancelled = true; },
  }, { highWaterMark: 0 });
  const source: PanelCaptureSource = {
    frames, frameRate: 60, width: 1920, height: 1080,
    get active() { return state.live; },
    stop() { state.stops++; state.live = false; },
  };
  return { source, state };
}

function inbox(port: MessagePort) {
  const messages: Record<string, unknown>[] = [];
  let wake: (() => void) | null = null;
  port.onmessage = (event: MessageEvent<Record<string, unknown>>) => { messages.push(event.data); wake?.(); };
  return {
    messages,
    async next() {
      const until = Date.now() + 2000;
      while (!messages.length && Date.now() < until) await new Promise<void>((resolve) => { wake = resolve; setTimeout(resolve, 50); });
      const message = messages.shift();
      if (!message) throw new Error("no message from the capture port");
      return message;
    },
  };
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 30));

test("a screen share reaches the panel one pulled frame at a time and ends with the share", async () => {
  const shares = [screen(), screen()];
  const asked: unknown[] = [];
  const f = fixture(undefined, undefined, undefined, false, undefined, async (options) => {
    asked.push(options);
    return shares[asked.length - 1].source;
  });
  const { state } = shares[0];
  let port: MessagePort | undefined;
  try {
    const opened = await f.request("capture.open", { fps: 60, width: 1920, height: 1080 });
    assert.equal(opened.ok, true);
    const result = opened.result as Record<string, unknown>;
    assert.ok(result.frames instanceof MessagePort);
    assert.deepEqual([result.frameRate, result.width, result.height], [60, 1920, 1080]);
    assert.equal(typeof result.timeOrigin, "number");
    assert.deepEqual(asked, [{ fps: 60, width: 1920, height: 1080 }]);
    port = result.frames;
    const frames = inbox(port);

    await settle();
    assert.equal(state.reads, 0, "nothing is read before the panel pulls");
    port.postMessage({ type: "pull" });
    const first = await frames.next();
    assert.equal(first.type, "frame");
    assert.equal(first.timestamp, 1000);
    assert.equal((first.image as ArrayBuffer).byteLength, 8);

    // one frame for each pull
    for (let i = 0; i < 3; i++) port.postMessage({ type: "pull" });
    await settle();
    assert.deepEqual(frames.messages.map((m) => m.timestamp), [2000, 3000, 4000]);
    assert.equal(state.reads, 4, "no read ahead");

    // while the screen has no new frame, at most two pulls wait for one
    frames.messages.length = 0;
    let release!: () => void;
    state.hold = new Promise((resolve) => { release = resolve; });
    for (let i = 0; i < 5; i++) port.postMessage({ type: "pull" });
    await settle();
    state.hold = null;
    release();
    await settle();
    assert.equal(frames.messages.length, 2);

    assert.equal(String((await f.request("capture.open", { fps: 60, width: 1920, height: 1080 })).error), "screen share already open");

    // the user stops sharing: the next pull ends the frames, and a new share may open
    state.live = false;
    frames.messages.length = 0;
    port.postMessage({ type: "pull" });
    assert.deepEqual(await frames.next(), { type: "end" });
    assert.equal((await f.request("capture.open", { fps: 30, width: 1280, height: 720 })).ok, true);
    assert.equal(state.closedImages, 0, "every image sent moved to the panel");
  } finally {
    port?.close();
    await f.host.close(); f.port.close();
  }
  assert.equal(shares[1].state.stops, 1, "closing the panel stops its share");
});

test("a screen share stops on capture.close and panel teardown, and bad requests open nothing", async () => {
  const shares: ReturnType<typeof screen>[] = [];
  const f = fixture(undefined, undefined, undefined, false, undefined, async () => {
    shares.push(screen());
    return shares.at(-1)!.source;
  });
  try {
    for (const params of [{ fps: 0, width: 1920, height: 1080 }, { fps: 60, width: 1.5, height: 1080 },
      { fps: 60, width: 1920, height: "1080" }, { fps: 60, width: 1920 }, { fps: 241, width: 1920, height: 1080 }])
      assert.equal(String((await f.request("capture.open", params)).error), "invalid capture request");
    assert.equal(shares.length, 0);

    const opened = await f.request("capture.open", { fps: 60, width: 1920, height: 1080 });
    const frames = inbox((opened.result as { frames: MessagePort }).frames);
    assert.equal((await f.request("capture.close")).ok, true);
    assert.equal(shares[0].state.stops, 1);
    assert.equal(shares[0].state.cancelled, true);
    assert.deepEqual(await frames.next(), { type: "end" });
    assert.equal((await f.request("capture.close")).ok, true, "closing twice is harmless");

    await f.request("capture.open", { fps: 60, width: 1920, height: 1080 });
    await f.host.close();
    assert.equal(shares[1].state.stops, 1);
  } finally {
    await f.host.close(); f.port.close();
  }
});

test("a screen share granted after the panel closed is stopped at once", async () => {
  const share = screen();
  let grant: (() => void) | undefined;
  const f = fixture(undefined, undefined, undefined, false, undefined,
    () => new Promise<PanelCaptureSource>((resolve) => { grant = () => resolve(share.source); }));
  const replies: unknown[] = [];
  f.port.onmessage = (event) => replies.push(event.data);
  f.port.postMessage({ version: 1, id: 1, method: "capture.open", params: { fps: 60, width: 1920, height: 1080 } });
  await settle();
  assert.ok(grant, "the picker is open");
  await f.host.close();
  grant();
  await settle();
  assert.equal(share.state.stops, 1);
  assert.deepEqual(replies, []);
  f.port.close();
});
