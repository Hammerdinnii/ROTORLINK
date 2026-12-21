// The Screen Recorder's own encoder: ffmpeg's decoder must show exactly the picture the encoder believes it shows
// (they would drift apart otherwise, a little more with each picture), and that picture must be close to the one given.
// Run: pnpm test (or tsx --test mods/screenrec/test/h264enc.test.ts)
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { tmpDir } from "../../../host/leftovers.ts";
import { linuxC } from "../../../host/testing.ts";

const { after, before, describe, test } = linuxC;

const DIR = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const TMP = tmpDir("rl-h264enc-");
const PROGRAM = join(TMP, "h264enc_test");
const ffmpeg = !spawnSync("ffmpeg", ["-version"]).error;

before(() => {
  const asan = process.env.RL_ASAN === "1" ? ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"] : [];
  execFileSync("cc", [...asan, "-O2", "-Wall", "-Wextra", "-Werror", "-std=gnu11", "-I", DIR, "-o", PROGRAM, join(DIR, "test/h264enc_test.c"), join(DIR, "h264enc.c"), "-lpthread", "-lm"], { stdio: "inherit" });
});
after(() => rmSync(TMP, { recursive: true, force: true }));

type Draw = (n: number, x: number, y: number) => [number, number, number];

/** n pictures as I420 */
function film(w: number, h: number, n: number, draw: Draw): Buffer {
  const size = w * h * 3 / 2, out = Buffer.alloc(size * n);
  for (let i = 0; i < n; i++) for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const [Y, U, V] = draw(i, x, y), at = size * i;
    out[at + y * w + x] = Y;
    if (!(x & 1) && !(y & 1)) { const c = (y >> 1) * (w >> 1) + (x >> 1); out[at + w * h + c] = U; out[at + w * h + (w * h >> 2) + c] = V; }
  }
  return out;
}

/** A small generator with a seed: noise is the worst case for every code table */
const noise = (n: number, x: number, y: number) => { let v = Math.imul(n * 7919 + x * 31337 + y * 6151 + 1, 0x9e3779b1); v ^= v >>> 15; v = Math.imul(v, 0x85ebca6b); return (v ^ (v >>> 13)) & 255; };
const clamp = (v: number) => Math.max(16, Math.min(235, Math.round(v)));

const page: Draw = (n, x, y) => {       // a menu: text, a gradient, a box that moves
  const text = x > 20 && x < 150 && y % 24 < 12 && (Math.imul((x >> 1) + 57 * (y >> 1), 0x45d9f3b) >>> 20) & 1;
  const box = x >= 160 + 6 * n && x < 200 + 6 * n && y >= 60 && y < 100;
  return box ? [150, 80, 190] : text ? [225, 128, 128] : [clamp(30 + (x + y) / 6), 135, 120];
};

function run(name: string, w: number, h: number, n: number, draw: Draw, qp: number, slices: number, every: number, told = 0): { changed: number[]; bytes: number[]; psnr: number; seen: Buffer } {
  const [src, out, shown] = ["yuv", "h264", "shown"].map((x) => join(TMP, `${name}.${x}`)) as [string, string, string];
  const given = film(w, h, n, draw);
  writeFileSync(src, given);
  const lines = execFileSync(PROGRAM, [src, w, h, qp, slices, every, out, shown, told].map(String), { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim().split("\n");
  const numbers = lines.map((l) => l.match(/\d+/g)!.map(Number)).filter((v) => v.length >= 2);
  const seen = readFileSync(shown);
  assert.equal(seen.length, given.length, `${name}: every picture is there`);
  if (ffmpeg) {
    const r = spawnSync("ffmpeg", ["-v", "error", "-i", out, "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"], { maxBuffer: 1 << 28 });
    assert.equal(r.stderr.toString(), "", name);
    assert.ok(r.stdout.equals(seen), `${name}: the decoder shows what the encoder believes`);
  }
  let sum = 0;
  for (let i = 0; i < given.length; i++) sum += (given[i]! - seen[i]!) ** 2;
  return { changed: numbers.map((v) => v.at(-2)!), bytes: numbers.map((v) => v.at(-1)!), psnr: 10 * Math.log10(255 ** 2 / (sum / given.length)), seen };
}

describe("h264enc", () => {
  test("a menu with a moving box: close to what was given, and only what moved is coded", () => {
    for (const [qp, least] of [[24, 44], [36, 34]] as const) {
      const r = run(`page${qp}`, 322, 182, 12, page, qp, 4, 8);      // neither side a multiple of 16
      assert.ok(r.psnr > least, `QP ${qp}: ${r.psnr.toFixed(1)} dB`);
      assert.equal(r.changed.length, 12);
      const blocks = 21 * 12;
      r.changed.forEach((c, i) => assert.ok(i % 8 ? c > 0 && c < blocks / 5 : c === blocks, `picture ${i}: ${c} of ${blocks} blocks`));
    }
  });

  test("a picture that stands still costs next to nothing", () => {
    const r = run("still", 640, 360, 4, (_, x, y) => page(0, x, y), 24, 4, 100);
    assert.deepEqual(r.changed.slice(1), [0, 0, 0]);
    assert.ok(r.bytes.slice(1).every((b) => b < 100), r.bytes.join(" "));
  });

  test("told what did not change, it gives the same without looking", () => {
    const draw: Draw = (n, x, y) => page([0, 1, 2, 2, 2, 3, 3, 4, 5, 5, 5, 5][n]!, x, y);       // moves, stands, moves, stands into a key picture
    const [a, b] = [0, 1].map((told) => run(`told${told}`, 322, 182, 12, draw, 24, 4, 10, told)) as [ReturnType<typeof run>, ReturnType<typeof run>];
    assert.ok(a.seen.equals(b.seen));
    assert.deepEqual(a.changed, b.changed);
    assert.deepEqual(a.changed.map((c) => c === 0), [0, 0, 0, 1, 1, 0, 1, 0, 0, 1, 0, 1].map(Boolean));
    b.changed.forEach((c, i) => assert.ok(c || b.bytes[i]! < 80, `picture ${i}: ${b.bytes[i]} bytes`));
  });

  test("noise at every quality, whole and in slices", () => {
    for (const [qp, slices] of [[10, 1], [18, 4], [29, 3], [40, 1], [51, 4]] as const)
      run(`noise${qp}`, 160, 144, 4, (n, x, y) => [noise(n >> 1, x, y), noise(n, x, y + 999), noise(n, x + 999, y)], qp, slices, 3);
  });
});
