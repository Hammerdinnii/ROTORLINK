// The support report: everything the goggles log, unfiltered, in one JSON file. The web app's
// "Download report" and `rl logs --report` write it. No serial numbers: status and the logs
// carry none, and nothing here reads DJI's identity files.
import { devPath, device } from "./contract.ts";
import { shq, type Device } from "./device.ts";
import { log, type RldStatus } from "./rld.ts";
import { selinuxMode } from "./selinux.ts";

export interface Report {
  report: 1;
  created: string;
  /** who made it: "web 0.1.0 (abc123)", "rl 0.1.0" */
  client: string;
  firmware: string | null;
  selinux: string;
  status: RldStatus | null;
  /** every log the platform keeps, whole, every level; rotated copies included */
  logs: Record<string, string>;
  /** the host's own log (the browser's USB/ADB steps), when the caller has one; no serial numbers */
  host?: string[];
}

/** Both rotations of rotorlink.log (rld caps each at the contract's log_bytes, so "all" fits). */
const ALL_LINES = Math.ceil((2 * device.limits.log_bytes) / 40);

export async function collectReport(dev: Device, o: { client: string; firmware: string | null; status: RldStatus | null; host?: string[] }): Promise<Report> {
  const logs: Record<string, string> = { "rotorlink.log": await log(dev, ALL_LINES).catch((e) => `(unreadable: ${e})`) };
  for (const mod of ["pcdisplay", "screencast"]) {
    const bridge = devPath("run", `${mod}/${device.files.bridge_log}`);
    for (const p of [`${bridge}.1`, bridge]) {
      const r = await dev.sh(`cat ${shq(p)} 2>/dev/null`);
      if (r.code === 0 && r.out) logs[p.split("/").slice(-2).join("/")] = r.out;
    }
  }
  for (const f of ["last_crash", "last_boot"]) {
    const r = await dev.sh(`cat ${shq(devPath("state", f))} 2>/dev/null`);
    if (r.code === 0 && r.out) logs[`state/${f}`] = r.out;
  }
  return {
    report: 1,
    created: new Date().toISOString(),
    client: o.client,
    firmware: o.firmware,
    selinux: await selinuxMode(dev).catch(() => "unknown"),
    status: o.status,
    logs,
    host: o.host,
  };
}
