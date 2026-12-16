"""Device registry: model lookups and the conservative USB classifier."""
from opendj.device import profiles


def test_code_of_resolves_and_rejects_ambiguous():
    assert profiles.code_of("e3t_zv902") == "zv902"
    assert profiles.code_of("E3T ZV900") == "zv900"
    assert profiles.code_of("zv902 zv900") is None          # two models named -> refuse
    assert profiles.code_of("") is None
    assert profiles.code_of(None) is None


def test_service_mode_gate_is_goggles3_only():
    assert profiles.lookup("e3t_zv902").service_mode_allowed is True
    assert profiles.lookup("e3t_zv900").service_mode_allowed is False
    assert profiles.lookup("e3t_zv901").service_mode_allowed is False
    assert profiles.lookup("unknowndev").code == ""         # refused profile
    assert profiles.lookup("unknowndev").service_mode_allowed is False


def test_goggles3_product_constant():
    assert profiles.GOGGLES3_PRODUCT == "e3t_zv902"
    assert profiles.lookup(profiles.GOGGLES3_PRODUCT).path == "receiver"


def test_classify_usb_cases():
    assert profiles.classify_usb("Goggles3-ABC", {}) == ("zv902", "zv902")
    assert profiles.classify_usb("Integra-ABC", {0: "rndis"}) == ("zv901", "not_zv902")
    assert profiles.classify_usb(None, {0: "rndis"}) == (None, "not_zv902")   # bridge layout
    assert profiles.classify_usb(None, {2: "storage"}) == (None, "not_zv902")
    assert profiles.classify_usb(None, {}) == (None, "unknown")              # may only ask identity


def test_dispatch_paths():
    assert profiles.dispatch("zv902") == "receiver"
    assert profiles.dispatch("unknown") == "receiver"       # ask identity, then gate
    assert profiles.dispatch("not_zv902") == "refused"


def test_model_names_table():
    names = profiles.model_names()
    assert names["zv902"] == "DJI Goggles 3"
    assert set(names) == {"zv902", "zv901", "zv900", "zv300"}
