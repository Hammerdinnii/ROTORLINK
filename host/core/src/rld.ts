// Client for the on-device rld binary (all commands print one JSON object).
import { RLD, device } from "./contract.ts";
import { shq, type Device } from "./device.ts";

export interface RldStatus {
  ok: true;
  rld: string;
  installed: boolean;
  version?: string;
  dir?: string;
  index_error?: string;
  mods?: { id: string; version: string; kind: "core" | "mod" }[];
  other_versions: string[];
  boot_start_installed: boolean;
  /** the /cache trigger is planted for the next boot; null: the ADB shell may not read /cache
   * under enforcing */
  boot_trigger: boolean | null;
  armed: boolean;
  disabled: boolean;
  attempts: number;
  attempts_max: number;
  build: { current: string; installed: string | null };
  last_boot: string | null;
  last_crash: string | null;
  session: { running: boolean; info: string | null; health: string | null };
  stock_ui: string;
  vendor_ro: boolean | null;
  /** RAM try mounted over the vendor root */
  ram: boolean;
  /** first problem in the directory tree (read-only check), null when fine */
  tree: string | null;
  /** ROTORLINK USB mode (own control 0, control 1 and video interfaces; ADB without DUML):
   * enabled = the setting, applied at boot start; active = the goggles are in it now.
   * Absent from older rld versions. */
  usb?: { enabled: boolean; active: boolean };
  /** the goggles' own battery, from the pack's MCU report (the log line dji_sys keeps);
   * null while no report was read, absent from older rld versions. `temp_c10`: tenths of °C */
  battery?: { soc: number; charging: boolean; temp_c10: number } | null;
}

export type RldResult = { ok: true; [k: string]: unknown } | { ok: false; error: string };

export async function rld(dev: Device, args: string, bin = RLD): Promise<RldResult> {
  const r = await dev.sh(`${bin} ${args} 2>&1`);
  const line = r.out.trim().split("\n").filter((l) => l.startsWith("{")).pop();
  // a config reply carries passwords: never repeated in an error, whole or cut short
  const raw = args.startsWith("config") ? "" : r.out.trim().slice(-200);
  if (!line) return { ok: false, error: `rld ${args.split(" ")[0]}: no answer (${raw || `exit ${r.code}`})` };
  try {
    return JSON.parse(line) as RldResult;
  } catch {
    return { ok: false, error: `rld ${args.split(" ")[0]}: bad answer (${line.length} bytes, not JSON)` };
  }
}

export async function rldOk(dev: Device, args: string, bin = RLD): Promise<Record<string, unknown>> {
  const r = await rld(dev, args, bin);
  if (!r.ok) throw new Error(r.error);
  return r;
}

/** null when ROTORLINK is not installed (no rld on the goggles). */
export async function status(dev: Device): Promise<RldStatus | null> {
  // one round trip: whether rld is there, and its status
  const r = await dev.sh(`if [ -x ${shq(RLD)} ]; then ${RLD} status 2>&1; else echo ${NO_RLD}; fi`);
  if (r.out.includes(NO_RLD)) return null;
  const line = r.out.trim().split("\n").filter((l) => l.startsWith("{")).pop();
  if (!line) throw new Error(`rld status: no answer (${r.out.trim().slice(-200) || `exit ${r.code}`})`);
  const j = JSON.parse(line) as RldResult;
  if (!j.ok) throw new Error(j.error);
  return j as unknown as RldStatus;
}
const NO_RLD = "RL_NO_RLD";

export const isHealthy = (s: RldStatus | null) => !!s?.session.running && /healthy=1/.test(s.session.info ?? "");

/** The module the last crash points at, from "…; suspect=<id>; …" */
export function suspect(s: RldStatus | null): string | null {
  const m = s?.last_crash?.match(/suspect=([A-Za-z0-9._-]+)/);
  return m && m[1] !== "unknown" ? m[1] : null;
}

export async function log(dev: Device, lines = 300): Promise<string> {
  const r = await rld(dev, `log -n ${lines}`);
  return r.ok ? String(r.log ?? "") : "";
}

export async function journal(dev: Device, text: string): Promise<void> {
  await rld(dev, `journal ${shq(text.replace(/[\r\n]/g, " ").slice(0, 300))}`);
}

/** Start a session now, the way boot does: `rld` (and with it the modded UI, the mods and
 * the apps) in the stock UI's domain (`su` may `runcon` into it only while permissive). init only
 * knows our service after the boot trigger made it parse the rc, and `setprop` reports success
 * either way, so `ctl.start` is no path here. */
export async function start(dev: Device): Promise<void> {
  await rldOk(dev, "start --detach", `runcon ${device.init.session_domain} ${RLD}`);
}

/** Put the goggles into the ROTORLINK USB mode now, without a power-on start (the mode a boot
 * start enters by itself). `rld usb switch` runs in the session's domain like `start` (init's
 * property service only lets that domain change the USB config), answers first and switches
 * about three seconds later, which ends this ADB connection: the goggles come back as the same
 * USB device with the control interfaces, and stay in the mode until the next power-cycle. */
export async function switchUsb(dev: Device): Promise<{ switching: boolean }> {
  const r = await rld(dev, "usb switch", `runcon ${device.init.session_domain} ${RLD}`);
  if (!r.ok) throw new Error(r.error);
  return { switching: r.switching === true };
}
