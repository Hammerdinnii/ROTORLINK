/// <reference types="w3c-web-usb" />
// Enable root ADB over USB with DJI's own DUML command (ported from toolya's
// WebUSB client). Works with navigator.usb in the browser and with the `usb`
// package's WebUSB implementation in Node. Sends the firmware's known cmd_id
// only; the 0x60–0x6F scan of unknown commands needs allowScan (Developer mode).
import { device as contract, firmware, firmwareInfo, type FirmwareInfo } from "./contract.ts";
import { enablePlan, parseHandshake, type DumlPort } from "./duml.ts";
import { sleep } from "./device.ts";

export interface EnableResult {
  alreadyEnabled: boolean;
  firmware: FirmwareInfo;
  deviceName?: string | null;
  cmdId?: number;
}

export interface EnableOpts {
  log: (s: string) => void;
  /** Pick the device (default: requestDevice with DJI's vendor id). */
  pick?: () => Promise<USBDevice>;
  /** Called after the handshake; return false to stop before enabling. */
  confirmFirmware: (fw: FirmwareInfo) => Promise<boolean>;
  allowScan?: boolean;
  /** Shorter time limits (tests). */
  limits?: Partial<UsbLimits>;
}

export class UsbClaimError extends Error {
  readonly reason?: string;
  constructor(reason?: string) {
    super(`could not claim the goggles' DUML USB interface${reason ? ` (${reason})` : ""} — on Windows Interface 4 needs WinUSB (Zadig), on Linux check the udev rule for 2ca3, or close other programs using the goggles`);
    this.name = "UsbClaimError";
    this.reason = reason;
  }
}

/** WebUSB calls have no timeout, and on Windows one can stay pending for good: an interface
 * another program holds, an endpoint the goggles stop reading. A step that has not settled
 * within its limit fails with this, named, instead of leaving Connect spinning. */
export class UsbTimeoutError extends Error {
  readonly step: string;
  readonly ms: number;
  constructor(step: string, ms: number) {
    super(`${step}: no answer within ${ms / 1000} s`);
    this.name = "UsbTimeoutError";
    this.step = step;
    this.ms = ms;
  }
}

export type UsbLimits = { open: number; claim: number; transfer: number; release: number };
export const USB_LIMITS: UsbLimits = { open: 8000, claim: 8000, transfer: 3000, release: 3000 };

function within<T>(p: Promise<T>, ms: number, step: string): Promise<T> {
  let t: ReturnType<typeof setTimeout> | undefined;
  // a call that settles after its limit must not surface as an unhandled rejection
  p.catch(() => {});
  const late = new Promise<never>((_, reject) => { t = setTimeout(() => reject(new UsbTimeoutError(step, ms)), ms); });
  return Promise.race([p, late]).finally(() => clearTimeout(t));
}

const errText = (e: unknown) => e instanceof Error ? e.message : String(e);
const disconnected = (e: unknown) => /disconnected|NO_DEVICE/i.test(errText(e));
const goneError = () =>
  new Error("the goggles dropped off USB while connecting: wait until their menu shows, check the cable, then connect again");

async function closeQuietly(d: USBDevice, ms: number): Promise<void> {
  try { await within(d.close(), ms, "closing the goggles"); } catch { /* gone, or re-enumerating */ }
}

type Pipe = { iface: number; epOut: number; epIn: number };

export function adbInterfacePresent(d: USBDevice): boolean {
  for (const intf of d.configuration?.interfaces ?? [])
    for (const alt of intf.alternates)
      if (alt.interfaceClass === 0xff && alt.interfaceSubclass === 0x42 && alt.interfaceProtocol === 0x01) return true;
  return false;
}

/** The DUML pipes to try. A port's interface number comes first, with the endpoints that interface
 * actually has: the endpoint numbers depend on the USB mode (stock: 0x04/0x85 on interface 4;
 * ROTORLINK mode: 0x05/0x85). Then the port's endpoint numbers wherever they are. */
