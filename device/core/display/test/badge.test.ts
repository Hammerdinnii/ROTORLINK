import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { hostC } from "../../../../host/testing.ts";
import { tmpDir } from "../../../../host/leftovers.ts";
import { fileURLToPath } from "node:url";

const { after, before, test } = hostC;

const HERE = dirname(fileURLToPath(import.meta.url));
const TMP = tmpDir("badge-");
const BIN = join(TMP, "badge");
before(() => {
  execFileSync("cc", ["-O1", "-Wall", "-Wextra", "-Werror", "-std=gnu11", "-DRL_HOST", "-I", resolve(HERE, ".."),
    "-I", resolve(HERE, "../../../sdk"), "-o", BIN, resolve(HERE, "badge_driver.c")]);
});
after(() => rmSync(TMP, { recursive: true, force: true }));

const run = (lines: string[]) =>
  execFileSync(BIN, { input: lines.join("\n") + "\n" }).toString().trim().split("\n");

const stat = (pid: number, comm: string, state: string, start: number) =>
  `${pid} (${comm}) ${state} ${Array.from({ length: 18 }, (_, i) => i + 1).join(" ")} ${start} 0 0`;

const SIGNAL = "signal", ROUTER = "router", FAULT = "fault", CAST = "cast", PERSON = "person", DOT = "dot";
const GREY = 0, GREEN = 1, AMBER = 2, RED = 3, BLUE = 4;
// premultiplied fills, as the card holds them
const FILL = { [GREEN]: "ff3ec46d", [AMBER]: "ffffb020", [RED]: "ffe5484d", [BLUE]: "ff3b8cf6" } as Record<number, string>;
const GREY_FILL = "a00e1013";
const INK = "ff0a0d12";

// the network's and Screen Cast's declarations (mods/*/mod.json home.pills), idle or with a status
const net = (status = "-") => `mod signal|person ${status}`;
const cast = (status = "-") => `mod cast ${status}`;
const JOINED = "pid=0|tone=green|pill=signal green - 4|pill=person grey -";

function slots(lines: string[]) {
  const f = run([...lines, "slots"]).at(-1)!.split(" ").slice(1).map((s) => s.split(":"));
  return { x: f.map((p) => +p[0]), glyph: f.map((p) => p[1]), tone: f.map((p) => +p[2]), count: f.map((p) => +p[3]) };
}
const px = (lines: string[], probes: [number, number][]) =>
  run([...lines, "render", ...probes.map(([x, y]) => `px ${x} ${y}`)]).slice(-probes.length);

test("idle mods: their declared pills, muted, right-aligned in Home order", () => {
  const s = slots([net(), cast()]);
  assert.deepEqual(s.glyph, [SIGNAL, PERSON, CAST]);
  assert.deepEqual(s.tone, [GREY, GREY, GREY]);
  assert.deepEqual(s.count, [-1, -1, -1]);
  assert.deepEqual(s.x, [76, 140, 204]);
  const [fill, edge, glyph] = px([net(), cast()], [[s.x[0] + 4, 20], [s.x[0] + 30, 0], [s.x[0] + 19, 29]]);
  assert.equal(fill, GREY_FILL);
  assert.notEqual(edge, GREY_FILL);
  assert.notEqual(glyph, GREY_FILL, "the dim zero-strength bars are visible");
  assert.deepEqual(run([net(), "shown 0 0"]).at(-1), "shown=1");
});

test("a live status sets each pill's glyph, tone, count and bars", () => {
  const s = slots([net(JOINED), cast()]);
  assert.deepEqual(s.tone, [GREEN, GREY, GREY]);
  const [fill, bar4] = px([net(JOINED), cast()], [[s.x[0] + 4, 20], [s.x[0] + 36, 28]]);
  assert.equal(fill, FILL[GREEN]);
  assert.equal(bar4, INK, "four bars");
  const weak = net("tone=amber|pill=signal amber - 2|pill=person grey -");
  assert.equal(slots([weak]).tone[0], AMBER);
  assert.notEqual(px([weak], [[slots([weak]).x[0] + 36, 28]])[0], INK, "two bars");
  assert.deepEqual(slots([net("pill=fault red -")]).glyph, [FAULT, PERSON]);
  assert.deepEqual(slots([net("pill=fault red -")]).tone, [RED, GREY], "a pill it does not write stays idle");
  assert.equal(slots([net("pill=bogus blue -")]).glyph[0], DOT, "an unknown glyph is a dot");
});

