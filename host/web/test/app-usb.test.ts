import assert from "node:assert/strict";
import { test } from "node:test";
import { USB_CLASS, USB_PROTOCOL, USB_SUBCLASS, type LinkEvent } from "#core/link.ts";
import type { WebAdbDevice } from "../src/lib/webadb.ts";
import { appModule } from "./appmodule.ts";

test("losing a control link cannot fall back to another pair of goggles' ADB settings", async (t) => {
  const load = appModule(t, { connectControl: "(usb) => usb.fixtureLink" });

  let emit: ((event: LinkEvent) => void) | undefined;
  class Link {
    onEvent(fn: (event: LinkEvent) => void) { emit = fn; }
    can() { return false; }
    async close() {}
    async status() { return { rld: '{"ok":true,"installed":true}' }; }
    async getConfig() { return { mods: [{ mod: "network", values: [{ key: "ap_psk", value: "fixture-b" }] }] }; }
  }
  class Usb {
    vendorId = 1;
    configurations = [{ interfaces: [{ alternates: [{ interfaceClass: USB_CLASS, interfaceSubclass: USB_SUBCLASS,
      interfaceProtocol: USB_PROTOCOL.control0 }] }] }];
    fixtureLink = new Link();
    constructor(readonly serialNumber: string) {}
  }
  class AdbFixture {
    closes = 0;
    constructor(readonly usb: Usb) {}
    async close() { this.closes++; }
    async sh() { return { code: 0, out: JSON.stringify({ ok: true, config: { ap_psk: `fixture-${this.usb.serialNumber}` } }) }; }
  }
  const a = new AdbFixture(new Usb("a")), b = new Usb("b");
  const asAdb = (fixture: AdbFixture) => fixture as unknown as WebAdbDevice;
  Object.defineProperty(navigator, "usb", { configurable: true, value: { async getDevices() { return [b]; }, addEventListener() {} } });
  t.after(() => Reflect.deleteProperty(navigator, "usb"));
  const { app } = await load();
  const password = async () => (await app.g?.getConfig("network"))?.ap_psk;
  const loseLink = () => {
    app.disconnected = true;
    assert.ok(emit);
    emit({ $case: "closing", closing: { reason: "fixture" } });
  };
  app.dev = asAdb(a);
  app.usb = a.usb as unknown as USBDevice;
  await app.reconnect();
  assert.equal(app.usb, b);
  assert.equal(await password(), "fixture-b");
  const keptAfterAdopt = app.dev;
  loseLink();
  assert.equal(await password(), undefined);
  assert.equal(keptAfterAdopt, null);
  assert.equal(app.usb, b);
  assert.equal(app.dev, null);
  assert.equal(a.closes, 1);

  const bAdb = new AdbFixture(new Usb("b"));
  app.dev = asAdb(bAdb);
  app.disconnected = false;
  await app.reconnect();
  loseLink();
  assert.equal(await password(), "fixture-b");
  assert.equal(app.g?.via, "adb");
  assert.equal(bAdb.closes, 0);

  const stale = new AdbFixture(new Usb("a"));
  app.disconnected = false;
  await app.reconnect();
  app.dev = asAdb(stale);
  loseLink();
  assert.equal(await password(), undefined);
  assert.equal(app.dev, null);
  assert.equal(stale.closes, 1);

  await t.test("a discarded ADB reconnect releases its newly opened transport", { timeout: 2000 }, async () => {
    class ReopeningAdb extends AdbFixture {
      claimed = true;
      entered = Promise.withResolvers<void>();
      resume = Promise.withResolvers<void>();
      async sh(): Promise<never> { throw new Error("ADB status read failed"); }
      async reconnect() {
        this.entered.resolve();
        await this.resume.promise;
        this.claimed = true;
      }
      async close() {
        await super.close();
        this.claimed = false;
      }
    }
    for (const serial of ["a", "b"]) {
      const adb = new ReopeningAdb(new Usb(serial));
      app.dev = asAdb(adb);
      app.usb = adb.usb as unknown as USBDevice;
      app.disconnected = false;
      const refreshed = app.refresh();
      await adb.entered.promise;
      await app.reconnect();
      assert.equal(app.usb, b);
      adb.resume.resolve();
      await refreshed;
      assert.equal(adb.claimed, serial === "b", `ADB for ${serial} after B's link takes over`);
      assert.equal(app.dev, serial === "b" ? asAdb(adb) : null);
      assert.equal(adb.closes, serial === "b" ? 0 : 2);
      await app.disconnect();
      assert.equal(adb.claimed, false);
    }
  });
});
