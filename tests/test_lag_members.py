"""device.lag_members: Port-Channel -> physical member ports, without config text."""

from unittest.mock import MagicMock, patch

from cloudvision.Connector.codec import Path

from cvp_mcp.grpc import lag
from cvp_mcp.grpc.lag import (
    normalize_port_channel,
    parse_lag_membership,
    port_channel_name,
)
from cvp_mcp.members import device as device_members
from cvp_mcp.tool_groups import MEMBER_ACTIONS

_PO8_PTR = Path(
    ["Sysdb", "interface", "config", "eth", "lag", "intfConfig", "Port-Channel8"]
)


def test_port_channel_name_accepts_path_list_dict_and_text():
    assert port_channel_name(_PO8_PTR) == "Port-Channel8"
    assert port_channel_name(["Sysdb", "x", "Port-Channel10"]) == "Port-Channel10"
    assert port_channel_name({"ptr": ["a", "Port-Channel2"]}) == "Port-Channel2"
    assert port_channel_name("... Port-Channel99 ...") == "Port-Channel99"
    assert port_channel_name(None) is None
    assert port_channel_name(["Ethernet1"]) is None


def test_normalize_port_channel_aliases():
    assert normalize_port_channel("Po8") == "Port-Channel8"
    assert normalize_port_channel("port-channel8") == "Port-Channel8"
    assert normalize_port_channel("8") == "Port-Channel8"
    assert normalize_port_channel("Port-Channel8") == "Port-Channel8"
    assert normalize_port_channel("  ") is None


def test_parse_lag_membership_groups_configured_and_live():
    phy = {
        "Ethernet8/1": {
            "lag": _PO8_PTR,
            "mode": {"Name": "lacpModeActive", "Value": 1},
        },
        "Ethernet27/1": {
            "lag": Path(
                [
                    "Sysdb",
                    "interface",
                    "config",
                    "eth",
                    "lag",
                    "intfConfig",
                    "Port-Channel1",
                ]
            ),
            "mode": "lacpModeOn",
        },
        "Ethernet99": {"description": "not a lag member"},
    }
    live = {
        "Port-Channel8": {"Ethernet8/1": {}},
        "Port-Channel1": {"Ethernet27/1": {}, "Ethernet28/1": {}},
        "status": {"ignored": True},
    }

    rows = parse_lag_membership(phy, live)

    assert [r["port_channel"] for r in rows] == ["Port-Channel1", "Port-Channel8"]
    po1 = rows[0]
    assert po1["configured_members"] == ["Ethernet27/1"]
    assert po1["active_members"] == ["Ethernet27/1", "Ethernet28/1"]
    assert po1["lacp_mode"] == "on"
    po8 = rows[1]
    assert po8["configured_members"] == ["Ethernet8/1"]
    assert po8["active_members"] == ["Ethernet8/1"]
    assert po8["lacp_mode"] == "active"


def _fake_keyed(_client, _device_id, path, dtype="device", *, key_index=-1):
    del dtype
    path_s = [str(p) for p in path]
    if "phyIntf" in path_s:
        return {
            "Ethernet8/1": {
                "lag": _PO8_PTR,
                "mode": {"Name": "lacpModeActive", "Value": 1},
            }
        }
    if "intfStatus" in path_s:
        assert key_index == -2
        return {"Port-Channel8": {"Ethernet8/1": {}}}
    return {}


def test_po8_filter_returns_full_coverage():
    with (
        patch.object(lag, "GRPCClient", MagicMock()),
        patch.object(lag, "get_device_path_keyed", side_effect=_fake_keyed),
    ):
        result = lag.grpc_get_lag_members(
            {"cvp": "cv.example:443", "cvtoken": "t"}, "SN1", "Po8"
        )

    assert result["coverage"] == "full"
    assert result["warnings"] == []
    assert result["object"]["port_channel_filter"] == "Port-Channel8"
    assert len(result["items"]) == 1
    assert result["items"][0]["port_channel"] == "Port-Channel8"
    assert result["items"][0]["configured_members"] == ["Ethernet8/1"]
    assert result["items"][0]["active_members"] == ["Ethernet8/1"]


