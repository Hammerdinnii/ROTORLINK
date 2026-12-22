// The goggles' battery and chip temperatures out of dji_sys' log (temps.h).
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import device from "../../../../contract/device.json" with { type: "json" };
import { ccSanitized, linuxC } from "../../../../host/testing.ts";
import { tmpDir } from "../../../../host/leftovers.ts";

const { after, before, test } = linuxC;

const HERE = dirname(fileURLToPath(import.meta.url));
const TMP = tmpDir("temps-");
const BIN = join(TMP, "temps");
before(() => ccSanitized(BIN, resolve(HERE, "temps_driver.c"),
  ["-O1", "-Wall", "-Wextra", "-Werror", "-std=gnu11", "-DRL_HOST", "-I", resolve(HERE, ".."), "-I", resolve(HERE, "../../../sdk")]));
after(() => rmSync(TMP, { recursive: true, force: true }));

const report = (c10: number | string, soc = 97) =>
  `I DUSS7F  : 1,10,real_soc:${soc},bat_on_charge:1,full_capacity:2,current:0,temperature:${c10},len:43\n`;

/** the line as a pair of Goggles 3 logs it (2026-12-22), one of a block of four sensors */
const chip = (c10: number | string, sensor = "e3t") =>
  `07-27 22:32:58.541   972  1801 E DUSS5A  : ${`${sensor}_temperature_group`.padStart(32)}, 0<-> ${String(c10).padStart(3)},  35, 0, 0, 0\n`;

let n = 0;
/** One look per log, by the same reader; the same text twice is the same file, unchanged. "C" and
 *  "F" are no logs but the unit from there on, with the values then shown: battery, chip. */
function both(...logs: (string | Buffer)[]): string[] {
  const files = new Map<string | Buffer, string>();
  for (const l of logs) if (l === "C" || l === "F") files.set(l, l);
  else if (!files.has(l)) {
    files.set(l, join(TMP, `log${n++}`));
    writeFileSync(files.get(l)!, l);
  }
  return execFileSync(BIN, { input: logs.map((l) => files.get(l)! + "\n").join("") }).toString().trim().split("\n");
}
const looks = (...logs: (string | Buffer)[]) => both(...logs).map((l) => l.split(" ")[0]);

test("the last report counts, tenths rounded to whole degrees", () => {
  assert.deepEqual(looks(report(250) + "other line\n" + report(314)), ["31"]);
  assert.deepEqual(looks(report(315)), ["32"]);
  assert.deepEqual(looks(report(0)), ["0"]);
  assert.deepEqual(looks(report(-35)), ["-4"], "cold, below zero");
  assert.deepEqual(looks(report(-4)), ["0"]);
});

test("only a whole report of the battery counts", () => {
  const whole = report(250);
  assert.deepEqual(looks(whole + report(312).slice(0, -9)), ["25"], "a line still being written");
  assert.deepEqual(looks(whole + "I other : temperature:600,x\n"), ["25"], "another sensor's line");
  assert.deepEqual(looks(whole + "I DUSS7F : real_soc:97,bat_on_charge:1\nI other : a,temperature:600\n"), ["25"], "a report without one");
  assert.deepEqual(looks(whole + report(9999) + report(-2730) + report("x")), ["25"], "garbage");
  assert.deepEqual(looks(Buffer.concat([Buffer.alloc(64), Buffer.from("\n" + whole)])), ["25"], "NUL bytes before it");
  assert.deepEqual(looks("", "nothing here\n"), ["none", "none"]);
});

test("only the end of a long log is read", () => {
  const filler = "x".repeat(99) + "\n";
  const tail = device.status_badge.temp_tail;
  const pad = (bytes: number) => filler.repeat(Math.ceil(bytes / 100));
  assert.deepEqual(looks(report(250) + pad(tail - 1000)), ["25"]);
  assert.deepEqual(looks(report(250) + pad(tail)), ["none"]);
  assert.deepEqual(looks(pad(3 * tail) + report(250)), ["25"]);
});

