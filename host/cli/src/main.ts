// rl — ROTORLINK CLI. Every command supports --json; exit code 0 = success.
// Commands live here (build, proto: build.ts, gen.ts, genproto.ts), commands.ts (device), web.ts
// (web) and devtest.ts (tests). Those for developing ROTORLINK itself are `rl dev <command>`
// (registered as "dev <command>"); the old top-level names of the moved ones still work, unlisted.
import { build, buildVersion, packMod } from "./build.ts";
import "./commands.ts";
import "./mod-attest.ts";
import "./devtest.ts";
import "./mod-fetch.ts";
import "./mod-proxy.ts";
import "./mod-proxy-admin.ts";
import "./ui.ts";
import { generateModProto, generateProto, generateProtoTs } from "./genproto.ts";
import { VALIDATORS_PATH, writeValidators } from "./genschema.ts";
import { alias, commands, DEV, MOD, register, ROOT, type Args, type Out } from "./registry.ts";
import "./web.ts";

export function parseArgs(argv: string[]): Args {
  const flags = new Map<string, string | true>();
  const pos: string[] = [];
  const modRemovals: (string | true)[] = [];
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "--") { pos.push(...argv.slice(i + 1)); break; }
    if (a.startsWith("--")) {
      const eq = a.indexOf("=");
      if (eq > 0) {
        const key = a.slice(2, eq), value = a.slice(eq + 1);
        flags.set(key, value);
        if (key === "remove") modRemovals.push(value);
      } else {
        flags.set(a.slice(2), true);
        if (a === "--remove") modRemovals.push(true);
      }
    } else if (a === "-f") flags.set("follow", true);
    else pos.push(a);
  }
  let cmd = pos.shift() ?? "help";
  if (cmd === "dev") cmd = pos.length ? `${DEV}${pos.shift()}` : "help";
  if (cmd === "mod") {
    cmd = pos.length ? `${MOD}${pos.shift()}` : "help";
    if (cmd === `${MOD}proxy` && ["token", "yank", "attestation", "drop"].includes(pos[0] ?? "")) {
      const group = pos.shift()!;
      cmd += ` ${group}`;
      if (group !== "token" && pos.length) cmd += ` ${pos.shift()}`;
    }
  }
  return { cmd, pos, flags, modRemovals, json: flags.has("json") };
}

register(`${DEV}build`, {
  summary: "regenerate generated code, compile runtime, core and mods with the NDK; write out/rotorlink-<version>.zip; --no-cache: compile everything without the object cache (release builds)",
  usage: "rl dev build [--only=<id,...>|--core-only] [--experimental] [--no-cache] [--out=<dir>]",
  run: async (a, out) => {
    const only = typeof a.flags.get("only") === "string" ? String(a.flags.get("only")).split(",") : undefined;
    const output = a.flags.get("out");
    if (output === true || output === "") throw new Error("--out needs a directory");
    if (typeof a.flags.get("core-only") === "string") throw new Error("--core-only takes no value");
    const r = await build(ROOT, { only, out: output, coreOnly: a.flags.has("core-only"), experimental: a.flags.has("experimental"), noCache: a.flags.has("no-cache"), log: a.json ? undefined : (s) => out(s) });
    for (const w of r.warnings) out(`warning: ${w}`);
    out(`${r.zip}: ${r.mods.length} module(s), ${r.files.length} files, ${(r.bytes / 1024).toFixed(0)} KB code`, { ok: true, ...r });
    return 0;
  },
});

register(`${DEV}pack`, {
  summary: "build a standalone mod release from an external directory and optional prebuilt panel",
  usage: "rl dev pack --dir=<mod checkout> [--panel=<built panel directory>]",
  run: async (a, out) => {
    const dir = a.flags.get("dir"), panel = a.flags.get("panel");
    if (typeof dir !== "string" || panel === true) throw new Error("use --dir=<mod checkout> and optionally --panel=<built panel directory>");
    const result = await packMod(ROOT, dir, panel, a.json ? undefined : (s) => out(s));
    for (const warning of result.warnings) if (!a.json) out(`warning: ${warning}`);
    out(result.zip, { ok: true, ...result });
    return 0;
  },
});

register(`${DEV}panel`, {
  summary: "build a standalone mod panel into a self-contained HTML directory",
  usage: "rl dev panel --dir=<mod checkout>",
  run: async (a, out) => {
    for (const flag of a.flags.keys())
      if (!["dir", "json"].includes(flag)) throw new Error(`unknown panel option --${flag}`);
    const dir = a.flags.get("dir");
    if (typeof dir !== "string" || !dir) throw new Error("--dir needs a mod checkout");
    const { buildPanel } = await import("./panel-build.ts");
    const panel = await buildPanel(ROOT, dir);
    out(panel, { ok: true, panel });
    return 0;
  },
});