test("the hotspot has two antennas; its devices pill counts", () => {
  const ap = net("pill=router green -|pill=person green 2");
  const s = slots([ap]);
  assert.deepEqual(s.glyph, [ROUTER, PERSON]);
  assert.deepEqual(s.count, [-1, 2]);
  assert.deepEqual(px([ap], [[s.x[0] + 19, 16], [s.x[0] + 36, 16]]), [INK, INK]);
  assert.equal(s.x[1], 260 - (56 + 2 + 14), "a count widens the pill");
});

test("Screen Cast: blue while on, green with the count while watched", () => {
  assert.equal(slots([cast("pill=cast blue 0")]).tone[0], BLUE);
  const s = slots([net(JOINED), cast("pill=cast green 1")]);
  assert.deepEqual(s.tone, [GREEN, GREY, GREEN]);
  assert.deepEqual(s.count, [-1, -1, 1]);
  assert.equal(px([net(JOINED), cast("pill=cast green 1")], [[s.x[2] + 4, 20]])[0], FILL[GREEN]);
});

test("pills that do not fit are left out from the left", () => {
  const busy = "mod person|person pill=person green 12|pill=person green 12";
  const s = slots([busy, busy]);
  assert.deepEqual(s.x.map((x) => x >= 0), [false, false, true, true]);
  assert.equal(s.x[3], 260 - 86);
});

test("active shows only coloured pills; off shows none", () => {
  assert.deepEqual(slots(["show active", net(JOINED), cast()]).x, [204]);
  assert.deepEqual(slots(["show active", net(), cast()]).x, []);
  assert.deepEqual(slots(["show off", net(JOINED)]).x, []);
  const outside = px(["show active", net(JOINED)], Array.from({ length: 200 }, (_, x) => [x, 20] as [number, number]));
  assert.ok(outside.every((l) => l === "00000000"));
});

test("active: idle mods' grey pills take no slot from a coloured one", () => {
  const s = slots(["show active", net(), net(), cast("pill=cast green 1")]);
  assert.deepEqual([s.glyph, s.tone, s.x], [[CAST], [GREEN], [260 - 72]]);
  assert.equal(run(["show active", net(), net(), cast("pill=cast green 1"), "shown 0 0"]).at(-1), "shown=1");
  assert.equal(slots(["show all", net(), net(), cast("pill=cast green 1")]).glyph.length, 4, "all keeps the grey ones, up to the limit");
});

test("shown when there is a pill to show, no app lease and the UI not busy", () => {
  const r = run([net(), "shown 0 0", "show active", "shown 0 0", net(JOINED), "shown 0 0", "shown 1 0", "shown 0 1", "show off", "shown 0 0", "show bogus", "shown 0 0"]);
  assert.deepEqual(r.filter((l) => l.startsWith("shown")), ["shown=1", "shown=0", "shown=1", "shown=0", "shown=0", "shown=0", "shown=1"]);
});

test("a status counts while its writer lives: pid and start time, not a zombie or a reused pid", () => {
  const alive = (status: string, st: string) => run([`alive ${status}\t${st}`]).at(-1);
  assert.equal(alive("tone=green", "absent"), "alive=1", "no pid: always");
  assert.equal(alive("pid=77|start=900", stat(77, "network", "S", 900)), "alive=1");
  assert.equal(alive("pid=77|start=900", stat(77, "network", "S", 901)), "alive=0", "a reused pid");
  assert.equal(alive("pid=77|start=900", stat(77, "network", "Z", 900)), "alive=0", "a zombie");
  assert.equal(alive("pid=77", stat(77, "network", "S", 5)), "alive=1", "no start: the pid alone");
  assert.equal(alive("pid=77", "absent"), "alive=0", "gone");
});