def test_unknown_port_channel_is_warning_not_error():
    with (
        patch.object(lag, "GRPCClient", MagicMock()),
        patch.object(lag, "get_device_path_keyed", side_effect=_fake_keyed),
    ):
        result = lag.grpc_get_lag_members(
            {"cvp": "cv.example:443", "cvtoken": "t"}, "SN1", "99"
        )

    assert result["coverage"] == "none"
    assert "port_channel_not_found" in result["warnings"]
    assert result["items"] == []


def test_no_filter_lists_every_port_channel():
    with (
        patch.object(lag, "GRPCClient", MagicMock()),
        patch.object(lag, "get_device_path_keyed", side_effect=_fake_keyed),
    ):
        result = lag.grpc_get_lag_members(
            {"cvp": "cv.example:443", "cvtoken": "t"}, "SN1"
        )

    assert result["coverage"] == "full"
    assert [r["port_channel"] for r in result["items"]] == ["Port-Channel8"]


def test_connector_failure_uses_sanitized_warning():
    with patch.object(lag, "GRPCClient", MagicMock(side_effect=RuntimeError("boom"))):
        result = lag.grpc_get_lag_members(
            {"cvp": "cv.example:443", "cvtoken": "t"}, "SN1"
        )

    assert result["coverage"] == "none"
    assert result["warnings"] == ["lag_members_failed"]
    assert "boom" not in str(result)


def test_live_failure_yields_partial_coverage():
    def _keyed(_client, _device_id, path, dtype="device", *, key_index=-1):
        del dtype, key_index
        if "phyIntf" in [str(p) for p in path]:
            return {
                "Ethernet8/1": {
                    "lag": _PO8_PTR,
                    "mode": {"Name": "lacpModeActive", "Value": 1},
                }
            }
        raise RuntimeError("live boom")

    with (
        patch.object(lag, "GRPCClient", MagicMock()),
        patch.object(lag, "get_device_path_keyed", side_effect=_keyed),
    ):
        result = lag.grpc_get_lag_members(
            {"cvp": "cv.example:443", "cvtoken": "t"}, "SN1", "Po8"
        )

    assert result["coverage"] == "partial"
    assert "live_member_status_unavailable" in result["warnings"]
    assert result["items"][0]["configured_members"] == ["Ethernet8/1"]
    assert result["items"][0]["active_members"] == []
    assert "boom" not in str(result)


def test_empty_live_success_is_not_unavailable():
    """A successful empty live map means nothing is bundled, not a read failure."""

    def _keyed(_client, _device_id, path, dtype="device", *, key_index=-1):
        del dtype, key_index
        if "phyIntf" in [str(p) for p in path]:
            return {
                "Ethernet8/1": {
                    "lag": _PO8_PTR,
                    "mode": {"Name": "lacpModeActive", "Value": 1},
                }
            }
        return {}

    with (
        patch.object(lag, "GRPCClient", MagicMock()),
        patch.object(lag, "get_device_path_keyed", side_effect=_keyed),
    ):
        result = lag.grpc_get_lag_members(
            {"cvp": "cv.example:443", "cvtoken": "t"}, "SN1", "Po8"
        )

    assert result["coverage"] == "full"
    assert "live_member_status_unavailable" not in result["warnings"]
    assert result["items"][0]["configured_members"] == ["Ethernet8/1"]
    assert result["items"][0]["active_members"] == []


def test_device_group_exposes_lag_members_schema():
    specs = device_members.members()
    assert "lag_members" in specs
    assert specs["lag_members"].required == ["device_id"]
    assert "port_channel" in specs["lag_members"].properties
    assert "device.lag_members" in MEMBER_ACTIONS
