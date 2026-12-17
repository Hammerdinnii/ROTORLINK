/// <reference types="w3c-web-usb" />
// The DUML pipe follows interface 4's own endpoints in every USB mode, and enabling ADB never
// hangs on a WebUSB call that does not settle (Windows: a held interface, an unread endpoint).
import assert from "node:assert/strict";
import { test } from "node:test";
import { enablePlan } from "../src/duml.ts";
import { firmware } from "../src/contract.ts";
import { enableAdb, resolvePipes, UsbClaimError, UsbTimeoutError } from "../src/usb.ts";

type If = { n: number; cls: [number, number, number]; eps: [number, "in" | "out"][] };
function fakeDevice(ifs: If[]): USBDevice {
  const interfaces = ifs.map((i) => ({
    interfaceNumber: i.n,
    alternates: [{
      interfaceClass: i.cls[0], interfaceSubclass: i.cls[1], interfaceProtocol: i.cls[2],
      endpoints: i.eps.map(([endpointNumber, direction]) => ({ endpointNumber, direction, type: "bulk" })),
    }],
  }));
  return { configuration: { interfaces } } as unknown as USBDevice;
}
const bulkIf = (n: number, out: number, inp: number, cls: [number, number, number] = [0xff, 0x43, 1]): If =>
  ({ n, cls, eps: [[out, "out"], [inp, "in"]] });
const ports = enablePlan(firmware.adb_cmd_id, []).ports;

test("stock mode: interface 4 with endpoints 4 OUT / 5 IN", () => {
  // rndis 0-1, mass storage 2, DJI bulk 3-7 (as read from the goggles)
  const d = fakeDevice([
    { n: 0, cls: [0xe0, 1, 3], eps: [[2, "in"]] }, { n: 1, cls: [0x0a, 0, 0], eps: [[1, "in"], [1, "out"]] },
    { n: 2, cls: [8, 6, 0x50], eps: [[3, "in"], [2, "out"]] },
    bulkIf(3, 3, 4), bulkIf(4, 4, 5), bulkIf(5, 5, 6), bulkIf(6, 6, 7), bulkIf(7, 7, 8),
  ]);
  assert.deepEqual(resolvePipes(d, ports)[0], { iface: 4, epOut: 4, epIn: 5 });
});

test("ROTORLINK mode: interface 4 keeps DUML but its endpoints move to 5 / 5", () => {
  // control 0, control 1, mass storage, DJI bulk 3-7, ADB 8, video 9 (as enumerated on Windows)
  const d = fakeDevice([
    bulkIf(0, 1, 1, [0xff, 0x54, 1]), bulkIf(1, 2, 2, [0xff, 0x54, 2]),
    { n: 2, cls: [8, 6, 0x50], eps: [[3, "in"], [3, "out"]] },
    bulkIf(3, 4, 4), bulkIf(4, 5, 5), bulkIf(5, 6, 6), bulkIf(6, 7, 7), bulkIf(7, 8, 8),
    bulkIf(8, 9, 9, [0xff, 0x42, 1]), bulkIf(9, 10, 10, [0xff, 0x54, 3]),
  ]);
  assert.deepEqual(resolvePipes(d, ports)[0], { iface: 4, epOut: 5, epIn: 5 });
});

// ---- enableAdb with a scripted device ------------------------------------------------------

const never = <T>() => new Promise<T>(() => {});
const stockIfs = [
  { n: 1, cls: [0x0a, 0, 0] as [number, number, number], eps: [[1, "in"], [1, "out"]] as [number, "in" | "out"][] },
  bulkIf(3, 3, 4), bulkIf(4, 4, 5), bulkIf(5, 5, 6),
];
const answer = new TextEncoder().encode('<dji><device id="wm170"><firmware formal="01.00.1600"/></device></dji>');

