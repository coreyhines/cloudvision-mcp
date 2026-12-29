"""Reads ask the server once, and only for what the answer needs."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import grpc
import pytest
from cloudvision.Connector.codec import FrozenDict

from cvp_mcp.grpc import (
    config,
    connector,
    device_resolve,
    interfaces,
    inventory,
    lldp,
    studios,
)

_DATADICT = {"cvp": "h:443", "cvtoken": "t"}
_PORTS = ["Sysdb", "l2discovery", "lldp", "status", "local", "1", "portStatus"]


def _notif(path: list, updates: dict) -> dict:
    return {"path_elements": path, "updates": updates}


def _client(notifs: list[dict]) -> MagicMock:
    client = MagicMock()
    client.get.return_value = [{"notifications": notifs}]
    return client


def _neighbor(name: str) -> dict:
    # The Connector nests FrozenDicts, which are not ``dict`` instances.
    value = FrozenDict({"value": FrozenDict({"value": name})})
    return {"sysName": value, "ethAddr": "aa:bb:cc:dd:ee:ff"}


def _lldp(client: MagicMock, **kwargs) -> dict:
    return lldp.grpc_get_lldp_neighbors(
        _DATADICT, "SN1", _shared_client=client, **kwargs
    )


def test_lldp_reads_a_whole_switch_in_one_request():
    client = _client(
        [
            _notif([*_PORTS, "Ethernet8"], {"name": "Ethernet8"}),
            _notif([*_PORTS, "Ethernet9"], {"name": "Ethernet9"}),
            _notif([*_PORTS, "Ethernet8", "remoteSystem", "1"], _neighbor("host-a")),
            _notif([*_PORTS, "Ethernet8", "remoteSystem", "4"], _neighbor("host-b")),
            _notif([*_PORTS, "Management1", "remoteSystem", "2"], _neighbor("sw2")),
            # A later fragment of a neighbor already seen.
            _notif([*_PORTS, "Ethernet8", "remoteSystem", "4"], {"ttl": 120}),
        ]
    )
    out = _lldp(client)
    assert client.get.call_count == 1
    assert out["coverage"] == "full"
    # Two neighbors on one port stay two rows; Management ports are included.
    assert [
        (r["local_interface"], r["neighbor_key"], r["system_name"])
        for r in out["items"]
    ] == [
        ("Ethernet8", "1", "host-a"),
        ("Ethernet8", "4", "host-b"),
        ("Management1", "2", "sw2"),
    ]
    assert out["items"][1]["ttl_sec"] == 120


def test_lldp_port_filter_is_sent_to_the_server():
    client = _client([_notif([*_PORTS, "Ethernet8"], {"name": "Ethernet8"})])
    with patch.object(lldp, "create_query") as create_query:
        out = _lldp(client, port_name="Ethernet8")
    for call in create_query.call_args_list:
        path = call.args[0][0][0]
        assert path[path.index("portStatus") + 1] == "Ethernet8"
    # The port exists and has no neighbor: an answer, with no further probing.
    assert client.get.call_count == 1
    assert out["coverage"] == "full"
    assert out["warnings"] == ["no_lldp_neighbors"]


def test_lldp_same_neighbor_in_both_buckets_is_one_row():
    client = _client(
        [
            _notif([*_PORTS, "Ethernet1", "remoteSystem", "1"], _neighbor("a")),
            _notif([*_PORTS, "Ethernet1", "remoteSystemByMsap", "x"], _neighbor("a")),
        ]
    )
    assert len(_lldp(client)["items"]) == 1


def test_lldp_neighbor_index_is_sent_as_a_number():
    with patch.object(lldp, "create_query") as create_query:
        _lldp(_client([]), port_name="Ethernet8", remote_neighbor_key="4")
    paths = [call.args[0][0][0] for call in create_query.call_args_list]
    assert [p[-1] for p in paths if p[-2] == "remoteSystem"] == [4]


def test_lldp_neighbor_key_keeps_a_neighbor_only_in_the_msap_bucket():
    client = _client(
        [_notif([*_PORTS, "Ethernet1", "remoteSystemByMsap", "x"], _neighbor("a"))]
    )
    out = _lldp(client, port_name="Ethernet1", remote_neighbor_key="x")
    assert [row["system_name"] for row in out["items"]] == ["a"]


def test_lldp_absent_tree_tries_only_the_few_legacy_paths():
    client = _client([])
    out = _lldp(client)
    legacy = lldp._legacy_lldp_paths()
    assert client.get.call_count == 1 + len(legacy)
    # A repeated serial makes the server return nothing.
    assert {path[0] for path in legacy} == {"Sysdb", "Smash"}
    assert out["coverage"] == "none"
    assert out["warnings"] == ["no_lldp_data_at_known_paths"]


def test_lldp_failed_read_is_reported_and_not_retried_elsewhere():
    client = MagicMock()
    client.get.side_effect = RuntimeError("boom")
    out = _lldp(client)
    assert client.get.call_count == 1
    assert out["coverage"] == "none"
    assert out["warnings"] == ["lldp_query_failed"]


def test_interfaces_request_only_the_fields_they_use():
    with patch.object(interfaces, "get_device_path_keyed", return_value={}) as keyed:
        interfaces._connector_device_config_with_client(MagicMock(), _DATADICT, "SN1")
    asked = [call.kwargs["keys"] for call in keyed.call_args_list]
    # ``name`` is on every node; without it a node could be left out.
    assert all("name" in keys for keys in asked)
    assert "description" in asked[0] and "operStatus" in asked[1]


def test_keyed_get_passes_the_field_list_on():
    with patch.object(connector, "create_query") as create_query:
        connector.get_device_path_keyed(_client([]), "SN1", ["a"], keys=("name",))
    assert create_query.call_args.args[0] == [(["a"], ["name"])]


def test_devices_are_fetched_in_one_request():
    def _row(serial: str, error: str = "") -> SimpleNamespace:
        dev = inventory.models.Device()
        dev.key.device_id.value = serial
        return SimpleNamespace(value=dev, error=SimpleNamespace(value=error))

    stub = MagicMock()
    stub.GetSome.return_value = [
        _row("SN2"),
        _row("GONE", "not found"),
        _row("SN1"),
    ]
    with (
        patch.object(inventory.services, "DeviceServiceStub", return_value=stub),
        patch.object(
            inventory,
            "convert_response_to_switch",
            side_effect=lambda r: {"serial_number": r.value.key.device_id.value},
        ),
    ):
        out = inventory.grpc_devices_by_serial(
            MagicMock(), ["SN1", "SN2", "SN1", "GONE", ""]
        )
        assert inventory.grpc_devices_by_serial(MagicMock(), []) == {}
    assert out == {
        "SN1": {"serial_number": "SN1"},
        "SN2": {"serial_number": "SN2"},
        "GONE": None,
    }
    stub.GetSome.assert_called_once()
    stub.GetOne.assert_not_called()


def test_bug_details_are_fetched_in_one_request():
    client = _client(
        [
            _notif(["BugAlerts", "bugs", 2], {"summary": "two"}),
            _notif(["BugAlerts", "bugs", 1], {"summary": "one"}),
            _notif(["BugAlerts", "bugs", 1], {"severity": "sev2"}),
        ]
    )
    with patch.object(connector, "GRPCClient") as grpc_client:
        grpc_client.return_value.__enter__.return_value = client
        out = connector.conn_get_info_bugs(_DATADICT, [1, 2, 3])
        assert connector.conn_get_info_bugs(_DATADICT, []) == {}
    assert client.get.call_count == 1
    assert out == {
        1: {"summary": "one", "severity": "sev2"},
        2: {"summary": "two"},
        3: {},
    }


def test_unknown_device_lists_the_inventory_once():
    with (
        patch.object(device_resolve, "grpc_one_inventory_serial", return_value=None),
        patch.object(device_resolve, "grpc_one_device_by_hostname", return_value=None),
        patch.object(
            device_resolve, "grpc_all_inventory", return_value=([], [])
        ) as scan,
        patch.object(device_resolve, "_inventory_lookup_device") as rest,
    ):
        device_resolve.resolve_device_to_serial(_DATADICT, "nope", channel=MagicMock())
    scan.assert_called_once()
    rest.assert_not_called()


def test_rest_inventory_still_covers_a_failed_scan():
    facts = {"serial_number": "SN1", "hostname": "sw1"}
    with (
        patch.object(device_resolve, "grpc_one_inventory_serial", return_value=None),
        patch.object(device_resolve, "grpc_one_device_by_hostname", return_value=None),
        patch.object(device_resolve, "grpc_all_inventory", side_effect=grpc.RpcError()),
        patch.object(
            device_resolve, "_inventory_lookup_device", return_value=(facts, None)
        ),
    ):
        serial, *_ = device_resolve.resolve_device_to_serial(
            _DATADICT, "sw1", channel=MagicMock()
        )
    assert serial == "SN1"


def test_device_config_skips_the_inventory_download_when_already_resolved():
    switch = {"serial_number": "SN1", "hostname": "sw1", "device_type": "EOS"}
    with (
        patch.object(config, "grpc_one_inventory_serial", return_value=switch),
        patch.object(config, "_inventory_lookup_device") as rest,
        patch.object(config.cs, "SummaryServiceStub"),
        patch.object(config.cs, "ConfigurationServiceStub"),
    ):
        config.grpc_get_device_config(MagicMock(), _DATADICT, "SN1")
    rest.assert_not_called()


def _workspace(name: str, state: str) -> dict:
    return {"key": {"workspaceId": name}, "state": f"WORKSPACE_STATE_{state}"}


@pytest.mark.parametrize(
    ("args", "sent", "listed"),
    [
        ((), [{"state": "WORKSPACE_STATE_PENDING"}], ["open"]),
        (("submitted",), [{"state": "WORKSPACE_STATE_SUBMITTED"}], ["done"]),
        (("all",), None, ["open", "done"]),
    ],
)
def test_workspaces_filter_by_state(args, sent, listed):
    rows = [_workspace("open", "PENDING"), _workspace("done", "SUBMITTED")]
    with patch.object(
        studios, "get_ndjson_all_values_with_bearer", return_value=(rows, None, [])
    ) as read:
        out = studios.get_cvp_workspaces(_DATADICT, *args)
    assert read.call_args.kwargs["partial_eq_filter"] == sent
    # Holds even if a server ignores the filter.
    assert [item["workspace_id"] for item in out["items"]] == listed


def test_no_workspace_in_a_state_is_not_a_failure():
    empty = (None, "empty_response", [])
    with patch.object(studios, "get_ndjson_all_values_with_bearer", return_value=empty):
        none_open = studios.get_cvp_workspaces(_DATADICT)
        broken = studios.get_cvp_workspaces(_DATADICT, "all")
        invalid = studios.get_cvp_workspaces(_DATADICT, "bogus")
    assert (none_open["coverage"], none_open["warnings"]) == ("full", [])
    assert (broken["coverage"], broken["warnings"]) == ("none", ["empty_response"])
    assert invalid["warnings"] == ["invalid_state"]
