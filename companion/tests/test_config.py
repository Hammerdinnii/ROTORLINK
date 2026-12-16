"""User config: a damaged or hand-edited config.json must never stop the app."""
import dataclasses
import json

import pytest

from opendj.core.config import AppPaths, Config


@pytest.fixture
def paths(tmp_path):
    return dataclasses.replace(AppPaths.resolve(), data=tmp_path, logs=tmp_path / "logs",
                               config_file=tmp_path / "config.json")


def _write(paths, obj):
    paths.config_file.write_text(json.dumps(obj) if not isinstance(obj, str) else obj, encoding="utf-8")


@pytest.mark.parametrize("raw", ["[1, 2, 3]", '"text"', "null", "{not json", ""])
def test_unusable_file_gives_defaults(paths, raw):
    _write(paths, raw)
    assert Config.load(paths) == Config()


def test_bad_values_fall_back_one_by_one(paths):
    _write(paths, {
        "dashboard_port": 9000,                 # good: kept
        "ep_port": "42420",                     # wrong type
        "accepted_risk": "yes",                 # wrong type
        "unknown_key": 1,                       # ignored
        "stream": {"fps": 0, "mbit": 25, "display": -1, "encoder": "h264_nvenc", "keyframe_s": True},
    })
    cfg = Config.load(paths)
    d = Config()
    assert cfg.dashboard_port == 9000
    assert cfg.ep_port == d.ep_port and cfg.accepted_risk is False
    assert cfg.stream.fps == d.stream.fps                     # 0 would divide by zero in the encoder
    assert cfg.stream.mbit == 25.0 and isinstance(cfg.stream.mbit, float)
    assert cfg.stream.display == d.stream.display
    assert cfg.stream.keyframe_s == d.stream.keyframe_s       # a bool is not an int here
    assert cfg.stream.encoder == "h264_nvenc"


def test_stream_section_of_the_wrong_shape_is_ignored(paths):
    _write(paths, {"stream": [60]})
    assert Config.load(paths).stream == Config().stream


def test_save_load_roundtrip_is_atomic(paths):
    cfg = Config()
    cfg.stream.fps = 60
    cfg.dashboard_port = 9001
    cfg.save(paths)
    assert Config.load(paths) == cfg
    assert not list(paths.data.glob("*.tmp"))
