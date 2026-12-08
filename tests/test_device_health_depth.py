"""Health must return sensor readings, not pointers to them.

Probing 720xp-48 showed Sysdb/environment/* stops on Path pointers.
The readings sit deeper, and because keyed results preserve identity a
trailing wildcard at the right depth collects them all in one query:
  power/status/powerSupply/*        -> PowerSupply1, PowerSupply2
  temperature/status/system/*       -> TempSensor12..43, DomTemperatureSensor*
  cooling/status/*                  -> Fan1/1, Fan2/1, Fan3/1, FanP1/1, FanP2/1
"""

from cvp_mcp.grpc import overlay


def _rendered(device_id="SN1"):
    return {
        label: "/".join("*" if not isinstance(p, str) else p for p in path)
        for label, path in overlay.health_paths(device_id)
    }


def test_health_targets_power_supplies_at_reading_depth():
    r = _rendered()
    assert r["power_supplies"].endswith("environment/archer/power/status/powerSupply/*")


def test_health_targets_temperature_sensors_at_reading_depth():
    r = _rendered()
    assert r["temperature"].endswith("environment/archer/temperature/status/system/*")


def test_health_targets_fans_at_reading_depth():
    r = _rendered()
    assert r["fans"].endswith("environment/archer/cooling/status/*")


def test_health_no_longer_stops_at_the_pointer_level():
    r = _rendered()
    # Sysdb/environment/* returned only Path pointers, never readings.
    assert not any(v.endswith("Sysdb/environment/*") for v in r.values())


from unittest.mock import MagicMock, patch  # noqa: E402

import grpc  # noqa: E402
import pytest  # noqa: E402
from cloudvision.Connector.codec import Wildcard  # noqa: E402


def test_wildcard_paths_use_keyed_fetch_so_sensors_stay_distinct():
    """Two PSUs must not collapse onto one another."""
    keyed = {
        "PowerSupply1": {"name": "PowerSupply1", "outputPower": 40.0},
        "PowerSupply2": {"name": "PowerSupply2", "outputPower": 38.5},
    }
    with patch.object(overlay, "GRPCClient", MagicMock()):
        with patch.object(overlay, "get_device_path_keyed", return_value=keyed):
            label, data = overlay._fetch(
                {"cvp": "cv:443"},
                "SN1",
                ["SN1", "Sysdb", "environment", "archer", "cooling", Wildcard()],
                "fans",
            )
    assert label == "fans"
    assert set(data) == {"PowerSupply1", "PowerSupply2"}
    assert data["PowerSupply2"]["outputPower"] == 38.5


# --- Failed subtrees must not be served as sensor readings -------------------
# _fetch signals failure as a lone {"_error": str(e)}. Serving that stub as a
# sensor reading told a caller a subtree had no data when the query failed, and
# the stub text carried the serial, the internal dataset path, and the raw gRPC
# status into the client-visible envelope.

_LEAKY = (
    "7 UNAVAILABLE: Get of SN-SERIAL-1234/Sysdb/environment/archer/cooling/status/* "
    "is not allowed"
)


class _Unavailable(grpc.RpcError):
    def code(self):
        return grpc.StatusCode.UNAVAILABLE


def _health(datadict=None, device_id="SN1"):
    return overlay.grpc_get_system_health(
        datadict if datadict is not None else {"cvp": "cv:443"}, device_id
    )


def _fail_subtree(label, exc=None):
    """Build a ``_fetch`` stub that fails for one label and reads OK otherwise."""
    good = {
        "system": {"status": "Ok"},
        "version": {"version": "4.34.0F"},
        "power_supplies": {"PowerSupply1": {"outputPower": 40.0}},
        "temperature": {"TempSensor12": {"temp": 41.0}},
        "fans": {"Fan1/1": {"speed": 60}},
    }
    bad = {"_error": str(exc if exc is not None else _Unavailable(_LEAKY))}

    def fake(datadict, device_id, path, fetch_label):
        return fetch_label, (bad if fetch_label == label else good[fetch_label])

    return fake


