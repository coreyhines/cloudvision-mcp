"""Tests for centralized device_id -> serial resolution."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import grpc

from cvp_mcp.grpc import device_resolve
from cvp_mcp.members.topology import topology_lldp


class _FakeNotFound(grpc.RpcError):
    def code(self) -> grpc.StatusCode:
        return grpc.StatusCode.NOT_FOUND


_PHYSICAL = {
    "hostname": "720xp-24",
    "model": "DCS-720XP-24YC2",
    "serial_number": "JPE19151499",
    "system_mac": "aa:bb:cc:dd:ee:01",
    "version": "4.35.0F",
    "streaming_status": "Active",
    "device_type": "EOS",
    "hardware_revision": "01.00",
    "fqdn": "720xp-24.example.com",
    "domain_name": "example.com",
}


def test_resolve_passthrough_serial():
    channel = MagicMock()
    with patch.object(
        device_resolve, "grpc_one_inventory_serial", return_value=_PHYSICAL
    ) as get_one:
        serial, info, warns, candidates = device_resolve.resolve_device_to_serial(
            {"cvp": "cvp.example:443", "cvtoken": "tok"},
            "JPE19151499",
            channel=channel,
        )
    get_one.assert_called_once_with(channel, "JPE19151499")
    assert serial == "JPE19151499"
    assert info == _PHYSICAL
    assert warns == []
    assert candidates == []


def test_resolve_hostname_to_serial():
    channel = MagicMock()
    with patch.object(device_resolve, "grpc_one_inventory_serial", return_value=None):
        with patch.object(
            device_resolve,
            "grpc_one_device_by_hostname",
            return_value=_PHYSICAL,
        ) as by_host:
            serial, info, warns, candidates = device_resolve.resolve_device_to_serial(
                {"cvp": "cvp.example:443", "cvtoken": "tok"},
                "720xp-24",
                channel=channel,
            )
    by_host.assert_called()
    assert serial == "JPE19151499"
    assert info == _PHYSICAL
    assert warns == []
    assert candidates == []


def test_resolve_fqdn_uses_short_hostname():
    channel = MagicMock()
    with patch.object(device_resolve, "grpc_one_inventory_serial", return_value=None):
        with patch.object(
            device_resolve,
            "grpc_one_device_by_hostname",
            side_effect=[None, _PHYSICAL],
        ) as by_host:
            serial, info, _warns, candidates = device_resolve.resolve_device_to_serial(
                {"cvp": "cvp.example:443", "cvtoken": "tok"},
                "720xp-24.example.com",
                channel=channel,
            )
    assert by_host.call_count >= 2
    assert serial == "JPE19151499"
    assert info == _PHYSICAL
    assert candidates == []


def test_device_matches_query_rejects_bogus_domain():
    """A query that only shares the device's hostname prefix must not match."""
    assert device_resolve._device_matches_query(_PHYSICAL, "720xp-24") is True
    assert (
        device_resolve._device_matches_query(_PHYSICAL, "720xp-24.example.com") is True
    )
    assert (
        device_resolve._device_matches_query(_PHYSICAL, "720xp-24.wrong.test") is False
    )
    assert (
        device_resolve._device_matches_query(
            _PHYSICAL, "720xp-24.evil.example.com.attacker"
        )
        is False
    )


def test_device_matches_query_accepts_own_fqdn_and_prefix():
    """The exact FQDN and a leading-label prefix of it still match."""
    assert (
        device_resolve._device_matches_query(_PHYSICAL, "720xp-24.example.com") is True
    )
    # A leading label of the FQDN (short form) still matches the FQDN prefix.
    assert device_resolve._device_matches_query(_PHYSICAL, "720xp-24") is True


def test_mac_variants_cover_dotted_eos_form():
    """Dotted-hex (EOS display format) is a first-class MAC query form."""
    variants = device_resolve._mac_variants("aa:bb:cc:dd:ee:01")
    assert "aabb.ccdd.ee01" in variants
    assert variants == device_resolve._mac_variants("aabb.ccdd.ee01")
    assert variants == device_resolve._mac_variants("aabbccddeeo1".replace("o", "0"))
    other = device_resolve._mac_variants("aa:bb:cc:dd:ee:02")
    assert "aabb.ccdd.ee01" not in other


