"""L3 addresses come from Sysdb/ip/config/ipIntfConfig.

The old code queried Sysdb/ip/config/addr/* and .../ifAddr/*, neither of
which exists; probing 720xp-48 showed Sysdb/ip/config has a single child,
ipIntfConfig, holding Vlan5, Loopback1, Loopback100 and Management1. The
address field is addrWithMask, not address/prefix/ipAddr.
"""

from unittest.mock import MagicMock, patch

from cvp_mcp.grpc import interfaces

# Shape confirmed by meta(action="probe_path") against 720xp-48.
_KEYED = {
    "Loopback1": {
        "name": "Loopback1",
        "addrWithMask": "172.16.0.2/32",
        "addrSource": {"Name": "manual", "Value": 1},
    },
    "Loopback100": {
        "name": "Loopback100",
        "addrWithMask": "81.81.81.81/32",
        "addrSource": {"Name": "manual", "Value": 1},
    },
    "Management1": {
        "name": "Management1",
        "addrWithMask": "0.0.0.0/0",
        "addrSource": {"Name": "dhcp", "Value": 2},
    },
    # DHCP with nothing assigned: the config tree says 0.0.0.0/0, which is
    # a placeholder meaning "unset", not an address the interface holds.
    "Vlan5": {
        "name": "Vlan5",
        "addrWithMask": "0.0.0.0/0",
        "virtualAddrWithMask": "0.0.0.0/0",
        "addrSource": {"Name": "dhcp", "Value": 2},
    },
}


def _run():
    with patch.object(interfaces, "GRPCClient", MagicMock()):
        with patch.object(
            interfaces, "get_device_path_keyed", return_value=dict(_KEYED)
        ):
            return interfaces.grpc_get_ip_interfaces({"cvp": "cv:443"}, "SN1")


def test_ip_interface_paths_try_ipintfconfig_first():
    """The legacy addr/ifAddr paths stay as fallbacks for other platforms,
    but the one that actually exists here must be tried first."""
    rendered = [
        "/".join(interfaces.render_path(p))
        for p in interfaces.ip_interface_paths("SN1")
    ]
    assert rendered[0].endswith("Sysdb/ip/config/ipIntfConfig/*")


def test_reports_addresses_from_addr_with_mask():
    result = _run()
    by_intf = {r["interface"]: r for r in result["items"]}
    assert by_intf["Loopback1"]["address"] == "172.16.0.2/32"
    assert by_intf["Loopback100"]["address"] == "81.81.81.81/32"
    assert result["coverage"] == "full"


def test_infers_address_family():
    by_intf = {r["interface"]: r for r in _run()["items"]}
    assert by_intf["Loopback1"]["address_family"] == "ipv4"


def test_reports_address_origin():
    by_intf = {r["interface"]: r for r in _run()["items"]}
    assert by_intf["Management1"]["origin"] == "dhcp"
    assert by_intf["Loopback1"]["origin"] == "manual"


def test_keeps_l3_interface_with_no_address_yet():
    """A DHCP interface without a lease must not vanish."""
    by_intf = {r["interface"]: r for r in _run()["items"]}
    assert "Vlan5" in by_intf
    assert by_intf["Vlan5"]["address"] == ""


def test_interface_names_are_not_nested_paths():
    """The old walker emitted prefixes like 'addr/1/2'; keys are interfaces."""
    for row in _run()["items"]:
        assert "/" not in row["interface"]


def test_fallback_candidate_success_is_full_coverage():
    """Ordered alternatives: a miss then a hit is full coverage, not partial."""
    calls = {"n": 0}

    def _keyed(_client, _device_id, path_elts):
        calls["n"] += 1
        # First candidate (ipIntfConfig) fails; second (addr) returns rows.
        if calls["n"] == 1:
            raise RuntimeError("UNAVAILABLE: resource exhausted")
        return {"Ethernet9": {"address": "10.9.9.9/24"}}

    with patch.object(interfaces, "GRPCClient", MagicMock()):
        with patch.object(interfaces, "get_device_path_keyed", side_effect=_keyed):
            result = interfaces.grpc_get_ip_interfaces({"cvp": "cv:443"}, "SN1")

    assert result["coverage"] == "full"
    assert not any(w.startswith("ip_path_failed:") for w in result["warnings"])
    assert any(r.get("interface") == "Ethernet9" for r in result["items"])


def test_all_candidate_paths_failing_is_partial():
    def _keyed(_client, _device_id, path_elts):
        raise RuntimeError("UNAVAILABLE: resource exhausted")

    with patch.object(interfaces, "GRPCClient", MagicMock()):
        with patch.object(interfaces, "get_device_path_keyed", side_effect=_keyed):
            result = interfaces.grpc_get_ip_interfaces({"cvp": "cv:443"}, "SN1")

    assert result["coverage"] == "partial"
    assert any(w.startswith("ip_path_failed:") for w in result["warnings"])


def test_reports_partial_when_an_interface_node_is_not_a_dict():
    """An interface key whose node is not a dict is skipped; that is partial."""
    keyed = dict(_KEYED)
    keyed["Ethernet2"] = "corrupt"  # not a dict

    with patch.object(interfaces, "GRPCClient", MagicMock()):
        with patch.object(interfaces, "get_device_path_keyed", return_value=keyed):
            result = interfaces.grpc_get_ip_interfaces({"cvp": "cv:443"}, "SN1")

    by_intf = {r["interface"]: r for r in result["items"]}
    assert "Ethernet2" not in by_intf
    assert result["coverage"] == "partial"
    assert any(w.startswith("ip_interface_rows_skipped:") for w in result["warnings"])


def test_unset_placeholder_address_is_not_reported_as_an_address():
    """0.0.0.0/0 in the config tree means "no static address", not an address.

    Reporting it verbatim made Management1 look like it held 0.0.0.0/0, and
    marked it primary. The interface is still listed; the address is empty.
    """
    by_intf = {r["interface"]: r for r in _run()["items"]}
    assert by_intf["Management1"]["address"] == ""
    assert by_intf["Management1"]["primary"] is False
    assert by_intf["Management1"]["origin"] == "dhcp"
    assert by_intf["Vlan5"]["virtual_address"] == ""
    assert by_intf["Loopback1"]["primary"] is True