// rl_status_self and the liveness check read /proc, which only Linux has
test("rl_status_self pins the writer: alive as written, not with another start time", { skip: process.platform !== "linux" && "needs Linux /proc" }, () => {
  const [, len, pid, alive, later] = run(["self"]).at(-1)!.match(/^self=(\d):(\d+):(\d):(\d)$/)!;
  assert.equal(len, "1", "returns the length like snprintf");
  assert.ok(+pid > 1);
  assert.equal(alive, "1");
  assert.equal(later, "0", "start= was written and checked");
});

test("a pill declaration can omit the Home glyph; every declaring mod is read, in Home order", () => {
  const mod = (id: string, order: number) => `mod\t${id}\t${id};home\t${id}\t${order}\t\t${id}.status\tLabel\t\t;pills\t${id}\twifi`;
  const schema = ["aa", "bb", "cc", "dd", "ee"].map((id, i) => mod(id, 5 - i)).join(";");
  assert.deepEqual(run([`schema ${schema}`]),
    ["ee:ee.status:wifi", "dd:dd.status:wifi", "cc:cc.status:wifi", "bb:bb.status:wifi", "aa:aa.status:wifi"]);
});

test("show active finds a coloured pill behind four idle mods", () => {
  const mod = (id: string, order: number) => `mod\t${id}\t${id};home\t${id}\t${order}\t\t${id}.status\tLabel\t\t;pills\t${id}\twifi`;
  const schema = ["aa", "bb", "cc", "dd", "ee"].map((id, i) => mod(id, i + 1)).join(";");
  writeFileSync(join(TMP, "ee.status"), "pill=cast green -\n");
  const s = slots(["show active", `declared ${TMP} ${schema}`]);
  assert.deepEqual([s.glyph, s.tone], [[CAST], [GREEN]]);
});

test("only changes to drawn pills dirty the badge", () => {
  const visible = "mod display pill=display blue - 1", idle = "mod wifi -";
  const changed = run(["show active", visible, "sync", idle, "mod display pill=display blue - 4", "sync",
    "show off", visible, "sync", "mod router pill=router green 2", "sync"]);
  assert.deepEqual(changed.filter((s) => s.startsWith("changed")), ["changed=1", "changed=0", "changed=1", "changed=0"]);
});

test("a partial status does not invent a count or treat an invalid pid as a live writer", () => {
  assert.deepEqual(slots([net("pill=signal")]).count, [-1, -1]);
  assert.deepEqual(slots([net("pill=signal green 999999999999")]).count, [999, -1]);
  assert.deepEqual(run(["alive pid=oops\tabsent"]), ["alive=0"]);
});

test("unchanged status files reuse the parsed snapshot", () => {
  const path = join(TMP, "status");
  writeFileSync(path, "value=Idle\n");
  assert.deepEqual(run([`load ${path}`, `load ${path}`]), ["load=1:Idle", "load=0:Idle"]);
});

test("a FIFO where the status file goes is not read: no reader blocks on it", () => {
  const path = join(TMP, "fifo");
  execFileSync("mkfifo", [path]);
  assert.deepEqual(run([`load ${path}`]), ["load=-1:"]);
});

const BATTERY = "battery", CHIP = "chip", WHITE = "ffffffff";

test("the battery temperature stands last, nearest DJI's readouts, whatever status_icons says", () => {
  const s = slots([net(JOINED), "temp 31"]);
  assert.deepEqual([s.glyph, s.count], [[SIGNAL, PERSON, BATTERY], [-1, -1, 31]]);
  assert.equal(s.x[2], 260 - (56 + 2 + 2 * 14 + 26));
  for (const show of ["active", "off"]) {
    const only = slots([`show ${show}`, net(), "temp 31"]);
    assert.deepEqual(only.x.filter((x) => x >= 0), [s.x[2]], show);
    assert.equal(run([`show ${show}`, net(), "temp 31", "shown 0 0"]).at(-1), "shown=1", show);
  }
  assert.equal(run(["temp 31", "shown 1 0"]).at(-1), "shown=0", "an app has the screen");
  assert.equal(run(["temp 31", "shown 0 1"]).at(-1), "shown=0", "the UI is busy");
});