def test_dotted_mac_query_matches_exact_path():
    """A dotted query must match a colon-stored MAC exactly, not partially."""
    assert device_resolve._device_matches_query(_PHYSICAL, "aabb.ccdd.ee01") is True
    assert device_resolve._device_matches_query(_PHYSICAL, "aa:bb:cc:dd:ee:01") is True
    assert device_resolve._device_matches_query(_PHYSICAL, "aabbccddee01") is True
    assert device_resolve._device_matches_query(_PHYSICAL, "aabb.ccdd.ee02") is False


def test_resolve_inventory_scan_by_dotted_mac():
    channel = MagicMock()
    with patch.object(device_resolve, "grpc_one_inventory_serial", return_value=None):
        with patch.object(
            device_resolve, "grpc_one_device_by_hostname", return_value=None
        ):
            with patch.object(
                device_resolve,
                "_inventory_lookup_device",
                return_value=({}, "not_found"),
            ):
                with patch.object(
                    device_resolve,
                    "grpc_all_inventory",
                    return_value=([_PHYSICAL], []),
                ):
                    serial, info, warns, candidates = (
                        device_resolve.resolve_device_to_serial(
                            {"cvp": "cvp.example:443", "cvtoken": "tok"},
                            "aabb.ccdd.ee01",
                            channel=channel,
                        )
                    )
    assert serial == "JPE19151499"
    assert info == _PHYSICAL
    assert warns == []
    assert candidates == []


def test_resolve_unknown_device():
    channel = MagicMock()
    with patch.object(device_resolve, "grpc_one_inventory_serial", return_value=None):
        with patch.object(
            device_resolve, "grpc_one_device_by_hostname", return_value=None
        ):
            with patch.object(
                device_resolve,
                "_inventory_lookup_device",
                return_value=({}, "not_found"),
            ):
                with patch.object(
                    device_resolve,
                    "grpc_all_inventory",
                    return_value=([], []),
                ):
                    serial, info, warns, candidates = (
                        device_resolve.resolve_device_to_serial(
                            {"cvp": "cvp.example:443", "cvtoken": "tok"},
                            "missing-switch",
                            channel=channel,
                        )
                    )
    assert serial is None
    assert info is None
    assert warns == []
    assert candidates == []


def test_resolve_empty_device_id():
    serial, info, warns, candidates = device_resolve.resolve_device_to_serial({}, "")
    assert serial is None
    assert info is None
    assert warns == ["missing_device_id"]
    assert candidates == []


def test_resolve_inventory_scan_by_mac():
    channel = MagicMock()
    with patch.object(device_resolve, "grpc_one_inventory_serial", return_value=None):
        with patch.object(
            device_resolve, "grpc_one_device_by_hostname", return_value=None
        ):
            with patch.object(
                device_resolve,
                "_inventory_lookup_device",
                return_value=({}, "not_found"),
            ):
                with patch.object(
                    device_resolve,
                    "grpc_all_inventory",
                    return_value=([_PHYSICAL], []),
                ):
                    serial, info, _warns, candidates = (
                        device_resolve.resolve_device_to_serial(
                            {"cvp": "cvp.example:443", "cvtoken": "tok"},
                            "aa:bb:cc:dd:ee:01",
                            channel=channel,
                        )
                    )
    assert serial == "JPE19151499"
    assert info == _PHYSICAL
    assert candidates == []


_PHYSICAL_48 = {
    **_PHYSICAL,
    "hostname": "720xp-48",
    "model": "CCS-720XP-48TXH-2C-S",
    "serial_number": "JPE19151498",
    "fqdn": "720xp-48.example.com",
}


