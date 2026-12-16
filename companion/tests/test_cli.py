"""CLI edges: typed errors instead of tracebacks, validated stream options."""
import io
import sys

import pytest

from opendj.__main__ import _fail, _force_utf8_output, build_parser, main
from opendj.core.errors import OpendjError


def test_status_of_unknown_plugin_is_a_clean_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OPENDJ_HOME", str(tmp_path))
    assert main(["status", "does_not_exist"]) == 1
    assert "Unknown plugin" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["stream", "--fps", "0"], ["fly", "--mbit", "-5"],
                                  ["stream", "--fps", "abc"]])
def test_stream_options_must_be_positive_numbers(argv):
    with pytest.raises(SystemExit) as ei:
        build_parser().parse_args(argv)
    assert ei.value.code == 2


def test_valid_stream_options_parse():
    a = build_parser().parse_args(["stream", "--fps", "90", "--mbit", "35.5"])
    assert (a.fps, a.mbit) == (90, 35.5)


def test_cli_output_survives_a_legacy_codepage(monkeypatch):
    """Regression (Windows CI): `opendj check` with no goggles printed a hint
    containing U+2192 ('->'), which crashed the packaged app on a cp1252 console
    and left a traceback. The CLI must force UTF-8 output so a non-ASCII hint
    never raises UnicodeEncodeError."""
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="cp1252"))
    _force_utf8_output()
    assert sys.stdout.encoding == "utf-8"
    # Would raise UnicodeEncodeError on the original cp1252 stream without the fix.
    assert _fail(OpendjError("No DJI device on USB.", hint="reconnect → retry")) == 1


def test_uninstall_takes_the_unverified_firmware_consent_only_when_asked():
    assert build_parser().parse_args(["uninstall", "sim_display"]).unverified_firmware is False
    a = build_parser().parse_args(["uninstall", "sim_display", "--unverified-firmware"])
    assert a.unverified_firmware is True


def test_rotorlink_package_and_env_alias(tmp_path, monkeypatch, capsys):
    import rotorlink
    from rotorlink.__main__ import main as rl_main

    monkeypatch.delenv("OPENDJ_HOME", raising=False)
    monkeypatch.setenv("ROTORLINK_HOME", str(tmp_path / "rl_home"))
    assert rotorlink.__version__
    assert rl_main(["version"]) == 0
    assert "ROTORLINK" in capsys.readouterr().out
    assert build_parser().prog == "rotorlink"