test("a temperature has its sign and unit; -1 is a value, not none", () => {
  const width = (t: number) => 260 - slots([`temp ${t}`]).x[0];
  assert.equal(width(8), 98);
  assert.equal(width(31), 112);
  assert.equal(width(-1), 112);
  assert.equal(width(-12), 126);
  assert.equal(width(100), 126);
  const text = 260 - 112 + 10 + 36 + 2;       // past the padding and the glyph
  const [minus, above, degree, c] = px(["temp -1"], [[text + 2, 20], [text + 2, 12], [text + 29, 11], [text + 41, 20]]);
  assert.deepEqual([minus, degree, c], [WHITE, WHITE, WHITE]);
  assert.equal(above, GREY_FILL, "the minus is one bar");
});

test("idle pills make room, from the left; coloured ones and the temperature stay", () => {
  const fit = (lines: string[]) => slots([...lines, "fit"]);
  assert.deepEqual(fit([net(), cast()]).glyph, [SIGNAL, PERSON, CAST], "nothing goes while all fit");
  assert.deepEqual(fit([net(), cast(), "temp 31"]).glyph, [PERSON, CAST, BATTERY]);
  const joined = fit([net(JOINED), cast(), "temp 31"]);
  assert.deepEqual([joined.glyph, joined.tone], [[SIGNAL, CAST, BATTERY], [GREEN, GREY, GREY]]);
  const full = fit([net(JOINED), cast("pill=cast green 1"), "mod picture -", "temp -12"]);
  assert.deepEqual(full.glyph, [SIGNAL, CAST, BATTERY], "five pills: no slot is written past the end");
  assert.deepEqual(full.x, [-1, 54, 134], "coloured ones still too wide: cut from the left, never the temperature");
});

test("the chip's temperature stands left of the battery's, with its own glyph", () => {
  const s = slots(["chip 49", "temp 25"]);
  assert.deepEqual([s.glyph, s.count, s.x], [[CHIP, BATTERY], [49, 25], [260 - 112 - 8 - 112, 260 - 112]]);
  assert.deepEqual(slots(["show off", "chip 119F", "temp 100F", "fit"]).x, [0, 134], "the widest two still fit");
});

test("the chip's temperature makes room for coloured pills, never the last temperature", () => {
  const fit = (lines: string[]) => slots([...lines, "fit"]).glyph;
  assert.deepEqual(fit([net(), cast(), "chip 49", "temp 25"]), [CHIP, BATTERY], "idle pills go first");
  assert.deepEqual(fit([net(), cast("pill=cast green -"), "chip 49", "temp 25"]), [CAST, BATTERY]);
  assert.deepEqual(fit([cast("pill=cast green -"), "chip 49"]), [CAST, CHIP], "alone it is the last");
  const full = fit([net(JOINED), cast("pill=cast green 1"), "mod picture green -", "mod display green 1", "chip 49", "temp 25"]);
  assert.equal(full.at(-1), BATTERY, "six pills: no slot is written past the end");
  assert.ok(!full.includes(CHIP));
});

test("Fahrenheit has its own letter in the same place; a new unit alone dirties the badge", () => {
  assert.equal(slots(["temp 31F"]).x[0], slots(["temp 31"]).x[0]);
  assert.equal(260 - slots(["temp 212F"]).x[0], 126);
  const letter = 260 - 10 - 14;               // before the right padding
  const probes: [number, number][] = [[letter + 1, 20], [letter + 9, 12], [letter + 5, 20], [letter + 9, 28]];
  assert.deepEqual(px(["temp 31"], probes), [WHITE, WHITE, GREY_FILL, WHITE], "C");
  assert.deepEqual(px(["temp 31F"], probes), [WHITE, WHITE, WHITE, GREY_FILL], "F");
  const r = run(["temp 31", "sync", "temp 31F", "sync"]);
  assert.deepEqual(r.filter((s) => s.startsWith("changed")), ["changed=1", "changed=1"]);
});

test("a new degree dirties the badge, the same one does not", () => {
  const r = run(["temp 31", "sync", "temp 31", "sync", "temp 32", "sync", "sync"]);
  assert.deepEqual(r.filter((s) => s.startsWith("changed")), ["changed=1", "changed=0", "changed=1", "changed=1"]);
});
