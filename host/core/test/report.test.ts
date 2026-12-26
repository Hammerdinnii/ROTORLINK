// The support report: every log, whole, whatever the page shows.
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { linuxC } from "../../testing.ts";
import { fileURLToPath } from "node:url";
import { buildHostLink, makeFakeRoot } from "../../../device/runtime/rld/test/hostbuild.ts";
import { collectReport } from "../src/report.ts";
import { connectAdb } from "../src/adblink.ts";
import { LinkGoggles } from "../src/goggles.ts";
import { Role } from "../src/link.ts";
import { sha256Hex } from "../src/bundle.ts";
import { connected } from "../src/selinux.ts";
import { FakeGoggles } from "./fake.ts";
import { killAll, tmpDir } from "../../leftovers.ts";

const { after, before, test } = linuxC;

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), "../../..");
const TMP = tmpDir("report-");
const LINK = join(TMP, "rotorlink_link");
let fake: FakeGoggles | undefined;
before(() => {
  const root = join(TMP, "root");
  makeFakeRoot(root);
  buildHostLink(REPO, LINK);
  fake = new FakeGoggles(root);
});
// also when before was skipped (no Linux, no cc) or failed
after(async () => { try { await killAll(fake?.servers ?? []); } finally { rmSync(TMP, { recursive: true, force: true }); } });

test("every log line of every level, both rotations, and the bridge's logs", async () => {
  const root = join(TMP, "root");
  const log = join(root, "data/rotorlink/log");
  mkdirSync(log, { recursive: true });
  writeFileSync(join(log, "rotorlink.log.1"), "2026-11-23T00:00:00.000Z D old[1] oldest line\n");
  const lines = Array.from({ length: 900 }, (_, i) => `2026-11-23T00:00:01.000Z ${"DIWE"[i % 4]} m[2] line ${i}\n`);
  writeFileSync(join(log, "rotorlink.log"), lines.join(""));
  mkdirSync(join(root, "data/rotorlink/run/pcdisplay"), { recursive: true });
  writeFileSync(join(root, "data/rotorlink/run/pcdisplay/bridge.log"), "1 bridge now\n");
  writeFileSync(join(root, "data/rotorlink/run/pcdisplay/bridge.log.1"), "1 bridge before\n");
  mkdirSync(join(root, "data/rotorlink/run/screencast"), { recursive: true });
  writeFileSync(join(root, "data/rotorlink/run/screencast/bridge.log"), "1 casting\n");
  const host = ["connected (goggles)", "control link: no answer; retrying while the page is open"];
  await connected(fake!);
  const data = new Uint8Array(readFileSync(LINK));
  const g = new LinkGoggles(await connectAdb(fake!, { data, sha256: await sha256Hex(data) }, Role.CLI, "test"), "adb");
  const r = await collectReport(g, { client: "test", platform: "test OS", firmware: "01.00.1600", status: null, host });
  await g.link.close();
  assert.equal(r.platform, "test OS");
  const e = r.logs["rotorlink.log"];
  assert.ok(e.some((l) => /oldest line/.test(l)));
  assert.ok(e.some((l) => /line 899$/.test(l)));
  assert.ok(e.every((l) => l && !l.includes("\n")), "a string per line");
  assert.equal(e.filter((l) => / (old\[1\]|m\[2\]) /.test(l)).length, 901, "nothing cut, no level filtered");
  assert.deepEqual(r.logs["pcdisplay/bridge.log"], ["1 bridge now"]);
  assert.deepEqual(r.logs["pcdisplay/bridge.log.1"], ["1 bridge before"]);
  assert.deepEqual(r.logs["screencast/bridge.log"], ["1 casting"]);
  assert.deepEqual(r.host, host, "the browser's own log travels with the report, whole");
});
