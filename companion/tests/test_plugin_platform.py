"""The plugin platform: third-party plugins, trust, the guard, the scope, the scaffold."""
import dataclasses
import json
from pathlib import Path

import pytest

from opendj.__main__ import main
from opendj.core.config import AppPaths, Config
from opendj.core.errors import OpendjError
from opendj.core.events import EventBus
from opendj.plugins import build_registry, external, scaffold
from opendj.plugins.base import API_VERSION, Plugin
from opendj.plugins.context import PluginContext
from opendj.plugins.guard import GuardedAdb, PluginBlocked, check_command, check_push, scratch_dir

REPO = Path(__file__).resolve().parents[2]
BUILT_IN = ["sim_display", "osd_menu", "osd_font", "native_video", "analog_vrx", "pip", "dji_ui_theme"]


@pytest.fixture
def ctx(tmp_path):
    paths = dataclasses.replace(AppPaths.resolve(), data=tmp_path, logs=tmp_path / "logs",
                                config_file=tmp_path / "config.json")
    return PluginContext(Config(), paths, EventBus())


def make_plugin(ctx, pid="hello", body="", manifest=None, cls="Hello"):
    """A minimal folder plugin. Importing it touches ``imported.txt``, so a
    test can tell whether any of its code ran."""
    folder = external.plugins_dir(ctx.paths) / pid
    folder.mkdir(parents=True, exist_ok=True)
    data = {"id": pid, "name": pid.title(), "version": "1.2.3", "author": "Ada",
            "api": API_VERSION, "entry": f"plugin:{cls}"}
    data.update(manifest or {})
    (folder / "plugin.json").write_text(json.dumps(data), encoding="utf-8")
    marker = (folder / "imported.txt").as_posix()
    (folder / "plugin.py").write_text(
        "from pathlib import Path\n"
        "from opendj.plugins.base import Plugin, PluginInfo, PluginStatus\n"
        f"Path({marker!r}).write_text('ran')\n"
        f"class {cls}(Plugin):\n"
        f"    info = PluginInfo(id={pid!r}, name={pid.title()!r}, summary='test', pc_only=True)\n"
        "    def status(self, ctx):\n"
        "        return PluginStatus(installed=ctx.is_recorded_installed(self.id))\n"
        "    def install(self, ctx, progress):\n"
        "        pass\n"
        "    def uninstall(self, ctx, progress, allow_unverified_firmware=False):\n"
        "        pass\n" + body, encoding="utf-8")
    return folder


def ran(folder) -> bool:
    return (folder / "imported.txt").exists()


def trust(ctx, pid, pinned=True):
    m = {m.id: m for m in external.discover(ctx.paths, entry_points=[])}[pid]
    external.TrustStore(ctx.paths).trust(m, pinned=pinned)


# --------------------------------------------------------------------------- #
# guard
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("cmd", [
    "getprop ro.product.device",
    "cat /proc/meminfo",
    "getevent -lq",
    "ls /data/local/tmp/opendj-plugins/hello",
    "echo hi > /data/local/tmp/opendj-plugins/hello/x.txt",
    "/data/local/tmp/opendj-plugins/hello/helper --once 2>&1",
    "mkdir -p /data/local/tmp/opendj-plugins/hello/cache",
    "ps -A | grep dji_glasses",
    "cat /proc/net/tcp >/dev/null",
])
def test_guard_lets_reads_and_the_scratch_folder_through(cmd):
    assert check_command(cmd, "hello") is None


@pytest.mark.parametrize("cmd", [
    "ls /system/lib",
    "cat /vendor/natartos/enabled/x.so",
    "cat /data/rotorlink/config/network.conf",
    "/vendor/rotorlink/current/bin/rld stop",
    "rld safe on",
    "cp a.so /vendor/lib64/",
    "dd if=/dev/zero of=/dev/block/mmcblk0",
    "cat /dev/mem",
    "setenforce 0",
    "echo 0 > /sys/fs/selinux/enforce",
    "mount -o rw,remount /",
    "reboot",
    "fastboot flash boot x.img",
    "insmod evil.ko",
    "pm uninstall com.dji.x",
    "svc usb setFunctions",
    "setprop persist.sys.x 1",
    "killall dji_glasses",
    "stop dji_vision",
    "rm -rf /data",
    "touch /sdcard/x",
    "echo x > /data/local/tmp/other",
    "echo x > /data/local/tmp/opendj-plugins/hello/../other/x",
    "rm /data/local/tmp/opendj-plugins/other/x",
])
def test_guard_refuses_the_rest(cmd):
    assert check_command(cmd, "hello")