register(`${DEV}proto`, {
  summary: "regenerate the control link protobuf code; --ts-only generates only the host TypeScript",
  usage: "rl dev proto [--ts-only]",
  run: async (a, out) => {
    for (const flag of a.flags.keys())
      if (!["ts-only", "json"].includes(flag)) throw new Error(`unknown proto option --${flag}`);
    const changed = a.flags.has("ts-only") ? generateProtoTs(ROOT) : generateProto(ROOT);
    out(changed.length ? changed.map((c) => `updated ${c}`).join("\n") : "up to date", { ok: true, changed });
    return 0;
  },
});

register(`${DEV}proto-mod`, {
  summary: "regenerate the protobuf code declared by a standalone mod",
  usage: "rl dev proto-mod --dir=<mod checkout>",
  run: (a, out) => {
    for (const flag of a.flags.keys())
      if (!["dir", "json"].includes(flag)) throw new Error(`unknown proto-mod option --${flag}`);
    const dir = a.flags.get("dir");
    if (typeof dir !== "string" || !dir) throw new Error("--dir needs a mod checkout");
    const changed = generateModProto(dir);
    out(changed.map((file) => `updated ${file}`).join("\n"), { ok: true, changed });
    return 0;
  },
});

register(`${DEV}schema`, {
  summary: "regenerate JSON Schema validators",
  usage: "rl dev schema",
  run: (a, out) => {
    for (const flag of a.flags.keys())
      if (flag !== "json") throw new Error(`unknown schema option --${flag}`);
    const changed = writeValidators(ROOT);
    out(changed ? `updated ${VALIDATORS_PATH}` : "up to date", { ok: true, changed });
    return 0;
  },
});

// moved under `rl dev`; the old names keep working (scripts, notes, habits) but are not listed
for (const c of ["build", "proto", "push", "shell", "open", "snap", "key"]) alias(c, `${DEV}${c}`);

const WIDTH = Math.min(Math.max(process.stdout.columns || 100, 60), 100);

/** Break text at spaces into lines of at most `width` characters. */
function wrap(text: string, width: number): string[] {
  const lines: string[] = [];
  let line = "";
  for (const word of text.split(" ")) {
    if (line && line.length + 1 + word.length > width) { lines.push(line); line = word; }
    else line = line ? `${line} ${word}` : word;
  }
  if (line) lines.push(line);
  return lines;
}

/** The program's legal notices: toolya's AGPL section 7(b) term asks for its attribution here (NOTICE). */
export const VERSION_NOTICE = [
  "Copyright (C) 2026 Hammerdinnii and ROTORLINK contributors. AGPL-3.0-or-later, without warranty; see LICENSE.",
  "Portions Copyright (c) 2026 Zuim, and (c) 2026 grom-labs: toolya — https://toolya.dev",
  "and natartos; see NOTICE.",
  "Not affiliated with, authorized, or endorsed by DJI.",
];

function version(out: Out) {
  const v = buildVersion(ROOT);
  out([`rl (ROTORLINK) ${v}`, ...VERSION_NOTICE].join("\n"), { ok: true, version: v, notice: VERSION_NOTICE });
}

function help(out: Out) {
  const lines = [
    "rl — ROTORLINK CLI (Node >= 24). Add --json to any command for machine output.",
    "Device commands use the system adb; --serial=S picks a device. --version: version and notices.",
    "",
  ];
  const listed = Object.entries(commands).filter(([, c]) => !c.hidden);
  const list = (prefix: string) => {
    // the usage on a line of its own, its description below it, wrapped (never at the terminal's edge)
    for (const [n, c] of listed)
      if (prefix ? n.startsWith(prefix) : !n.startsWith(DEV) && !n.startsWith(MOD))
        lines.push(`  ${c.usage}`, ...wrap(c.summary, WIDTH - 6).map((l) => `      ${l}`));
  };
  list("");
  lines.push("", "Mod marketplace:");
  list(MOD);
  lines.push("", "Developing ROTORLINK (build this tree, try it in RAM, drive the goggles, test):");
  list(DEV);
  out(lines.join("\n"), { ok: true, commands: Object.fromEntries(listed.map(([n, c]) => [n, c.usage])) });
}

export async function main(argv: string[]): Promise<number> {
  const a = parseArgs(argv);
  const out: Out = (human, data) => {
    if (a.json) process.stdout.write(JSON.stringify(data ?? { ok: true, message: human }) + "\n");
    else if (human) process.stdout.write(human + "\n");
  };
  if (a.cmd === "version" || (a.cmd === "help" && a.flags.has("version"))) { version(out); return 0; }
  if (a.cmd === "help" || a.flags.has("help")) { help(out); return 0; }
  const c = commands[a.cmd];
  if (!c) {
    out(`unknown command: ${a.cmd} (see ./rl help)`, { ok: false, error: `unknown command ${a.cmd}` });
    return 2;
  }
  try {
    return await c.run(a, out);
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e);
    out(`error: ${msg}`, { ok: false, error: msg });
    return 1;
  }
}

main(process.argv.slice(2)).then((code) => process.exit(code));
