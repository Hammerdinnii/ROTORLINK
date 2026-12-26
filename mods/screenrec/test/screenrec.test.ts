// The Screen Recorder's program on the host, run as the console's switch runs it, against a fake of DJI's media data
// service (fake_mdc.c). The SD card is a folder on another file system. Its files are read back box by box
// (mp4.ts) and, where ffmpeg is installed, decoded. While that service is silent the picture comes from a fake display:
// its state in /proc, its buffers in a sparse /dev/mem. What the film shows is held against compositePanel, the
// screenshot's blending, which was compared with the real panel (docs/safety.md).
// Run: pnpm test (or tsx --test mods/screenrec/test/screenrec.test.ts)
import assert from "node:assert/strict";
import { execFileSync, spawn, spawnSync, type ChildProcess } from "node:child_process";
import { closeSync, existsSync, ftruncateSync, mkdirSync, mkdtempSync, openSync, readdirSync, readFileSync, renameSync, rmSync, symlinkSync, writeFileSync, writeSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { killAll, tmpDir } from "../../../host/leftovers.ts";
import { compositePanel, parsePanelLayout } from "../../../host/core/src/screen.ts";
import { linuxC } from "../../../host/testing.ts";
import contract from "../contract.json" with { type: "json" };
import { readMovie, type Movie } from "./mp4.ts";

const { after, before, describe } = linuxC;

const DIR = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const ROOT = join(DIR, "../..");
const TMP = tmpDir("rl-screenrec-");
const C = contract.screenrec;
const LIB = join(TMP, "lib64"), PROGRAM = join(TMP, "screenrec"), UI = join(TMP, "fake_ui");
const children: ChildProcess[] = [], cards: string[] = [];

/** The contract's times and sizes, short enough for a test */
const SHORT: Record<string, number> = { FILE_MAX_MB: 1, FREE_MIN_MB: 1, FIRST_MS: 1500, STALL_MS: 300, LOST_MS: 1200, SYNC_MS: 100, PANEL_AFTER_MS: 200, RETRY_MS: 400 };

before(() => {
  let header = readFileSync(join(DIR, "gen/rl_screenrec_contract.h"), "utf8");
  for (const [name, value] of Object.entries(SHORT)) {
    const line = new RegExp(`(#define RL_SCREENREC_${name}) \\d+`);
    assert.match(header, line);
    header = header.replace(line, `$1 ${value}`);
  }
  mkdirSync(join(TMP, "gen"));
  mkdirSync(LIB);
  writeFileSync(join(TMP, "gen/rl_screenrec_contract.h"), header);
  const flags = ["-O1", "-Wall", "-Wextra", "-Werror", "-Wno-format-truncation", "-std=gnu11"];
  const common = join(ROOT, "device/runtime/common");
  const asan = process.env.RL_ASAN === "1" ? ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"] : [];
  execFileSync("cc", [...asan, ...flags, "-DRL_HOST", "-I", join(TMP, "gen"), "-I", join(ROOT, "device/sdk"), "-I", common, "-o", PROGRAM,
    ...["screenrec.c", "stream.c", "panel.c", "grab.c", "h264enc.c", "mp4.c"].map((f) => join(DIR, f)), join(common, "rlc.c"), "-ldl", "-lpthread"], { stdio: "inherit" });
  execFileSync("cc", [...flags, "-o", UI, join(DIR, "test/fake_ui.c")], { stdio: "inherit" });
  writeFileSync(join(TMP, "empty.c"), "");
  for (const [lib, src] of [["libmdcbuffer.so", join(TMP, "empty.c")], ["libmdcclient.so", join(DIR, "test/fake_mdc.c")], ["libduml_hal.so", join(TMP, "empty.c")]] as const)
    execFileSync("cc", [...flags, "-shared", "-fPIC", "-o", join(LIB, lib), src, "-lpthread"], { stdio: "inherit" });
});
after(async () => {
  await killAll(children);
  for (const d of [TMP, ...cards]) rmSync(d, { recursive: true, force: true });
});

/* ---- pictures ---- */

/** SPS and PPS as x264 writes them for High profile at these sizes */
const WIDE = { w: 1920, h: 1080, sps: "67640028acb403c0113f2e0220000003002000000781e30654", pps: "68ce3cb0" };
const NARROW = { w: 1440, h: 1080, sps: "6764002aacb402d0113f2e0220000003002000000c81e30654", pps: "68ce0fcb" };
const START = Buffer.from([0, 0, 0, 1]);

interface Picture { extra: Buffer; payload: Buffer; stored: Buffer }

/** n pictures, a key every 10: no two alike, some of several NAL units with short start codes */
function pictures(n: number, set = WIDE, bytes = 400): Picture[] {
  return Array.from({ length: n }, (_, i) => {
    const key = i % 10 === 0;
    const slice = (k: number) => Buffer.concat([Buffer.from([key ? 0x65 : 0x41, 0x88, k + 1]), Buffer.from(`${set.w}/${i}/${k}`), Buffer.alloc(bytes + i, 0x50 + (i % 32))]);
    const nals = i % 3 ? [slice(0)] : [Buffer.from([6, 5, 1, 0xaa, 0x80]), slice(0), slice(1)];
    return {
      extra: key ? Buffer.concat([START, Buffer.from(set.sps, "hex"), START, Buffer.from(set.pps, "hex")]) : Buffer.alloc(0),
      payload: Buffer.concat([START, Buffer.from([9, 0x10]), ...nals.flatMap((x, k) => [k % 2 ? START.subarray(1) : START, x])]),
      stored: Buffer.concat(nals.flatMap((x) => { const l = Buffer.alloc(4); l.writeUInt32BE(x.length); return [l, x]; })),
    };
  });
}

function streamFile(name: string, p: Pick<Picture, "extra" | "payload">[]): string {
  const path = join(TMP, `${name}.stream`);
  writeFileSync(path, Buffer.concat(p.flatMap(({ extra, payload }) => {
    const l = Buffer.alloc(8);
    l.writeUInt32LE(extra.length, 0); l.writeUInt32LE(payload.length, 4);
    return [l, extra, payload];
  })));
  return path;
}

/** The film holds the stream's pictures, each once and in order, from a key on; the number of the first */
function follows(m: Movie, p: Picture[], first?: number): number {
  const from = p.findIndex((x) => x.stored.equals(m.samples[0]!));
  assert.ok(from >= 0, "the first picture is one of the stream's");
  if (first !== undefined) assert.equal(from, first % p.length, "it goes on where the last file ended");
  m.samples.forEach((s, i) => assert.ok(s.equals(p[(from + i) % p.length]!.stored), `picture ${i} of ${m.samples.length}`));
  assert.deepEqual(m.keys, m.samples.flatMap((_, i) => (p[(from + i) % p.length]!.extra.length ? [i] : [])));
  assert.equal(m.keys[0], 0);
  return from;
}

const FINISHED = ["ftyp", "mdat", "moov"];

/** "" without ffmpeg */
const encoders = spawnSync("ffmpeg", ["-hide_banner", "-encoders"], { encoding: "utf8" }).stdout ?? "";

/* ---- goggles ---- */

class Goggles {
  readonly root: string;
  readonly run: string;
  readonly card: string;
  readonly folder: string;
  constructor(readonly name: string, readonly env: Record<string, string>, card = true) {
    this.root = join(TMP, name);
    this.run = join(this.root, "data/rotorlink/run/screenrec");
    this.card = mkdtempSync("/dev/shm/rl-screenrec-");
    this.folder = join(this.card, C.dir);
    cards.push(this.card);
    for (const d of [this.run, join(this.root, "data/rotorlink/log"), join(this.root, "system"), join(this.root, dirname(C.sdcard))]) mkdirSync(d, { recursive: true });
    symlinkSync(LIB, join(this.root, "system/lib64"));
    if (card) symlinkSync(this.card, join(this.root, C.sdcard));
    else mkdirSync(join(this.root, C.sdcard));          // the mount point without a card
    mkdirSync(join(this.root, "proc/display"), { recursive: true });
    writeFileSync(join(this.root, "proc/meminfo"), "MemTotal:        3000000 kB\nMemAvailable:    1200000 kB\n");
    writeFileSync(join(this.root, "data/rotorlink/run/session"), `mode=boot rld=${process.pid} ui=1 started=1 healthy=1 dir=x\n`);
  }
  /** A press of the switch */
  press(shell?: string): ChildProcess {
    const env = { ...process.env, RL_ROOT: this.root, RL_RUN_DIR: this.run, ...this.env };
    const child = shell ? spawn("bash", ["-c", `${shell}; exec ${PROGRAM}`], { env, stdio: "inherit" }) : spawn(PROGRAM, [], { env, stdio: "inherit" });
    children.push(child);
    return child;
  }
  status(): Record<string, string> {
    try { return Object.fromEntries(readFileSync(join(this.run, "status"), "utf8").split("\n").filter(Boolean).map((l) => [l.slice(0, l.indexOf("=")), l.slice(l.indexOf("=") + 1)])); }
    catch { return {}; }
  }
  get on(): boolean { return existsSync(join(this.run, C.state)); }
  files(): string[] { try { return readdirSync(this.folder).sort(); } catch { return []; } }
  read(name: string, cut = false): Movie { return readMovie(readFileSync(join(this.folder, name)), cut); }
  log(): string { try { return readFileSync(join(this.root, "data/rotorlink/log/rotorlink.log"), "utf8"); } catch { return ""; } }
  async until(what: string, ok: () => boolean, ms = 8000): Promise<void> {
    for (const end = Date.now() + ms; !ok(); await sleep(10)) assert.ok(Date.now() < end, `${what}: ${JSON.stringify(this.status())} ${this.files().join(" ")}\n${this.log()}`);
  }
  recording(): Promise<void> { return this.until("recording", () => this.status().value === "Recording"); }
}

const ended = (c: ChildProcess) => c.exitCode !== null || c.signalCode !== null ? Promise.resolve(c.exitCode) : new Promise<number | null>((done) => c.once("exit", (code) => done(code)));

/* ---- the display ---- */

const SILENT = { FAKE_FROM: "3600000" };

/** A 1280x720 panel: the video plane, cropped and aside, under the UI's plane, which has two buffers */
class Display {
  readonly w = 1280;
  readonly h = 720;
  private readonly mem: number;
  private readonly video = { at: 0x100000, stride: 1408, w: 1200, h: 700 };
  private readonly ui = [0x400000, 0x900000];
  private readonly uvAt = this.video.at + this.video.stride * this.video.h;
  private flip = 0;
  private readonly bufs: Uint8Array[][];
  constructor(readonly g: Goggles) {
    mkdirSync(join(g.root, "dev"));
    this.mem = openSync(join(g.root, "dev/mem"), "w+");
    ftruncateSync(this.mem, 0x1000000);
    const v = this.video, y = new Uint8Array(v.stride * v.h), uv = new Uint8Array(v.stride * v.h / 2);
    for (let j = 0; j < v.h; j++) for (let i = 0; i < v.stride; i++) y[j * v.stride + i] = i < v.w ? 16 + ((i + 2 * j) >> 3) % 200 : 255;
    for (let j = 0; j < v.h / 2; j++) for (let i = 0; i < v.stride; i++) uv[j * v.stride + i] = i < v.w ? (i & 1 ? 100 + (j >> 3) : 160 - (i >> 5)) : 0;
    writeSync(this.mem, y, 0, y.length, v.at);
    writeSync(this.mem, uv, 0, uv.length, this.uvAt);
    this.bufs = [[y, uv], []];
  }
  private put(name: string, text: string): void {         // whole at any moment, as /proc is
    const p = join(this.g.root, "proc/display", name);
    writeFileSync(`${p}.new`, text);
    renameSync(`${p}.new`, p);
  }
  /** The UI draws page n into its other buffer and shows that; the panel's picture, RGBA */
  show(n: number): Uint8Array {
    const { w, h } = this, ui = new Uint8Array(w * h * 4);
    const box = (x0: number, y0: number, bw: number, bh: number, bgra: number[]) => {
      for (let j = y0; j < y0 + bh; j++) for (let i = x0; i < x0 + bw; i++) ui.set(bgra, 4 * (j * w + i));
    };
    box(0, 0, w, 48, [40, 30, 20, 255]);
    box(60, 100, 500, 520, [200, 120, 40, 128]);          // the video shines through
    for (let i = 0; i < 6; i++) box(80, 120 + 80 * i, 460, 60, i === n % 6 ? [30, 200, 240, 255] : [60, 60, 60, 230]);
    box(700 + 40 * (n % 8), 300, 120, 120, [20 * (n % 8), 40, 220, 255]);
    this.flip ^= 1;
    const at = this.ui[this.flip]!, v = this.video;
    writeSync(this.mem, ui, 0, ui.length, at);
    const regs: Record<string, number | string> = {
      frame_fmt0_vactive: h, frame_fmt0_hactive: w, video_res_vsize: v.h, video_res_hsize: v.w,
      video_rd_y_y_addr_addr: v.at / 16, video_rd_u_u_addr_addr: this.uvAt / 16, video_y_stride_stride: v.stride, video_uv_stride_stride: v.stride,
      video_crop_en: 1, video_crop_voffset: 20, video_crop_hoffset: 34, video_crop_size_v: 640, video_crop_size_h: 1100,
      video_offset_voffset: 40, video_offset_hoffset: 90, video_alg_global_alpha_en: 1, video_alg_alpha: 255,
      ...Object.fromEntries([1192, 0, 1836, 1192, 7974, 7646, 1192, 2163, 0].map((m, i) => [`video_y2r_0_reg_csc_matrix${i}`, m])),
      video_y2r_0_reg_csc_offs_in0: 256, video_y2r_0_reg_csc_offs_in1: 2048,
      gfx_res_vsize: `[ ${h},1080]`, gfx_res_hsize: `[ ${w},1920]`, gfx_rd_y_y_addr_addr: `[ ${at / 16},4096]`, gfx_y_stride_stride: `[ ${4 * w},7680]`,
      gfx_crop_en: "[ 0,0]", gfx_offset_voffset: "[ 0,0]", gfx_offset_hoffset: "[ 0,0]", gfx_alg_global_alpha_en: "[ 0,0]", gfx_alg_alpha: "[ 255,255]",
    };
    const text = `================vop_id: 0===============\n{\n\t"lcdc" : {\n${Object.entries(regs).map(([k, x]) => `\t\t"${k}" : ${x} ,`).join("\n")}\n\t}\n}\n` +
      `================vop_id: 1===============\n{\n\t"lcdc" : {\n\t\t"frame_fmt0_hactive" : 640 ,\n\t}\n}\n`;
    const plane = (id: number, name: string, frame: string, order: number) => `\tplane ${id} - ${name}:\n\t\tstatus   : user ${frame ? "enabled, actually enabled" : "disabled, actually disabled"}, src: offline\n` +
      `\t\tframe    : ${frame || "no input frame"}\n${frame ? `\t\tblending : pos: 0-0, order: ${order}, alpha: 255, alg: 0\n` : ""}`;
    const planes = `VOP 0 - vop_lcdc0:\n${plane(4, "video", `res: ${v.w}x${v.h}, fmt: yuv420sp-8, idx: 32427, phy: 0x${v.at.toString(16)}`, 0)}` +
      `${plane(5, "gfx0", `res: ${w}x${h}, fmt: argb8888, idx: ${n}, phy: 0x${at.toString(16)}`, 1)}${plane(6, "gfx1", "", 0)}${plane(7, "wrb", "", 0)}` +
      `VOP 1 - vop_lcdc1:\n${plane(4, "video", "res: 640x400, fmt: yuv420sp-8, idx: 1, phy: 0x1000", 0)}`;
    this.put("plane", planes);                            // the registers follow at the next refresh
    this.put("regcfg", text);
    const layout = parsePanelLayout(text, planes);
    assert.deepEqual(layout.planes.map((p) => p.id), [4, 5]);
    return compositePanel(layout, [this.bufs[0]!, [ui]]);
  }
  close(): void { closeSync(this.mem); }
}

/** A film's pictures as RGB, 4 times smaller each way: what the encoder did to an edge does not count then */
const SMALL = { w: 320, h: 180 };
function decode(path: string, w = SMALL.w, h = SMALL.h): Buffer[] {
  const r = spawnSync("ffmpeg", ["-v", "error", "-i", path, "-fps_mode", "passthrough", "-vf", `scale=${w}:${h}:flags=area+full_chroma_int+accurate_rnd:in_color_matrix=bt709:in_range=tv`, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], { maxBuffer: 1 << 28 });
  assert.equal(r.stderr.toString(), "");
  const n = 3 * w * h;
  return Array.from({ length: r.stdout.length / n }, (_, i) => r.stdout.subarray(n * i, n * (i + 1)));
}
/** The mean and the largest difference of a decoded picture and the panel's, of 255 */
function difference(a: Buffer, rgba: Uint8Array): [number, number] {
  let sum = 0, most = 0;
  for (let y = 0; y < SMALL.h; y++) for (let x = 0; x < SMALL.w; x++) for (let c = 0; c < 3; c++) {
    let v = 0;
    for (let j = 0; j < 4; j++) for (let i = 0; i < 4; i++) v += rgba[4 * ((4 * y + j) * 4 * SMALL.w + 4 * x + i) + c]!;
    const d = Math.abs(v / 16 - a[3 * (y * SMALL.w + x) + c]!);
    sum += d;
    if (d > most) most = d;
  }
  return [sum / a.length, most];
}

/* ---- tests ---- */

// Mostly waiting: side by side, each with goggles of its own
describe("screenrec", { concurrency: 6 }, () => {
  test("one press records, the next one stops and leaves an ordinary MP4", async () => {
    const p = pictures(200), g = new Goggles("toggle", { FAKE_STREAM: streamFile("toggle", p) });
    const t0 = Date.now(), first = g.press();
    await g.recording();
    assert.equal(readFileSync(join(g.run, C.state), "utf8").split("\n")[0], `pid=${first.pid}`);
    assert.equal(g.status().pid, String(first.pid));
    assert.equal(g.status().tone, "red");
    assert.match(g.status().detail!, /ROTORLINK\/SCREEN_0001\.MP4 on the SD card/);
    await sleep(1200);
    assert.equal(await ended(g.press()), 0);
    assert.equal(await ended(first), 0);
    const ms = Date.now() - t0;
    assert.equal(g.on, false);
    assert.deepEqual(g.files(), ["SCREEN_0001.MP4"]);
    const s = g.status();
    assert.equal(s.value, "Saved");
    assert.equal(s.tone, "green");
    assert.equal(s.pid, String(process.pid), "what is left goes with the session");
    assert.match(s.detail!, /^SCREEN_0001\.MP4: 0:01, \d+ MB, in ROTORLINK on the SD card$/);
    const m = g.read("SCREEN_0001.MP4");
    assert.deepEqual(m.boxes, FINISHED);
    assert.equal(follows(m, p), 0);
    assert.deepEqual([m.width, m.height], [1920, 1080]);
    assert.ok(m.avcC.includes(Buffer.from(WIDE.sps, "hex")) && m.avcC.includes(Buffer.from(WIDE.pps, "hex")));
    const film = m.durations.reduce((a, b) => a + b, 0) / 90;
    assert.ok(film > 1100 && film < ms + 50, `${film} ms of film in ${ms} ms`);
    assert.match(g.log(), /screenrec.*saved ROTORLINK\/SCREEN_0001\.MP4/);
  });

  test("a new recording takes the next number and keeps the files that are there", async () => {
    const g = new Goggles("numbers", { FAKE_STREAM: streamFile("numbers", pictures(100)) });
    mkdirSync(g.folder);
    writeFileSync(join(g.folder, "SCREEN_0007.MP4"), "mine");
    writeFileSync(join(g.folder, "notes.txt"), "mine");
    for (const name of ["SCREEN_0008.MP4", "SCREEN_0009.MP4"]) {
      const c = g.press();
      await g.until(name, () => g.files().includes(name));
      await g.until("some of it", () => readFileSync(join(g.folder, name)).length > 5000);
      c.kill("SIGTERM");                                  // as rld does at a session's end
      await g.until("the switch off", () => !g.on);       // the next press comes while the file is being closed
      if (name === "SCREEN_0009.MP4") assert.equal(await ended(c), 0);
    }
    assert.deepEqual(g.files(), ["SCREEN_0007.MP4", "SCREEN_0008.MP4", "SCREEN_0009.MP4", "notes.txt"]);
    assert.equal(readFileSync(join(g.folder, "SCREEN_0007.MP4"), "utf8"), "mine");
    for (const n of ["SCREEN_0008.MP4", "SCREEN_0009.MP4"]) assert.deepEqual(g.read(n).boxes, FINISHED);
  });

  test("a recording cut off by a power loss still plays, and the next press starts a new one", async () => {
    const p = pictures(200), g = new Goggles("cut", { FAKE_STREAM: streamFile("cut", p) });
    const c = g.press();
    await g.recording();
    await sleep(900);
    c.kill("SIGKILL");
    await ended(c);
    const m = g.read("SCREEN_0001.MP4", true);
    assert.deepEqual(m.boxes.slice(0, 5), ["ftyp", "free", "moov", "moof", "mdat"]);
    assert.equal(follows(m, p), 0);
    assert.ok(m.samples.length >= 20, `${m.samples.length} pictures of about 45`);
    assert.equal(g.on, true, "left behind, its writer gone");
    const d = g.press();
    await g.until("a second file", () => g.files().length === 2);
    d.kill("SIGTERM");
    assert.equal(await ended(d), 0);
  });

  test("without a card nothing starts and the page says so", async () => {
    const g = new Goggles("nocard", { FAKE_STREAM: streamFile("nocard", pictures(20)) }, false);
    assert.equal(await ended(g.press()), 1);
    assert.equal(g.on, false);
    assert.deepEqual([g.status().tone, g.status().value, g.status().detail], ["red", "Nothing recorded", "No SD card in the goggles"]);
  });

  test("no picture from DJI's service and none of the display: no file, and the page says so", async () => {
    for (const [name, env, detail] of [["silent", SILENT, "The goggles' screen could not be opened"], ["refused", { FAKE_REFUSE: "1" }, "The goggles' display state could not be read"]] as const) {
      const g = new Goggles(name, env);
      if (name === "refused") { mkdirSync(join(g.root, "dev")); writeFileSync(join(g.root, "dev/mem"), ""); }
      assert.equal(await ended(g.press()), 1);
      assert.equal(g.on, false);
      assert.deepEqual(g.files(), []);
      assert.deepEqual([g.status().tone, g.status().value, g.status().detail], ["red", "Nothing recorded", detail]);
    }
  });

  test("a stream that stops or whose service dies is subscribed again, into the same file", async () => {
    const p = pictures(200);
    for (const [name, env] of [["stall", { FAKE_STOP: "30" }], ["dies", { FAKE_DIE: "30" }]] as const) {
      const g = new Goggles(name, { FAKE_STREAM: streamFile(name, p), ...env });
      const c = g.press();
      await g.until("a second subscription", () => /gives pictures again/.test(g.log()));
      await sleep(500);
      c.kill("SIGTERM");
      assert.equal(await ended(c), 0);
      assert.deepEqual(g.files(), ["SCREEN_0001.MP4"]);
      const m = g.read("SCREEN_0001.MP4");
      // the fake starts the stream anew
      follows({ ...m, samples: m.samples.slice(0, 30), keys: m.keys.filter((k) => k < 30) }, p, 0);
      follows({ ...m, samples: m.samples.slice(30), keys: m.keys.filter((k) => k >= 30).map((k) => k - 30) }, p, 0);
      if (name === "stall") assert.ok(m.durations[29]! > 0.25 * 90000, `the pause is in the film: ${m.durations[29]! / 90} ms`);
    }
  });

  test("a stream that ends for good ends the recording, which is kept", async () => {
    const p = pictures(30), g = new Goggles("ends", { FAKE_STREAM: streamFile("ends", p), FAKE_STOP: "25", FAKE_DEAF: "1" });
    assert.equal(await ended(g.press()), 1);
    assert.equal(g.on, false);
    assert.deepEqual([g.status().tone, g.status().value], ["amber", "Stopped early"]);
    assert.match(g.status().detail!, /^The goggles' screen could not be opened\. Saved SCREEN_0001\.MP4: /);
    const m = g.read("SCREEN_0001.MP4");
    assert.deepEqual(m.boxes, FINISHED);
    follows(m, p, 0);
    assert.equal(m.samples.length, 25);
  });

  test("another picture size goes into a file of its own", async () => {
    const wide = pictures(40), narrow = pictures(400, NARROW);
    const g = new Goggles("size", { FAKE_STREAM: streamFile("size", [...wide, ...narrow]), FAKE_US: "10000" });
    const c = g.press();
    await g.until("a second file", () => g.files().length === 2);
    await sleep(300);
    c.kill("SIGTERM");
    assert.equal(await ended(c), 0);
    const [a, b] = g.files().map((f) => g.read(f)) as [Movie, Movie];
    assert.deepEqual([a.width, b.width, a.samples.length], [1920, 1440, 40]);
    follows(a, wide, 0);
    follows(b, narrow, 0);
    assert.match(g.status().detail!, /^2 files up to SCREEN_0002\.MP4: /);
  });

  test("a file that nears its limit is followed by the next, with no picture lost", async () => {
    const p = pictures(100, WIDE, 20000), g = new Goggles("limit", { FAKE_STREAM: streamFile("limit", p), FAKE_US: "3000" });
    const c = g.press();
    await g.until("three files", () => g.files().length >= 3, 20000);
    c.kill("SIGTERM");
    assert.equal(await ended(c), 0);
    let next = 0;
    for (const f of g.files()) {
      const m = g.read(f);
      assert.deepEqual(m.boxes, FINISHED);
      follows(m, p, next);
      next += m.samples.length;
    }
  });

  test("a card that takes no more ends the recording; what it took plays", async () => {
    const p = pictures(100, WIDE, 20000), g = new Goggles("full", { FAKE_STREAM: streamFile("full", p), FAKE_US: "3000" });
    assert.equal(await ended(g.press("trap '' XFSZ; ulimit -f 700")), 1);       // KiB
    assert.equal(g.on, false);
    assert.equal(g.status().value, "Stopped early");
    assert.match(g.status().detail!, /^The SD card did not take the file\. Saved SCREEN_0001\.MP4/);
    const m = g.read("SCREEN_0001.MP4");
    assert.deepEqual(m.boxes, FINISHED);
    follows(m, p, 0);
  });

  test("while DJI's service is silent the screen itself is recorded", async () => {
    const g = new Goggles("panel", SILENT), d = new Display(g), pages = [d.show(0)];
    const c = g.press();
    await g.recording();
    const t0 = Date.now();
    for (let n = 1; n < 6; n++) { await sleep(250); pages.push(d.show(n)); }
    await sleep(250);
    const t = Date.now(), wall = t - t0;
    assert.equal(await ended(g.press()), 0);
    assert.equal(await ended(c), 0);
    assert.ok(Date.now() - t < 1500, "a stop is quick");
    d.close();
    assert.deepEqual(g.files(), ["SCREEN_0001.MP4"]);
    assert.equal(g.status().value, "Saved");
    const m = g.read("SCREEN_0001.MP4");
    assert.deepEqual([m.boxes, m.width, m.height, m.keys[0]], [FINISHED, 1280, 720, 0]);
    const film = m.durations.reduce((a, b) => a + b, 0) / 90;
    assert.ok(film > wall - 100 && film < wall + 400, `${film} ms of film in ${wall} ms`);
    assert.ok(m.durations.every((d) => Math.abs(d - 3000) <= 1), "a steady 30 pictures a second");
    if (!encoders) return;
    const shots = decode(join(g.folder, "SCREEN_0001.MP4"));
    assert.equal(shots.length, m.samples.length);
    let at = 0;
    pages.forEach((page, n) => {                          // every page, in order
      const d = shots.map((s) => difference(s, page)), i = d.findIndex(([mean, most], k) => k >= at && mean < 1.5 && most < 24);
      assert.ok(i >= 0, `page ${n} from picture ${at} on: ${d.map(([a, b]) => `${a.toFixed(1)}/${b.toFixed(0)}`).join(" ")}`);
      at = i;
    });
    assert.ok(difference(shots.at(-1)!, pages.at(-1)!)[0] < 1.5, "the last page is the last picture");
  });

  test("a screen that stands still is still a film, and a power loss costs its last seconds only", async () => {
    const g = new Goggles("still", SILENT), d = new Display(g);
    d.show(3);
    const c = g.press();
    await g.recording();
    await sleep(3600);
    c.kill("SIGKILL");
    await ended(c);
    d.close();
    const m = g.read("SCREEN_0001.MP4", true), film = m.durations.reduce((a, b) => a + b, 0) / 90;
    // the recorder ran a little longer than the wait: a busy computer sees the next key picture (4 s)
    assert.ok(m.keys[0] === 0 && m.keys.length <= 2 && (m.keys[1] ?? 120) >= 120, `key pictures at ${m.keys}`);
    assert.ok(m.samples.every((x, i) => m.keys.includes(i) || x.length < 80), "what does not change costs next to nothing");
    assert.ok(film > 1500, `${film} ms of film of 3600`);
    if (encoders) assert.equal(decode(join(g.folder, "SCREEN_0001.MP4")).length, m.samples.length);
  });

  test("no picture is half of one and half of the next, however busy the UI is", async () => {
    for (const [name, offset] of [["whole", 0], ["blind", 64]] as const) {
      const g = new Goggles(name, SILENT), w = 1920, h = 1080, fps = 60, n = 400;
      mkdirSync(join(g.root, "dev"));
      const ui = spawn(UI, [g.root, w, h, fps, n, offset].map(String), { stdio: ["ignore", "pipe", "inherit"] });
      children.push(ui);
      let shown = 0;
      ui.stdout!.on("data", (b: Buffer) => { shown += b.toString().split("\n").length - 1; });
      await g.until("the UI", () => existsSync(join(g.root, "proc/display/regcfg")));
      const c = g.press();
      await g.recording();
      const from = shown;
      await g.until("the animation", () => shown >= from + 90, 20000);
      c.kill("SIGTERM");
      assert.equal(await ended(c), 0, g.log());
      ui.kill();
      const m = g.read("SCREEN_0001.MP4"), film = m.durations.reduce((a, b) => a + b, 0) / 90;
      assert.ok(film > 90 * 1000 / fps - 300, `${film} ms`);
      if (!encoders) continue;
      const shots = decode(join(g.folder, "SCREEN_0001.MP4"), 32, 18);
      let last = "", pages = 0;
      shots.forEach((s, k) => {
        const at = (i: number) => [s[3 * i]!, s[3 * i + 1]!, s[3 * i + 2]!];
        const one = at(0);
        assert.ok(one[0]! + one[1]! + one[2]! > 100, `picture ${k} of ${name} is black`);
        for (let i = 1; i < 32 * 18; i++) at(i).forEach((v, c) => assert.ok(Math.abs(v - one[c]!) < 6, `picture ${k} of ${name}: ${one} at the top, ${at(i)} in row ${i >> 5}`));
        const key = one.map((v) => v >> 3).join();
        if (key !== last) { pages++; last = key; }
      });
      // copied while they were shown, encoded after: the film moves as the UI did
      if (!process.env.RL_ASAN) assert.ok(pages > (offset ? 20 : 30), `${name}: ${pages} of about 45 pictures of the animation: ${g.log()}`);
    }
  });

  test("an aircraft that links and goes: DJI's stream takes over and gives way, each in a file of its own", async () => {
    const p = pictures(400), g = new Goggles("links", { FAKE_STREAM: streamFile("links", p), FAKE_FROM: "1500", FAKE_TO: "2700" }), d = new Display(g);
    d.show(0);
    const c = g.press();
    let n = 0;
    await g.until("three files", () => { d.show(++n); return g.files().length === 3; });
    await sleep(500);
    c.kill("SIGTERM");
    assert.equal(await ended(c), 0);
    d.close();
    assert.equal(g.status().value, "Saved");
    const [a, b, e] = g.files().map((f) => g.read(f)) as [Movie, Movie, Movie];
    assert.deepEqual([a.width, b.width, e.width], [1280, 1920, 1280]);
    for (const m of [a, b, e]) assert.deepEqual(m.boxes, FINISHED);
    follows(b, p);
    assert.ok(b.samples.length > 25, `${b.samples.length} of DJI's pictures`);
    if (encoders) for (const [f, m] of [["SCREEN_0001.MP4", a], ["SCREEN_0003.MP4", e]] as const) assert.equal(decode(join(g.folder, f)).length, m.samples.length);
  });

  test("without its run dir the program refuses", () => {
    const r = spawnSync(PROGRAM, [], { encoding: "utf8", env: { PATH: process.env.PATH } });
    assert.equal(r.status, 2);
    assert.match(r.stderr, /RL_RUN_DIR/);
  });

  test("ffmpeg decodes every picture of a finished and of a cut recording", { skip: /libx264/.test(encoders) ? false : "needs ffmpeg with libx264" }, async () => {
    const raw = join(TMP, "real.h264"), n = 90;
    execFileSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", `testsrc2=s=640x360:r=30:d=${n / 30}`, "-c:v", "libx264", "-preset", "ultrafast", "-profile:v", "high",
      "-x264-params", "keyint=15:scenecut=0:bframes=0:8x8dct=1:repeat-headers=1:slices=2", raw]);
    // access units as DJI's service hands them over: SPS and PPS apart, at a key picture
    const p: Pick<Picture, "extra" | "payload">[] = [];
    let extra: Buffer[] = [], unit: Buffer[] = [], seen = false;
    const done = () => { if (seen) p.push({ extra: Buffer.concat(extra), payload: Buffer.concat(unit) }); extra = []; unit = []; seen = false; };
    const all = readFileSync(raw);
    const starts: number[] = [];
    for (let i = all.indexOf("\0\0\x01", 0, "latin1"); i >= 0; i = all.indexOf("\0\0\x01", i + 3, "latin1")) starts.push(i);
    starts.forEach((s, i) => {
      const nal = Buffer.concat([START, all.subarray(s + 3, starts[i + 1] ?? all.length)]), type = nal[4]! & 31;
      if (seen && (type > 5 || nal[5]! & 0x80)) done();          // first_mb_in_slice 0: a new picture
      if (type === 7 || type === 8) extra.push(nal); else unit.push(nal);
      if (type <= 5) seen = true;
    });
    done();
    assert.equal(p.length, n);
    const g = new Goggles("real", { FAKE_STREAM: streamFile("real", p), FAKE_US: "10000" });
    for (const [file, signal] of [["SCREEN_0001.MP4", "SIGTERM"], ["SCREEN_0002.MP4", "SIGKILL"]] as const) {
      const c = g.press();
      await g.until(file, () => g.files().includes(file));
      await sleep(1500);
      c.kill(signal);
      await ended(c);
      const path = join(g.folder, file), m = g.read(file, signal === "SIGKILL");
      const r = spawnSync("ffprobe", ["-v", "error", "-count_frames", "-select_streams", "v", "-show_entries", "stream=codec_name,width,height,nb_read_frames", "-of", "csv=p=0", path], { encoding: "utf8" });
      assert.equal(r.stderr, "", "no fault while it decodes");
      assert.equal(r.stdout.trim().replace(/,$/, ""), `h264,640,360,${m.samples.length}`);
    }
  });
});