def test_guard_push_only_into_the_scratch_folder():
    assert check_push("hello", "/data/local/tmp/opendj-plugins/hello/bin") is None
    assert check_push("hello", "/data/local/tmp/opendj-plugins/hello/../x")
    assert check_push("hello", "/vendor/natartos/mods/x.so")
    assert scratch_dir("hello") == "/data/local/tmp/opendj-plugins/hello"


class Recorder:
    def __init__(self):
        self.sent = []

    def shell(self, cmd, *a, **k):
        self.sent.append(cmd)
        return "ok"

    exec_out = shell

    def push(self, local, remote, *a, **k):
        self.sent.append(f"push {remote}")

    def forward(self, local, remote):
        self.sent.append(f"forward {local} {remote}")


def test_guarded_adb_refuses_before_sending():
    rec, logged = Recorder(), []
    adb = GuardedAdb(rec, "hello", logged.append)
    assert adb.shell("getprop ro.build.version.release") == "ok"
    with pytest.raises(PluginBlocked, match="may not touch"):
        adb.shell("setenforce 0")
    with pytest.raises(PluginBlocked):
        adb.exec_out("cat /dev/mem")
    with pytest.raises(PluginBlocked):
        adb.push("x", "/vendor/natartos/mods/x.so")
    adb.push("x", "/data/local/tmp/opendj-plugins/hello/x")
    adb.forward(5000, 6000)                         # no change on the goggles: delegated
    assert rec.sent == ["getprop ro.build.version.release", "push /data/local/tmp/opendj-plugins/hello/x",
                        "forward 5000 6000"]
    assert len(logged) == 3 and all(m.startswith("blocked:") for m in logged)
    for name in ("_adb_private", "kill_server", "start_server", "find_goggles", "adb"):
        with pytest.raises(AttributeError):
            getattr(adb, name)                      # only the harmless methods are offered


# --------------------------------------------------------------------------- #
# discovery and trust: nothing runs until trusted
# --------------------------------------------------------------------------- #
def test_an_untrusted_plugin_is_listed_but_none_of_it_runs(ctx):
    folder = make_plugin(ctx)
    reg = build_registry(ctx)
    assert [p.id for p in reg.all()] == BUILT_IN + ["hello"]
    st = reg.statuses()["hello"]
    assert (st["available"], st["origin"], st["maturity"]) == (False, "third-party", "untrusted")
    assert "opendj plugins trust hello" in st["detail"] and "Nothing in it has run" in st["detail"]
    with pytest.raises(OpendjError, match="cannot be installed"):
        reg.install("hello")
    assert not ran(folder)


def test_trusted_plugin_loads_and_pinned_trust_lapses_when_files_change(ctx):
    folder = make_plugin(ctx)
    trust(ctx, "hello")
    reg = build_registry(ctx)
    st = reg.statuses()["hello"]
    assert st["available"] and st["origin"] == "third-party"
    assert (st["version"], st["author"]) == ("1.2.3", "Ada")  # from plugin.json
    assert ran(folder)
    reg.install("hello")
    assert ctx.is_recorded_installed("hello")

    (folder / "imported.txt").unlink()
    (folder / "plugin.py").write_text((folder / "plugin.py").read_text() + "\n# changed\n")
    reg2 = build_registry(ctx)
    st = reg2.statuses()["hello"]
    assert st["maturity"] == "untrusted" and "files changed" in st["detail"]
    assert not ran(folder)


def test_development_trust_follows_the_folder_as_it_changes(ctx):
    folder = make_plugin(ctx)
    trust(ctx, "hello", pinned=False)
    (folder / "plugin.py").write_text((folder / "plugin.py").read_text() + "\n# edited\n")
    assert build_registry(ctx).statuses()["hello"]["available"]


def test_trust_is_tied_to_the_place_it_was_given(ctx, tmp_path):
    make_plugin(ctx)
    trust(ctx, "hello")
    data = json.loads((tmp_path / "trusted_plugins.json").read_text())
    data["hello"]["where"] = "/somewhere/else"
    (tmp_path / "trusted_plugins.json").write_text(json.dumps(data))
    assert "another place" in build_registry(ctx).statuses()["hello"]["detail"]


