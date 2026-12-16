"""CLI for the plugin platform.

::

    opendj plugins                      # every plugin: built-in and third-party, with state
    opendj plugins folder               # where third-party plugin folders go
    opendj plugins new ID [--name N]    # write a working plugin to start from (trusted for development)
    opendj plugins trust ID [--dev]     # allow a third-party plugin to run (pinned to its files)
    opendj plugins untrust ID           # stop it running

Trusting runs nothing by itself: the plugin loads the next time OPENDJ starts
(the GUI, the dashboard or a CLI command).
"""
from __future__ import annotations


def add_parsers(sub, context_and_registry, fail, version: str) -> None:

    def list_plugins(reg) -> int:
        print(f"\nROTORLINK {version}: plugins\n")
        for pid, s in reg.statuses().items():
            flag = "available" if s["available"] else "unavailable"
            state = "installed" if s["installed"] else "not installed"
            run = " · running" if s["running"] else ""
            third = s.get("origin") == "third-party"
            by = f", by {s['author']}" if s.get("author") else ""
            ver = f", v{s['version']}" if s.get("version") else ""
            tag = f"third-party{by}{ver}; " if third else ""
            print(f"  [{s['order']}] {s['name']:<22} ({tag}{s['maturity']}, {flag})  id: {pid}")
            print(f"      {s['summary']}")
            print(f"      {state}{run} — {s['detail']}")
        print("\nAdd your own: rotorlink plugins new my_plugin   (docs/legacy/PLUGINS.md)\n")
        return 0

    def plugins(args) -> int:
        from .core.errors import OpendjError
        from .plugins import external, scaffold

        _, _, pctx, reg = context_and_registry(console=False)
        cmd = args.plugins_cmd or "list"
        folder = external.plugins_dir(pctx.paths)
        if cmd == "list":
            return list_plugins(reg)
        if cmd == "folder":
            folder.mkdir(parents=True, exist_ok=True)
            print(folder)
            return 0
        if cmd == "new":
            if args.id in {p.id for p in reg.all()}:
                return fail(OpendjError(f"A plugin with the id '{args.id}' already exists."))
            try:
                out = scaffold.write(folder / args.id, args.id, args.name or "", args.author or "")
            except (ValueError, FileExistsError) as exc:
                return fail(OpendjError(str(exc)))
            external.TrustStore(pctx.paths).trust(external.read_manifest(out), pinned=False)
            print(f"\nNew plugin in {out}")
            print("  plugin.json   its id, name and entry point")
            print("  plugin.py     the code: a flight timer to change into your own feature")
            print("\nTrusted for development (it runs as you edit it). Next:")
            print(f"  rotorlink install {args.id}")
            print(f"  rotorlink plugins trust {args.id}     # pin trust to these files before you share it\n")
            return 0
        found = {m.id: m for m in external.discover(pctx.paths)}
        m = found.get(args.id)
        store = external.TrustStore(pctx.paths)
        if cmd == "trust":
            if m is None:
                built_in = args.id in {p.id for p in reg.all() if p.origin == "built-in"}
                hint = ("Built-in plugins need no trust." if built_in
                        else f"Third-party plugins are folders in {folder} or installed packages.")
                return fail(OpendjError(f"No third-party plugin '{args.id}'.", hint=hint))
            if m.problems:
                return fail(OpendjError(f"'{args.id}' cannot load: " + "; ".join(m.problems)))
            store.trust(m, pinned=not args.dev)
            what = "as it changes (development)" if args.dev else "pinned to its current files"
            if m.source == "package":
                what = "for this version" if not args.dev else what
            print(f"Trusted '{m.name}' ({m.where}), {what}.")
            print("It loads the next time ROTORLINK starts. Then: rotorlink install " + m.id)
            return 0
        if cmd == "untrust":
            if not store.untrust(args.id):
                print(f"'{args.id}' was not trusted.")
                return 0
            print(f"'{args.id}' will not run any more (from the next start).")
            if pctx.is_recorded_installed(args.id):
                print("It is still recorded as installed: trust it again to uninstall it cleanly.")
            return 0
        return 1

    sp = sub.add_parser("plugins", help="list plugins; add, trust or untrust third-party ones")
    psub = sp.add_subparsers(dest="plugins_cmd")
    psub.add_parser("list", help="every plugin and its state (the default)")
    psub.add_parser("folder", help="print the folder third-party plugins go in")
    pn = psub.add_parser("new", help="write a working plugin to start from")
    pn.add_argument("id", help="2-40 characters: a-z, 0-9, _")
    pn.add_argument("--name", help="display name")
    pn.add_argument("--author")
    pt = psub.add_parser("trust", help="allow a third-party plugin to run")
    pt.add_argument("id")
    pt.add_argument("--dev", action="store_true",
                    help="trust the folder as it changes (only for a plugin you are writing)")
    pu = psub.add_parser("untrust", help="stop a third-party plugin from running")
    pu.add_argument("id")
    sp.set_defaults(func=plugins, plugins_cmd=None)