type Script = Partial<Record<"open" | "claimInterface" | "transferOut" | "transferIn", (...a: unknown[]) => Promise<unknown>>>;
function scripted(script: Script) {
  const usb = new EventTarget();
  const calls: string[] = [];
  const base = fakeDevice(stockIfs) as unknown as Record<string, unknown>;
  const d = Object.assign(base, {
    productName: "Goggles3-SERIAL0000",
    open: script.open ?? (async () => {}),
    close: async () => { calls.push("close"); },
    selectConfiguration: async () => {},
    claimInterface: script.claimInterface ?? (async () => {}),
    releaseInterface: async () => {},
    transferOut: script.transferOut ?? (async () => ({ status: "ok", bytesWritten: 0 })),
    transferIn: script.transferIn ?? (() => never()),
  }) as unknown as USBDevice;
  const lines: string[] = [];
  const run = () => enableAdb(usb as unknown as USB, {
    log: (l) => lines.push(l), pick: async () => d, confirmFirmware: async () => true,
    limits: { open: 60, claim: 60, transfer: 60, release: 60 },
  });
  const unplug = () => usb.dispatchEvent(Object.assign(new Event("disconnect"), { device: d }));
  return { run, lines, calls, unplug };
}

test("enableAdb: a claim that never settles fails as a claim error naming the interface", async () => {
  const s = scripted({ claimInterface: () => never() });
  await assert.rejects(s.run(), (e: unknown) => e instanceof UsbClaimError && /interface 4 was not handed over/.test(e.message));
  assert.ok(s.calls.includes("close"), "the device is closed again");
  assert.ok(s.lines.includes("claiming interface 4…"));
  assert.ok(!s.lines.some((l) => l.includes("SERIAL")), "the product name carries the serial: never logged");
});

test("enableAdb: opening that never settles fails with a timeout naming the step", async () => {
  const s = scripted({ open: () => never() });
  await assert.rejects(s.run(), (e: unknown) => e instanceof UsbTimeoutError && e.step === "opening the goggles");
});

test("enableAdb: sends the goggles never take end in 'did not answer', with the stuck send logged", async () => {
  const s = scripted({
    transferOut: () => never(),
    // interface 1 is the network adapter's, held by Windows' own driver
    claimInterface: async (n) => { if (n === 1) throw new Error("Unable to claim interface."); },
  });
  await assert.rejects(s.run(), /did not answer on any DUML interface/);
  assert.ok(s.lines.some((l) => l === "interface 4: sending to interface 4: no answer within 0.06 s"), s.lines.join("\n"));
  assert.ok(s.lines.includes("interface 1: Unable to claim interface."));
});

test("enableAdb: goggles that drop off USB mid-claim get the cable advice, not the driver box", async () => {
  const s = scripted({ claimInterface: async () => { throw new Error("Failed to execute 'claimInterface' on 'USBDevice': The device was disconnected."); } });
  await assert.rejects(s.run(), (e: unknown) => !(e instanceof UsbClaimError) && /dropped off USB/.test((e as Error).message));
});

test("enableAdb: a DJI answer, then the ADB command, then the goggles leave: enabled", async () => {
  const enable = enablePlan(firmware.adb_cmd_id, []).enable;
  let s: ReturnType<typeof scripted> | undefined = undefined;
  let answered = false;
  s = scripted({
    transferIn: async () => {
      if (answered) return never();
      answered = true;
      return { status: "ok", data: new DataView(answer.buffer) };
    },
    transferOut: async (_ep, pkt) => {
      // the ADB command is what makes them re-enumerate
      if (Buffer.from(pkt as Uint8Array).equals(Buffer.from(enable))) setTimeout(() => s?.unplug(), 10);
      return { status: "ok", bytesWritten: (pkt as Uint8Array).length };
    },
  });
  const r = await s!.run();
  assert.equal(r.alreadyEnabled, false);
  assert.equal(r.firmware.version, "01.00.1600");
  assert.equal(r.cmdId, firmware.adb_cmd_id);
});
