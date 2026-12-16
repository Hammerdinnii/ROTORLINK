import { execFileSync } from "node:child_process";
import { mkdirSync, rmSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { linuxC } from "../../../../host/testing.ts";
import { tmpDir } from "../../../../host/leftovers.ts";

const { before, after, test } = linuxC;
const root = resolve(dirname(fileURLToPath(import.meta.url)), "../../../..");
const tmp = tmpDir("uisound-");
const bin = join(tmp, "driver");

before(() => {
  execFileSync("cc", ["-DRL_HOST", "-O1", "-Wall", "-Wextra", "-Wno-format-truncation", "-std=gnu11",
    "-I", join(root, "device/sdk"), "-I", join(root, "device/runtime/common"), "-I", join(root, "device/lib/ui"),
    "-o", bin, join(root, "device/core/display/test/uisound_driver.c"), join(root, "device/lib/ui/ui.c"),
    join(root, "device/lib/ui/draw.c"), join(root, "device/runtime/common/rlc.c"), "-lm", "-lpthread"]);
});
after(() => rmSync(tmp, { recursive: true, force: true }));

test("key sounds route to the stock player, ignore malformed requests and recover after restart", () => {
  mkdirSync(join(tmp, "data/rotorlink/run/display"), { recursive: true });
  execFileSync(bin, [], { env: { ...process.env, RL_ROOT: tmp, RL_UI_KEYS: "UP,DOWN,UP,LEFT,RIGHT,OK,BACK,TIMEOUT,EXIT,UP,UP" } });
});
