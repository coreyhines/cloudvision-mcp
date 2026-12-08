"""Regression tests: configstatus RPCs must be keyed by the resolved serial.

The device.config member accepts "serial, hostname, FQDN, or system MAC"
(members/device.py::_device_id_property) but is the one device member that
skips ``resolve_device_to_serial`` before calling ``grpc_get_device_config``.
The function resolves the input to a serial internally (REST inventory lookup,
gRPC GetOne by serial, GetOne by hostname) but the configstatus
SummaryRequest/ConfigurationRequest were built from the raw input, so every
hostname/FQDN/MAC query missed the configstatus rows and degraded to
warnings + partial coverage.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from cvp_mcp.grpc import config


def _run_config(device_id: str, facts: dict, stubs: tuple):
    """Call grpc_get_device_config with stubs and lookup fakes; return output."""
    summary_stub, cfg_stub = stubs
    channel = MagicMock()
    datadict = {"cvp": "cvp.example.com:443", "cvtoken": "", "cert": None}
    with (
        patch.object(config.cs, "SummaryServiceStub", return_value=summary_stub),
        patch.object(config.cs, "ConfigurationServiceStub", return_value=cfg_stub),
        patch.object(
            config,
            "_inventory_lookup_device",
            return_value=(dict(facts), None),
        ),
        patch.object(
            config, "grpc_one_inventory_serial", return_value=None
        ) as one_serial,
        patch.object(config, "grpc_one_device_by_hostname", return_value=None),
    ):
        out = config.grpc_get_device_config(channel, datadict, device_id)
    return out, one_serial


def _stubs_with_keys(keys_seen: dict):
    summary_stub = MagicMock()
    summary_stub.GetOne.side_effect = lambda req, timeout=None: (
        keys_seen.setdefault("summary", req.key.device_id.value)
    )
    cfg_stub = MagicMock()
    cfg_stub.GetOne.side_effect = lambda req, timeout=None: keys_seen.setdefault(
        "config", []
    ).append((req.key.device_id.value, req.key.type))
    return summary_stub, cfg_stub


_FACTS = {"serial_number": "JPE19151498", "hostname": "720xp-48", "device_type": "EOS"}


def test_hostname_query_keys_configstatus_rpcs_by_resolved_serial():
    keys_seen: dict = {}
    stubs = _stubs_with_keys(keys_seen)
    out, one_serial = _run_config("720xp-48", _FACTS, stubs)

    assert keys_seen["summary"] == "JPE19151498"
    assert [key for key, _ in keys_seen["config"]] == ["JPE19151498", "JPE19151498"]
    # Inventory GetOne stays on the user input; the configstatus key is the
    # serial resolved from the REST lookup.
    assert one_serial.call_args.args[1] == "720xp-48"
    assert out["object"]["device_id"] == "720xp-48"
    assert out["object"]["device_facts"]["serial_number"] == "JPE19151498"


def test_serial_query_still_keys_rpcs_by_serial():
    keys_seen: dict = {}
    stubs = _stubs_with_keys(keys_seen)
    out, one_serial = _run_config("JPE19151498", _FACTS, stubs)

    assert keys_seen["summary"] == "JPE19151498"
    assert [key for key, _ in keys_seen["config"]] == ["JPE19151498", "JPE19151498"]
    assert one_serial.call_args.args[1] == "JPE19151498"
    assert out["object"]["device_id"] == "JPE19151498"


def test_unresolved_query_falls_back_to_raw_input():
    """No facts resolved: keep the raw input as the key (prior behavior)."""
    keys_seen: dict = {}
    stubs = _stubs_with_keys(keys_seen)
    out, _ = _run_config("unknown-host", {}, stubs)

    assert keys_seen["summary"] == "unknown-host"
    assert [key for key, _ in keys_seen["config"]] == ["unknown-host", "unknown-host"]
    assert out["object"]["device_id"] == "unknown-host"