@pytest.mark.parametrize("manifest, problem", [
    ({"api": API_VERSION + 1}, "plugin API"),
    ({"entry": "not an entry"}, "'entry' must look like"),
    ({"id": "Bad Id"}, "'id' must be"),
    ({"id": "other_name"}, "folder must be named after the id"),
])
def test_bad_manifests_are_listed_as_broken_and_never_run(ctx, manifest, problem):
    folder = make_plugin(ctx, manifest=manifest)
    st = build_registry(ctx).statuses()
    (pid,) = [p for p in st if p not in BUILT_IN]
    assert st[pid]["maturity"] == "broken" and problem in st[pid]["detail"]
    assert not ran(folder)


def test_unreadable_manifest_is_broken(ctx):
    folder = external.plugins_dir(ctx.paths) / "junk"
    folder.mkdir(parents=True)
    (folder / "plugin.json").write_text("{not json")
    st = build_registry(ctx).statuses()["junk"]
    assert st["maturity"] == "broken" and "cannot be read" in st["detail"]


@pytest.mark.parametrize("body, cls, error", [
    ("raise RuntimeError('boom')\n", "Hello", "could not import it: RuntimeError: boom"),
    ("", "Missing", "has no class Missing"),
])
def test_a_plugin_that_fails_to_load_never_stops_opendj(ctx, body, cls, error):
    folder = make_plugin(ctx, body=body)
    if cls != "Hello":
        data = json.loads((folder / "plugin.json").read_text())
        data["entry"] = f"plugin:{cls}"
        (folder / "plugin.json").write_text(json.dumps(data))
    trust(ctx, "hello")
    reg = build_registry(ctx)
    st = reg.statuses()["hello"]
    assert st["maturity"] == "broken" and error in st["detail"]
    assert reg.statuses()["sim_display"]["available"]


def test_plugin_must_declare_its_own_id(ctx):
    folder = make_plugin(ctx)
    src = (folder / "plugin.py").read_text().replace("PluginInfo(id='hello'", "PluginInfo(id='sim_display'")
    (folder / "plugin.py").write_text(src)
    trust(ctx, "hello")
    assert "info.id must be 'hello'" in build_registry(ctx).statuses()["hello"]["detail"]


def test_a_third_party_plugin_cannot_take_a_built_in_id(ctx):
    folder = make_plugin(ctx, pid="sim_display")
    trust(ctx, "sim_display")
    reg = build_registry(ctx)
    assert reg.get("sim_display").origin == "built-in"
    assert not ran(folder)


class FakeDist:
    name, version = "opendj-hello", "2.0.0"
    metadata = {"Summary": "From a package", "Author": "Grace"}


class FakeEntryPoint:
    def __init__(self, name, value, obj):
        self.name, self.value, self.dist, self._obj = name, value, FakeDist(), obj
        self.loaded = False

    def load(self):
        self.loaded = True
        return self._obj


def test_package_plugins_come_from_entry_points_and_trust_pins_the_version(ctx):
    class Pkg(Plugin):
        from opendj.plugins.base import PluginInfo
        info = PluginInfo(id="pkg_hello", name="Pkg", summary="", pc_only=True)

        def status(self, ctx):
            from opendj.plugins.base import PluginStatus
            return PluginStatus()

        def install(self, ctx, progress):
            pass

        def uninstall(self, ctx, progress, allow_unverified_firmware=False):
            pass

    ep = FakeEntryPoint("pkg_hello", "opendj_hello:Pkg", Pkg)
    (m,) = external.discover(ctx.paths, entry_points=[ep])
    assert (m.source, m.package, m.author, m.summary) == ("package", "opendj-hello==2.0.0", "Grace",
                                                          "From a package")
    (p,) = external.load_all(ctx.paths, reserved_ids=set(BUILT_IN), entry_points=[ep])
    assert not p.available()[0] and not ep.loaded              # untrusted: not even imported
    external.TrustStore(ctx.paths).trust(m)
    (p,) = external.load_all(ctx.paths, reserved_ids=set(BUILT_IN), entry_points=[ep])
    assert isinstance(p, Pkg) and p.origin == "third-party"
    FakeDist.version = "2.0.1"
    try:
        (p,) = external.load_all(ctx.paths, reserved_ids=set(BUILT_IN), entry_points=[ep])
        assert "changed version" in p.available()[1]
    finally:
        FakeDist.version = "2.0.0"


