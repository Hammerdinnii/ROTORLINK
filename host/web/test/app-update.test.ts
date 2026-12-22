import assert from "node:assert/strict";
import { test } from "node:test";
import type { Bundle } from "#core/bundle.ts";
import type { RldStatus } from "#core/rld.ts";
import { appModule } from "./appmodule.ts";

const bundle = (version: string, mods: Record<string, string>) => ({
  meta: { version, mods: Object.entries({ "core.menu": "1.0.0", ...mods }).map(([id, v]) => ({ manifest: { id, name: id, version: v }, files: [] })) },
}) as unknown as Bundle;
const installed = (version: string, mods: Record<string, string>) => ({
  installed: true, version, mods: Object.entries({ "core.menu": "1.0.0", ...mods })
    .map(([id, v]) => ({ id, version: v, kind: id.startsWith("core.") ? "core" : "mod" })),
}) as unknown as RldStatus;

test("without a marketplace an update and a downgrade carry the installed mods", async (t) => {
  const { app } = await appModule(t)();
  app.bundle = bundle("0.2.0", { alpha: "1.1.0", beta: "1.0.0", gamma: "1.0.0" });

  app.status = installed("0.1.0", { alpha: "1.0.0", beta: "1.0.0" });
  assert.deepEqual(app.update?.selection, ["alpha", "beta"]);
  assert.deepEqual(app.update?.changed.map((c) => c.id), ["alpha"]);
  assert.deepEqual(app.update?.gone, []);

  // a mod the site doesn't have is named, since the update can't keep it
  app.status = installed("0.1.0", { alpha: "1.0.0", outside: "1.0.0" });
  assert.deepEqual([app.update?.selection, app.update?.gone], [["alpha"], ["outside"]]);
  // and is no reason for an update by itself
  app.status = installed("0.2.0", { alpha: "1.1.0", outside: "1.0.0" });
  assert.equal(app.update, null);

  // no mods installed: none are added
  app.status = installed("0.1.0", {});
  assert.deepEqual(app.update?.selection, []);

  app.status = installed("0.3.0", { alpha: "1.0.0" });
  assert.equal(app.downgrade, null);
  app.devMode = true;
  assert.deepEqual(app.downgrade?.selection, ["alpha"]);
});

test("with a marketplace the bundle's update leaves the installed mods to it", async (t) => {
  const { app } = await appModule(t, { marketplace: true })();
  app.bundle = bundle("0.2.0", {});
  app.status = installed("0.1.0", { alpha: "1.0.0" });
  assert.equal(app.update?.to, "0.2.0");
  assert.deepEqual(app.update?.gone, []);
});
