"""Firmware classification and the confidence/address provenance rule."""
from opendj.device import firmware as fw


def test_verified_build_has_table_address():
    info = fw.classify("01.00.1400")
    assert info.confidence == "verified"
    assert info.in_table is True
    assert info.known_address == 0x017B6648
    assert "verified address" in info.summary


def test_target_build_1600_is_scanner_not_verified():
    # The user's stated target firmware has NO published verified address.
    info = fw.classify("01.00.1600")
    assert info.confidence == "scanner"
    assert info.in_table is False
    assert info.known_address is None
    assert "scan" in info.summary.lower()


def test_unreadable_firmware_is_unknown():
    info = fw.classify(None)
    assert info.confidence == "unknown"
    assert info.version is None


def test_firmware_of_reads_version_property():
    class _Adb:
        def shell(self, cmd, timeout=20):
            return "[ro.build.type]: [user]\n[ro.fw.version]: [01.00.1400]\n"
    assert fw.firmware_of(_Adb()) == "01.00.1400"


def test_firmware_of_ignores_non_version_values():
    class _Adb:
        def shell(self, cmd, timeout=20):
            return "[ro.product.device]: [e3t_zv902]\n[dalvik.vm.heapsize]: [512m]\n"
    assert fw.firmware_of(_Adb()) is None


def test_firmware_of_reads_dji_build_version_on_goggles3():
    class _Adb:
        def shell(self, cmd, timeout=20):
            return (
                "[ro.boot.hw_version]: [04.04.01.00]\n"
                "[ro.dji.build.version]: [10.00.67.17]\n"
                "[sys.cpld.fw.ver]: [22.11.11.52]\n"
            )
    assert fw.firmware_of(_Adb()) == "10.00.67.17"
    info = fw.classify("10.00.67.17", product="e3t_zv902")
    assert info.in_table is True and info.known_address == 0x017B6648
    assert fw.is_supported(info, product="e3t_zv902") is True