export function resolvePipes(d: USBDevice, ports: DumlPort[]): Pipe[] {
  const pipes: Pipe[] = [];
  const add = (p: Pipe) => { if (!pipes.some((q) => q.iface === p.iface)) pipes.push(p); };
  const bulk = (alt: USBAlternateInterface, dir: USBDirection) => alt.endpoints.find((e) => e.direction === dir && e.type === "bulk")?.endpointNumber;
  for (const p of ports) {
    const intf = d.configuration?.interfaces.find((i) => i.interfaceNumber === p.iface);
    const alt = intf?.alternates[0];
    const o = alt && bulk(alt, "out"), i = alt && bulk(alt, "in");
    if (alt?.interfaceClass === 0xff && o !== undefined && i !== undefined) { add({ iface: p.iface, epOut: o, epIn: i }); continue; }
    let found: Pipe | undefined;
    outer: for (const x of d.configuration?.interfaces ?? [])
      for (const a of x.alternates) {
        const outs = a.endpoints.filter((e) => e.direction === "out").map((e) => e.endpointNumber);
        const ins = a.endpoints.filter((e) => e.direction === "in").map((e) => e.endpointNumber);
        if (outs.includes(p.epOut) && ins.includes(p.epIn)) { found = { iface: x.interfaceNumber, epOut: p.epOut, epIn: p.epIn }; break outer; }
      }
    add(found ?? { iface: p.iface, epOut: p.epOut, epIn: p.epIn });
  }
  return pipes;
}

async function handshake(d: USBDevice, pipe: Pipe, packets: Uint8Array[], initCount: number, lim: UsbLimits, log: (s: string) => void): Promise<Uint8Array> {
  const chunks: Uint8Array[] = [];
  let done = false;
  let reading = true;
  const seen = () => new TextDecoder("latin1").decode(concat(chunks)).includes("</dji>");
  const reader = (async () => {
    while (reading) {
      try {
        const r = await d.transferIn(pipe.epIn, 1024);
        if (r.data?.byteLength) {
          chunks.push(new Uint8Array(r.data.buffer.slice(r.data.byteOffset, r.data.byteOffset + r.data.byteLength)));
          if (seen()) { done = true; reading = false; }
        }
      } catch { break; }
    }
  })();
  for (let i = 0; i < packets.length && !done; i++) {
    try { await within(d.transferOut(pipe.epOut, packets[i] as BufferSource), lim.transfer, `sending to interface ${pipe.iface}`); } catch (e) {
      log(`interface ${pipe.iface}: ${errText(e)}`);
      break;
    }
    await sleep(i < initCount ? 50 : 60);
  }
  for (let i = 0; i < 20 && !done; i++) await sleep(50);
  reading = false;
  void reader;
  return concat(chunks);
}

function concat(parts: Uint8Array[]): Uint8Array {
  const out = new Uint8Array(parts.reduce((s, p) => s + p.length, 0));
  let o = 0;
  for (const p of parts) { out.set(p, o); o += p.length; }
  return out;
}

/** Send packets until the device disconnects (= switched to ADB). */
async function sendUntilGone(usb: USB, d: USBDevice, pipe: Pipe, pkts: Uint8Array[], waitMs: number, lim: UsbLimits): Promise<number | null> {
  let gone = false;
  const onDisc = (e: USBConnectionEvent) => { if (e.device === d) gone = true; };
  usb.addEventListener("disconnect", onDisc);
  try {
    await sleep(200);
    for (const pkt of pkts) {
      // a failed send means the goggles went (they switch at once); one still pending only that
      // they did not take it, so the wait below decides
      try { await within(d.transferOut(pipe.epOut, pkt as BufferSource), lim.transfer, "sending the ADB command"); } catch (e) {
        if (!(e instanceof UsbTimeoutError)) return pkt[10];
      }
      const end = Date.now() + (pkts.length === 1 ? waitMs : 200);
      while (!gone && Date.now() < end) await sleep(100);
      if (gone) return pkt[10];
    }
    return null;
  } finally {
    usb.removeEventListener("disconnect", onDisc);
  }
}