test("a value between two degrees does not flicker", () => {
  const log = (c10: number, i: number) => "-".repeat(i) + "\n" + report(c10);
  assert.deepEqual(looks(...[314, 316, 314, 317, 318, 316, 313, 312].map(log)), ["31", "31", "31", "31", "32", "32", "32", "31"]);
});

test("Fahrenheit: converted from the tenths, not from whole degrees Celsius", () => {
  assert.deepEqual(looks("F", report(0)), ["none", "32"]);
  assert.deepEqual(looks("F", report(314)), ["none", "89"], "31.4 °C is 88.5 °F; 31 °C would be 88");
  assert.deepEqual(looks("F", report(-178)), ["none", "0"]);
  assert.deepEqual(looks("F", report(-250)), ["none", "-13"]);
  assert.deepEqual(looks("F", report(-400)), ["none", "-40"]);
  assert.deepEqual(looks("F", report(1000)), ["none", "212"]);
});

test("a new unit shows at once, without a new report, and holds as steady", () => {
  assert.deepEqual(looks(report(314), "F", "C", "F"), ["31", "89", "31", "89"]);
  const log = (c10: number, i: number) => "-".repeat(i) + "\n" + report(c10);
  assert.deepEqual(looks("F", ...[250, 252, 253, 252, 254, 255].map(log)), ["none", "77", "77", "77", "77", "77", "78"]);
});

test("without a new report the value goes, and comes back with one", () => {
  const missed = device.status_badge.temp_missed;
  const old = report(250);
  const r = looks(...Array.from({ length: missed + 2 }, () => old), "\n" + report(260), "gone\n");
  assert.deepEqual(r.slice(0, missed), Array(missed).fill("25"));
  assert.equal(r[missed], "none");
  assert.deepEqual(r.slice(-2), ["26", "26"]);
});

test("no log, or something else in its place", () => {
  const fifo = join(TMP, "fifo");
  execFileSync("mkfifo", [fifo]);
  const r = execFileSync(BIN, { input: [join(TMP, "missing"), fifo, TMP].join("\n") + "\n", timeout: 5000 });
  assert.equal(r.toString(), "none none\n".repeat(3));
});

test("the chip's line, among the other sensors' of its block", () => {
  const block = chip(486) + chip(506, "s2") + chip(470, "rf") + chip(0, "panel");
  assert.deepEqual(both(block), ["none 49"]);
  assert.deepEqual(both(report(250) + block + report(250)), ["25 49"]);
  assert.deepEqual(both("F", report(250) + block), ["none none", "77 119"]);
  assert.deepEqual(both(chip(506, "s2") + chip(470, "rf")), ["none none"], "another chip's is not taken for it");
  assert.deepEqual(both(chip(486) + chip(999, "xe3t")), ["none 49"]);
});

test("a chip report of 0 is no reading; garbage and cut lines do not count", () => {
  assert.deepEqual(both(chip(0)), ["none none"]);
  assert.deepEqual(both(chip(486) + chip(0)), ["none 49"]);
  assert.deepEqual(both(chip(-52)), ["none -5"]);
  assert.deepEqual(both(chip(486) + chip(9999) + chip("x") + chip("")), ["none 49"]);
  assert.deepEqual(both(chip(486) + chip(512).slice(0, -18)), ["none 49"], "still being written");
  assert.deepEqual(both(chip(486) + "I : e3t_temperature_group, 0<->\n77 other line\n"), ["none 49"], "a number of the next line");
});

test("each value goes on its own when its reports stop", () => {
  const missed = device.status_badge.temp_missed;
  const r = both(report(250) + chip(486), ...Array.from({ length: missed }, (_, i) => "-".repeat(i) + "\n" + chip(486)));
  assert.equal(r[0], "25 49");
  assert.equal(r.at(-2)!.split(" ")[0], "25");
  assert.equal(r.at(-1), "none 49");
});