# --------------------------------------------------------------------------- #
# what a third-party plugin is handed
# --------------------------------------------------------------------------- #
def test_scope_gives_own_folders_guarded_goggles_and_a_read_only_context(ctx, monkeypatch):
    scope = external.PluginScope(ctx, "hello")
    assert scope.data_dir == Path(ctx.paths.data) / "plugin-data" / "hello" and scope.data_dir.is_dir()
    assert scope.goggles_dir == "/data/local/tmp/opendj-plugins/hello"
    assert scope.config is ctx.config and scope.is_recorded_installed("x") is False
    with pytest.raises(AttributeError):
        scope.config = None
    monkeypatch.setattr(PluginContext, "open_goggles", lambda self, log=None, state=None: Recorder())
    adb = scope.open_goggles()
    assert isinstance(adb, GuardedAdb)
    with pytest.raises(PluginBlocked):
        adb.shell("reboot")


def test_a_plugin_draws_only_its_own_overlay_layers(ctx):
    from opendj.osd.canvas import Canvas
    from opendj.osd.surface import Layer

    ctx.overlay.show(Layer("menu", Canvas(4, 4), 0, 0))
    scope = external.PluginScope(ctx, "hello")
    scope.overlay.show(Layer("menu", Canvas(2, 2), 10, 10))       # cannot replace the real menu
    assert sorted(layer.id for layer in ctx.overlay.layers()) == ["menu", "plugin:hello:menu"]
    assert [layer.id for layer in scope.overlay.layers()] == ["plugin:hello:menu"]
    scope.overlay.hide("menu")                                     # hides its own, not the real one
    (menu,) = ctx.overlay.layers()
    assert (menu.id, menu.canvas.width) == ("menu", 4)


def test_stopping_a_third_party_plugin_clears_its_layers(ctx):
    from opendj.osd.canvas import Canvas
    from opendj.osd.surface import Layer

    make_plugin(ctx)
    trust(ctx, "hello")
    reg = build_registry(ctx)
    reg.context_for(reg.get("hello")).overlay.show(Layer("badge", Canvas(2, 2), 0, 0))
    ctx.overlay.show(Layer("menu", Canvas(2, 2), 0, 0))
    reg.stop("hello")
    assert [layer.id for layer in ctx.overlay.layers()] == ["menu"]


def test_registry_hands_scopes_to_third_party_plugins_only(ctx):
    make_plugin(ctx)
    trust(ctx, "hello")
    reg = build_registry(ctx)
    assert reg.context_for(reg.get("sim_display")) is ctx
    scope = reg.context_for(reg.get("hello"))
    assert isinstance(scope, external.PluginScope) and reg.context_for(reg.get("hello")) is scope


def test_menu_page_credits_third_party_plugins(ctx):
    from opendj.plugins.osd_menu.tree import plugin_page

    make_plugin(ctx)
    trust(ctx, "hello")
    reg = build_registry(ctx)
    by = [i for i in plugin_page(ctx, reg.get("hello")).items if i.label == "By"]
    assert len(by) == 1 and by[0].value == "Ada"
    assert not [i for i in plugin_page(ctx, reg.get("pip")).items if i.label == "By"]


class Noisy(Plugin):
    from opendj.plugins.base import PluginInfo
    info = PluginInfo(id="noisy", name="Noisy", summary="", pc_only=True)
    origin = "third-party"

    def status(self, ctx):
        from opendj.plugins.base import PluginStatus
        return PluginStatus()

    def install(self, ctx, progress):
        pass

    def uninstall(self, ctx, progress, allow_unverified_firmware=False):
        pass

    def telemetry(self, ctx):
        return {"fps": 0, "x": 1}

    def osd_lines(self, ctx):
        return ["a" * 50, "b", "c"]


class Crashy(Noisy):
    from opendj.plugins.base import PluginInfo
    info = PluginInfo(id="crashy", name="Crashy", summary="", pc_only=True)

    def telemetry(self, ctx):
        raise RuntimeError

    def osd_lines(self, ctx):
        raise RuntimeError

    def menu_items(self, ctx):
        raise RuntimeError


def test_third_party_telemetry_is_namespaced_and_osd_lines_are_capped(ctx):
    reg = build_registry(ctx, external=False)
    reg.register(Noisy())
    reg.register(Crashy())
    tel = reg.telemetry()
    assert tel["noisy.fps"] == 0 and tel["noisy.x"] == 1 and "fps" not in tel
    assert reg.osd_lines() == ["a" * 24, "b"]
    assert reg.menu_items("crashy") == []