export async function enableAdb(usb: USB, opts: EnableOpts): Promise<EnableResult> {
  const { log } = opts;
  const lim: UsbLimits = { ...USB_LIMITS, ...opts.limits };
  if (!opts.pick) log("choose the goggles in the browser's list…");
  const d = opts.pick ? await opts.pick() : await usb.requestDevice({ filters: [{ vendorId: contract.usb.vid }] });
  let gone = false;
  const onDisc = (e: USBConnectionEvent) => { if (e.device === d) gone = true; };
  usb.addEventListener("disconnect", onDisc);
  try {
    return await enableOn(usb, d, opts, lim, () => gone);
  } catch (e) {
    await closeQuietly(d, lim.release);
    throw gone || disconnected(e) ? goneError() : e;
  } finally {
    usb.removeEventListener("disconnect", onDisc);
  }
}

async function enableOn(usb: USB, d: USBDevice, opts: EnableOpts, lim: UsbLimits, gone: () => boolean): Promise<EnableResult> {
  const { log } = opts;
  // not the product name: on the goggles it carries the serial number, and logs get shared
  log("opening the goggles…");
  await within(d.open(), lim.open, "opening the goggles");
  if (d.configuration === null) await within(d.selectConfiguration(1), lim.open, "selecting the USB configuration");
  if (adbInterfacePresent(d)) {
    await closeQuietly(d, lim.release);
    log("ADB is already enabled");
    return { alreadyEnabled: true, firmware: firmwareInfo(null), deviceName: d.productName };
  }

  const probe = enablePlan(firmware.adb_cmd_id, []);
  let live: Pipe | undefined;
  let fwVersion: string | undefined;
  let claimed = 0;
  let claimErr: string | undefined;
  for (const pipe of resolvePipes(d, probe.ports)) {
    log(`claiming interface ${pipe.iface}…`);
    try { await within(d.claimInterface(pipe.iface), lim.claim, `claiming interface ${pipe.iface}`); } catch (e) {
      if (gone() || disconnected(e)) throw e;
      // a claim that never settles: the interface is held elsewhere, and so is the next one
      if (e instanceof UsbTimeoutError)
        throw new UsbClaimError(`interface ${pipe.iface} was not handed over within ${lim.claim / 1000} s: on Windows it probably has no WinUSB driver yet, or another program has the goggles open`);
      log(`interface ${pipe.iface}: ${errText(e)}`);
      claimErr ??= errText(e);
      continue;
    }
    claimed++;
    log(`handshake on interface ${pipe.iface}…`);
    const raw = await handshake(d, pipe, probe.handshake, probe.initCount, lim, log);
    if (gone()) throw goneError();
    const hs = parseHandshake(raw);
    fwVersion ??= hs.firmware;
    if (hs.ok) { live = pipe; break; }
    log(`interface ${pipe.iface}: no DJI answer (${raw.length} bytes back)`);
    try { await within(d.releaseInterface(pipe.iface), lim.release, `releasing interface ${pipe.iface}`); } catch { /* ignore */ }
  }
  if (!live) {
    await closeQuietly(d, lim.release);
    if (claimed === 0) throw new UsbClaimError(claimErr);
    throw new Error("the goggles did not answer on any DUML interface: wait until their menu shows (about 30 s after switching on), check the cable, then connect again");
  }
  const fw = firmwareInfo(fwVersion ?? null);
  log(`firmware ${fw.version ?? "unknown"} (${fw.status})`);
  if (!(await opts.confirmFirmware(fw))) {
    await closeQuietly(d, lim.release);
    throw new Error("stopped before enabling ADB");
  }

  const plan = enablePlan(fw.adbCmdId, opts.allowScan ? firmware.scan_cmd_ids : []);
  log(`enabling ADB (cmd_id 0x${fw.adbCmdId.toString(16)})…`);
  let cmdId = await sendUntilGone(usb, d, live, [plan.enable], 5000, lim);
  if (cmdId === null && opts.allowScan && plan.candidates.length) {
    log("no switch; scanning other cmd_ids (Developer mode)…");
    cmdId = await sendUntilGone(usb, d, live, plan.candidates, 0, lim);
  }
  await closeQuietly(d, lim.release);
  if (cmdId === null) throw new Error("the goggles did not switch to ADB");
  log(`ADB enabled (cmd_id 0x${cmdId.toString(16)}); the goggles reconnect in about 5 s`);
  return { alreadyEnabled: false, firmware: fw, deviceName: d.productName, cmdId };
}