def test_resolve_model_shorthand_ambiguous():
    channel = MagicMock()
    inventory = [_PHYSICAL, _PHYSICAL_48]
    with patch.object(device_resolve, "grpc_one_inventory_serial", return_value=None):
        with patch.object(
            device_resolve, "grpc_one_device_by_hostname", return_value=None
        ):
            with patch.object(
                device_resolve,
                "_inventory_lookup_device",
                return_value=({}, "not_found"),
            ):
                with patch.object(
                    device_resolve,
                    "grpc_all_inventory",
                    return_value=(inventory, []),
                ):
                    serial, info, warns, candidates = (
                        device_resolve.resolve_device_to_serial(
                            {"cvp": "cvp.example:443", "cvtoken": "tok"},
                            "720xp",
                            channel=channel,
                        )
                    )
    assert serial is None
    assert info is None
    assert "device_ambiguous" in warns
    assert len(candidates) == 2


def test_resolve_model_shorthand_single_match():
    channel = MagicMock()
    with patch.object(device_resolve, "grpc_one_inventory_serial", return_value=None):
        with patch.object(
            device_resolve, "grpc_one_device_by_hostname", return_value=None
        ):
            with patch.object(
                device_resolve,
                "_inventory_lookup_device",
                return_value=({}, "not_found"),
            ):
                with patch.object(
                    device_resolve,
                    "grpc_all_inventory",
                    return_value=([_PHYSICAL], []),
                ):
                    serial, info, warns, candidates = (
                        device_resolve.resolve_device_to_serial(
                            {"cvp": "cvp.example:443", "cvtoken": "tok"},
                            "720xp",
                            channel=channel,
                        )
                    )
    assert serial == "JPE19151499"
    assert info == _PHYSICAL
    assert "resolved_via_inventory_partial_match" in warns
    assert candidates == []


@patch("cvp_mcp.members.topology.resolve_device_to_serial")
@patch("cvp_mcp.members.topology.grpc_get_lldp_neighbors")
@patch("cvp_mcp.members.topology.grpc.secure_channel")
@patch("cvp_mcp.members.topology.createConnection")
@patch("cvp_mcp.members.topology.env_datadict_from_os")
def test_lldp_tool_resolves_hostname_before_connector(
    mock_env: MagicMock,
    mock_conn: MagicMock,
    mock_channel: MagicMock,
    mock_lldp: MagicMock,
    mock_resolve: MagicMock,
) -> None:
    mock_env.return_value = {"cvp": "test.example:443", "cvtoken": "tok"}
    mock_conn.return_value = MagicMock()
    ctx = MagicMock()
    mock_channel.return_value.__enter__ = MagicMock(return_value=ctx)
    mock_channel.return_value.__exit__ = MagicMock(return_value=False)
    mock_resolve.return_value = ("JPE19151499", _PHYSICAL, [], [])
    mock_lldp.return_value = {
        "device_id": "JPE19151499",
        "coverage": "full",
        "items": [{"local_interface": "Ethernet1"}],
        "warnings": [],
        "object": {},
    }

    result = topology_lldp("720xp-24")

    mock_lldp.assert_called_once()
    assert mock_lldp.call_args[0][1] == "JPE19151499"
    assert result["device_id"] == "JPE19151499"
    assert result["object"]["device_id_input"] == "720xp-24"
    assert result["coverage"] == "full"


@patch("cvp_mcp.members.topology.resolve_device_to_serial")
@patch("cvp_mcp.members.topology.grpc.secure_channel")
@patch("cvp_mcp.members.topology.createConnection")
@patch("cvp_mcp.members.topology.env_datadict_from_os")
def test_lldp_tool_unknown_device(
    mock_env: MagicMock,
    mock_conn: MagicMock,
    mock_channel: MagicMock,
    mock_resolve: MagicMock,
) -> None:
    mock_env.return_value = {"cvp": "test.example:443", "cvtoken": "tok"}
    mock_conn.return_value = MagicMock()
    ctx = MagicMock()
    mock_channel.return_value.__enter__ = MagicMock(return_value=ctx)
    mock_channel.return_value.__exit__ = MagicMock(return_value=False)
    mock_resolve.return_value = (
        None,
        None,
        ["device_ambiguous"],
        [_PHYSICAL, _PHYSICAL_48],
    )

    result = topology_lldp("720xp")

    assert "device_ambiguous" in result.get("warnings", [])
    assert result["coverage"] == "none"
    assert len(result["object"]["candidates"]) == 2