# --------------------------------------------------------------------------- #
# the scaffold
# --------------------------------------------------------------------------- #
def test_scaffold_rejects_bad_ids_and_non_empty_folders(tmp_path):
    for bad in ("X", "1abc", "has-dash", "a"):
        with pytest.raises(ValueError):
            scaffold.render(bad)
    (tmp_path / "f").mkdir()
    (tmp_path / "f" / "x").write_text("keep me")
    with pytest.raises(FileExistsError):
        scaffold.write(tmp_path / "f", "flight_timer")
    assert scaffold.class_name("flight_timer") == "FlightTimerPlugin"


def test_the_scaffolded_plugin_works_end_to_end(ctx):
    scaffold.write(external.plugins_dir(ctx.paths) / "lap_timer", "lap_timer", "Lap timer", 'Ada "L"')
    m = external.read_manifest(external.plugins_dir(ctx.paths) / "lap_timer")
    assert m.problems == [] and m.author == "Ada L" and m.name == "Lap timer"
    external.TrustStore(ctx.paths).trust(m, pinned=False)
    reg = build_registry(ctx)
    p = reg.get("lap_timer")
    assert p.origin == "third-party" and p.available()[0]
    reg.install("lap_timer")
    assert reg.status("lap_timer").installed

    toggle, elapsed, lap = reg.menu_items("lap_timer")
    assert lap.run() == "Start the timer first"
    assert toggle.set(True) == "✓ timer running" and p.is_running()
    assert lap.run().startswith("✓ lap 1:")
    assert elapsed.value().count(":") == 1
    assert reg.osd_lines()[-1].startswith("T 00:0")
    tel = reg.telemetry()
    assert tel["lap_timer.laps"] == 1 and "lap_timer.seconds" in tel and "laps" not in tel
    toggle.set(False)
    saved = json.loads((Path(ctx.paths.data) / "plugin-data" / "lap_timer" / "last_flight.json").read_text())
    assert saved["laps"] and not p.is_running() and reg.osd_lines() == []
    reg.uninstall("lap_timer")
    assert not ctx.is_recorded_installed("lap_timer")


def test_docs_example_is_the_scaffold_output():
    """docs/examples/plugin-flight-timer is what `rotorlink plugins new flight_timer` writes."""
    folder = REPO / "docs" / "examples" / "plugin-flight-timer"
    expected = scaffold.render("flight_timer", "Flight timer", "ROTORLINK")
    assert sorted(p.name for p in folder.iterdir()) == sorted(expected)
    for name, text in expected.items():
        assert (folder / name).read_text(encoding="utf-8") == text, name


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_cli_new_trust_untrust(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    assert main(["plugins", "new", "flight_timer", "--author", "Ada"]) == 0
    out = capsys.readouterr().out
    assert "Trusted for development" in out and "rotorlink install flight_timer" in out
    assert main(["plugins", "new", "flight_timer"]) == 1              # the id is taken now
    assert "already exists" in capsys.readouterr().out
    assert main(["plugins", "new", "Bad-Id"]) == 1
    assert main(["plugins"]) == 0
    assert "third-party, by Ada, v0.1.0" in capsys.readouterr().out
    assert main(["plugins", "trust", "flight_timer"]) == 0
    assert "pinned to its current files" in capsys.readouterr().out
    assert main(["plugins", "trust", "sim_display"]) == 1
    assert "Built-in plugins need no trust" in capsys.readouterr().out
    assert main(["plugins", "untrust", "flight_timer"]) == 0
    assert "will not run" in capsys.readouterr().out
    assert main(["plugins", "untrust", "flight_timer"]) == 0
    assert "was not trusted" in capsys.readouterr().out
    assert main(["plugins", "folder"]) == 0
    assert capsys.readouterr().out.strip().endswith("plugins")


def test_dashboard_shows_a_running_plugins_own_live_numbers(ctx):
    from opendj.dashboard.server import Dashboard
    from opendj.plugins.base import PluginInfo, PluginStatus

    class Live(Noisy):
        info = PluginInfo(id="live", name="Live", summary="", pc_only=True)

        def status(self, ctx):
            return PluginStatus(running=True)

        def telemetry(self, ctx):
            return {"fps": 59.9412, "skip": object(), "note": "t" * 99, "laps": 3}

    reg = build_registry(ctx, external=False)
    reg.register(Live())
    st = Dashboard(reg, ctx, ctx.bus).plugin_statuses()
    assert st["live"]["live"] == {"fps": 59.94, "note": "t" * 40, "laps": 3}
    assert "live" not in st["pip"]                                 # not running: no numbers