def test_partial_failure_keeps_readings_and_names_the_failed_subtree():
    with patch.object(overlay, "_fetch", _fail_subtree("fans")):
        out = _health()
    assert "fans" not in out["object"]["system"]
    assert out["object"]["system"]["system"] == {"status": "Ok"}
    assert "system_health_subtrees_failed:fans" in out["warnings"]
    assert "no_system_health_data" not in out["warnings"]


def test_every_subtree_failing_reports_no_system_health_data():
    with patch.object(
        overlay, "_fetch", lambda dd, dev, path, label: (label, {"_error": _LEAKY})
    ):
        out = _health()
    assert out["object"]["system"] == {}
    assert "no_system_health_data" in out["warnings"]


def test_failed_subtree_text_never_reaches_the_response():
    with patch.object(overlay, "_fetch", _fail_subtree("temperature")):
        out = _health()
    text = repr(out)
    for leak in ("UNAVAILABLE", "SN-SERIAL-1234", "is not allowed", "RpcError"):
        assert leak not in text


def test_healthy_response_has_no_subtree_warning():
    good = {
        "system": {"status": "Ok"},
        "version": {"version": "4.34.0F"},
        "power_supplies": {"PowerSupply1": {}},
        "temperature": {"TempSensor12": {}},
        "fans": {"Fan1/1": {}},
    }
    with patch.object(
        overlay, "_fetch", lambda dd, dev, path, label: (label, good[label])
    ):
        out = _health()
    assert out["warnings"] == []
    assert set(out["object"]["system"]) == set(good)


@pytest.mark.parametrize(
    ("builder", "key"),
    [
        (lambda: overlay.grpc_get_features({"cvp": "cv:443"}, "SN1"), "snapshots"),
        (lambda: overlay.grpc_get_vxlan({"cvp": "cv:443"}, "SN1"), "vxlan"),
    ],
)
def test_sibling_overlays_still_drop_stub_results(builder, key):
    """The refactor onto ``_is_error_stub`` must not change overlay behaviour."""
    with patch.object(
        overlay, "_fetch", lambda dd, dev, path, label: (label, {"_error": _LEAKY})
    ):
        obj = builder()["object"]
    assert obj[key] == {}


def test_evpn_fetch_failure_does_not_serve_error_stub():
    """EVPN used to put the ``_error`` stub in ``object.evpn`` and only warn
    ``no_evpn_data``, conflating a quiet fabric with a failed query and leaking
    serial/path/status text into the envelope."""
    with patch.object(
        overlay, "_fetch", lambda dd, dev, path, label: (label, {"_error": _LEAKY})
    ):
        out = overlay.grpc_get_evpn({"cvp": "cv:443"}, "SN1")
    assert out["object"]["evpn"] == {}
    assert "evpn_fetch_failed" in out["warnings"]
    assert "no_evpn_data" not in out["warnings"]
    text = repr(out)
    for leak in ("UNAVAILABLE", "SN-SERIAL-1234", "is not allowed", "_error"):
        assert leak not in text


def test_feature_partial_failure_names_the_failed_subtree():
    good = {"features_guess": {"enabled": True}, "openconfig_platform": {}}

    def fake(dd, dev, path, label):
        if label == "openconfig_platform":
            return label, {"_error": _LEAKY}
        return label, good[label]

    with patch.object(overlay, "_fetch", fake):
        out = overlay.grpc_get_features({"cvp": "cv:443"}, "SN1")
    assert out["object"]["snapshots"] == {"features_guess": {"enabled": True}}
    assert "feature_subtrees_failed:openconfig_platform" in out["warnings"]
    assert "UNAVAILABLE" not in repr(out)


def test_is_error_stub_only_matches_lone_error_dicts():
    assert overlay._is_error_stub({"_error": "boom"})
    assert not overlay._is_error_stub({"_error": "boom", "status": "Ok"})
    assert not overlay._is_error_stub({"status": "Ok"})
    assert not overlay._is_error_stub({})
    assert not overlay._is_error_stub(None)
    assert not overlay._is_error_stub(["_error"])
