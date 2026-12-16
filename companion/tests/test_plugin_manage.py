"""Adding a shared plugin from the window: stage, review, add, trust, remove, reload."""
import dataclasses
import json
import zipfile

import pytest

from opendj.core.config import AppPaths, Config
from opendj.core.errors import OpendjError
from opendj.core.events import EventBus
from opendj.plugins import build_registry, external, manage
from opendj.plugins.base import API_VERSION
from opendj.plugins.context import PluginContext
from opendj.plugins.registry import builtin_plugins

BUILT_IN = {p.id for p in builtin_plugins()}


@pytest.fixture
def ctx(tmp_path):
    data = tmp_path / "home"
    paths = dataclasses.replace(AppPaths.resolve(), data=data, logs=data / "logs",
                                config_file=data / "config.json")
    return PluginContext(Config(), paths, EventBus())


def write_plugin(folder, pid="lap_timer", version="1.0.0", summary="test"):
    """A plugin folder somewhere outside OPENDJ (as someone would share it).
    Importing it touches ``imported.txt`` next to the copy that runs."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plugin.json").write_text(json.dumps({
        "id": pid, "name": pid.replace("_", " ").title(), "version": version, "author": "Ada",
        "summary": summary, "api": API_VERSION, "entry": "plugin:Thing", "pc_only": True}),
        encoding="utf-8")
    (folder / "plugin.py").write_text(
        "from pathlib import Path\n"
        "from opendj.plugins.base import Plugin, PluginInfo, PluginStatus\n"
        "Path(__file__).with_name('imported.txt').write_text('ran')\n"
        "class Thing(Plugin):\n"
        f"    info = PluginInfo(id={pid!r}, name='Thing', summary={summary!r}, pc_only=True)\n"
        "    def status(self, ctx):\n"
        "        return PluginStatus(installed=ctx.is_recorded_installed(self.id))\n"
        "    def install(self, ctx, progress):\n"
        "        pass\n"
        "    def uninstall(self, ctx, progress, allow_unverified_firmware=False):\n"
        "        pass\n", encoding="utf-8")
    (folder / "__pycache__").mkdir(exist_ok=True)
    (folder / "__pycache__" / "plugin.cpython-312.pyc").write_bytes(b"cache")
    return folder


def zip_folder(folder, archive, prefix=""):
    with zipfile.ZipFile(archive, "w") as zf:
        for p in sorted(folder.rglob("*")):
            if p.is_file():
                zf.write(p, prefix + p.relative_to(folder).as_posix())
    return archive


def ran(ctx, pid="lap_timer") -> bool:
    return (external.plugins_dir(ctx.paths) / pid / "imported.txt").exists()


def test_add_a_shared_folder_then_it_loads_without_a_restart(ctx, tmp_path):
    src = write_plugin(tmp_path / "shared" / "some-download")
    reg = build_registry(ctx)
    staged = manage.stage(ctx.paths, src, BUILT_IN)
    m = staged.manifest
    assert (m.id, m.version, m.author, m.problems) == ("lap_timer", "1.0.0", "Ada", [])
    assert staged.folder.name == "lap_timer"                  # named after the id, not the download
    assert staged.files == ["plugin.json", "plugin.py"]       # caches are left out
    assert staged.total_bytes > 0 and staged.replaces is None
    assert not (staged.folder / "imported.txt").exists()      # reviewing runs nothing

    manage.add(ctx.paths, staged)
    assert staged._tmp is None                                # the temporary copy is gone
    assert external.TrustStore(ctx.paths).state(external.read_manifest(
        external.plugins_dir(ctx.paths) / "lap_timer")) == (True, "")
    assert not ran(ctx)

    plugin = reg.reload_third_party("lap_timer")
    assert plugin.origin == "third-party" and plugin.available()[0] and ran(ctx)
    assert reg.statuses()["lap_timer"]["version"] == "1.0.0"
    reg.install("lap_timer")
    assert reg.status("lap_timer").installed


def test_a_zip_with_its_files_in_one_folder(ctx, tmp_path):
    src = write_plugin(tmp_path / "src")
    archive = zip_folder(src, tmp_path / "Lap Timer v1.zip", prefix="lap-timer-main/")
    staged = manage.stage(ctx.paths, archive, BUILT_IN)
    assert staged.manifest.id == "lap_timer" and staged.problems == []
    assert staged.files == ["plugin.json", "plugin.py"]
    staged.discard()
    staged.discard()                                          # twice is fine


def test_a_zip_with_its_files_at_the_top(ctx, tmp_path):
    archive = zip_folder(write_plugin(tmp_path / "src"), tmp_path / "plugin.zip")
    staged = manage.stage(ctx.paths, archive, BUILT_IN)
    assert staged.manifest.id == "lap_timer" and staged.problems == []
    manage.add(ctx.paths, staged)
    assert (external.plugins_dir(ctx.paths) / "lap_timer" / "plugin.py").is_file()


@pytest.mark.parametrize("name", ["../evil.py", "/etc/evil.py", "C:/evil.py", "a/../../evil.py"])
def test_an_unsafe_zip_is_refused_and_nothing_is_written(ctx, tmp_path, name):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("plugin.json", "{}")
        zf.writestr(name, "x = 1")
    with pytest.raises(OpendjError, match="unsafe"):
        manage.stage(ctx.paths, archive, BUILT_IN)
    assert not (tmp_path / "evil.py").exists()
    assert not external.plugins_dir(ctx.paths).exists()


def test_a_zip_holding_a_link_is_refused(ctx, tmp_path):
    archive = tmp_path / "link.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("plugin.json", "{}")
        info = zipfile.ZipInfo("plugin.py")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(OpendjError, match="link"):
        manage.stage(ctx.paths, archive, BUILT_IN)


def test_a_zip_bomb_is_stopped_by_what_it_really_unpacks(ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(manage, "MAX_UNPACKED_BYTES", 1000)
    archive = tmp_path / "big.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("plugin.json", "{}")
        zf.writestr("blob.bin", b"\0" * 5000)
    with pytest.raises(OpendjError, match="more than"):
        manage.stage(ctx.paths, archive, BUILT_IN)


@pytest.mark.parametrize("make, match", [
    (lambda d: d.mkdir(), "no plugin"),
    (lambda d: (write_plugin(d / "a", "aa"), write_plugin(d / "b", "bb")), "more than one plugin"),
])
def test_a_folder_without_exactly_one_plugin_is_refused(ctx, tmp_path, make, match):
    make(tmp_path / "pick")
    with pytest.raises(OpendjError, match=match):
        manage.stage(ctx.paths, tmp_path / "pick", BUILT_IN)


def test_neither_a_folder_nor_a_zip(ctx, tmp_path):
    (tmp_path / "notes.txt").write_text("hello")
    with pytest.raises(OpendjError, match="not a plugin folder or a .zip"):
        manage.stage(ctx.paths, tmp_path / "notes.txt", BUILT_IN)


def test_a_built_in_id_cannot_be_added(ctx, tmp_path):
    staged = manage.stage(ctx.paths, write_plugin(tmp_path / "x", pid="sim_display"), BUILT_IN)
    assert "built into ROTORLINK" in staged.problems[0]
    with pytest.raises(OpendjError, match="cannot be added"):
        manage.add(ctx.paths, staged)
    staged.discard()


def test_a_bad_manifest_is_staged_with_its_problems(ctx, tmp_path):
    src = write_plugin(tmp_path / "Weird Name!", pid="Bad-Id")
    staged = manage.stage(ctx.paths, src, BUILT_IN)
    assert staged.folder.name == "weird_name" and any("'id'" in p for p in staged.problems)
    staged.discard()


def test_a_new_version_replaces_the_old_one_only_when_asked(ctx, tmp_path):
    manage.add(ctx.paths, manage.stage(ctx.paths, write_plugin(tmp_path / "v1"), BUILT_IN))
    reg = build_registry(ctx)
    assert reg.statuses()["lap_timer"]["version"] == "1.0.0"

    staged = manage.stage(ctx.paths, write_plugin(tmp_path / "v2", version="2.0.0",
                                                  summary="new"), BUILT_IN)
    assert staged.replaces is not None and staged.replaces.version == "1.0.0"
    with pytest.raises(OpendjError, match="already added"):
        manage.add(ctx.paths, staged)
    manage.add(ctx.paths, staged, replace=True)
    reg.reload_third_party("lap_timer")
    st = reg.statuses()["lap_timer"]
    assert (st["version"], st["summary"], st["available"]) == ("2.0.0", "new", True)


def test_review_and_trust_a_plugin_already_in_the_folder(ctx, tmp_path):
    write_plugin(external.plugins_dir(ctx.paths) / "lap_timer")
    reg = build_registry(ctx)
    assert reg.statuses()["lap_timer"]["maturity"] == "untrusted" and not ran(ctx)
    seen = manage.inspect(ctx.paths, "lap_timer")
    assert seen.files == ["plugin.json", "plugin.py"] and seen.folder.name == "lap_timer"
    manage.trust(ctx.paths, "lap_timer")
    assert reg.reload_third_party("lap_timer").available()[0] and ran(ctx)

    external.TrustStore(ctx.paths).untrust("lap_timer")
    assert reg.reload_third_party("lap_timer").info.maturity == "untrusted"
    with pytest.raises(OpendjError, match="No third-party plugin"):
        manage.inspect(ctx.paths, "nothing_here")


def test_remove_waits_for_uninstall_then_forgets_the_plugin(ctx, tmp_path):
    manage.add(ctx.paths, manage.stage(ctx.paths, write_plugin(tmp_path / "src"), BUILT_IN))
    reg = build_registry(ctx)
    reg.install("lap_timer")
    with pytest.raises(OpendjError, match="Uninstall"):
        manage.remove(ctx.paths, "lap_timer", installed=reg.status("lap_timer").installed)
    reg.uninstall("lap_timer")
    manage.remove(ctx.paths, "lap_timer", installed=reg.status("lap_timer").installed)
    assert not (external.plugins_dir(ctx.paths) / "lap_timer").exists()
    assert reg.reload_third_party("lap_timer") is None
    assert "lap_timer" not in reg.statuses()
    assert "lap_timer" not in json.loads((ctx.paths.data / "trusted_plugins.json").read_text())


def test_remove_refuses_what_is_not_a_plugin_folder(ctx):
    with pytest.raises(OpendjError, match="not a plugin folder"):
        manage.remove(ctx.paths, "lap_timer", installed=False)
    with pytest.raises(OpendjError, match="not a plugin id"):
        manage.remove(ctx.paths, "../logs", installed=False)


def test_reload_refuses_built_ins_and_running_plugins(ctx, tmp_path):
    reg = build_registry(ctx)
    with pytest.raises(OpendjError, match="built into"):
        reg.reload_third_party("sim_display")
    manage.add(ctx.paths, manage.stage(ctx.paths, write_plugin(tmp_path / "src"), BUILT_IN))
    plugin = reg.reload_third_party("lap_timer")
    plugin.is_running = lambda: True
    with pytest.raises(OpendjError, match="Stop"):
        reg.reload_third_party("lap_timer")
