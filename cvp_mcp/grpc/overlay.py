"""Features, EVPN/VxLAN hints, and system health via Connector (best-effort)."""

from __future__ import annotations

import logging
from typing import Any

from cloudvision.Connector.codec import Wildcard
from cloudvision.Connector.grpc_client import GRPCClient

from cvp_mcp.env import normalize_api_token
from cvp_mcp.grpc.connector import (
    get_device_path_either,
    get_device_path_keyed,
    serialize_cloudvision_data,
)
from cvp_mcp.grpc.envelope import tool_envelope
from cvp_mcp.grpc.sysdb_parse import flatten_nested_device_map


def _cvp_addr(datadict: dict[str, Any]) -> str:
    cvp = (datadict.get("cvp") or "").strip()
    if cvp and ":" not in cvp:
        cvp = f"{cvp}:443"
    return cvp


def health_paths(device_id: str) -> tuple[tuple[str, list[Any]], ...]:
    """Health subtrees at the depth where readings actually live.

    Sysdb/environment/* stops on Path pointers, so the old query returned
    pointers rather than values. Keyed results preserve identity, so one
    trailing wildcard at the right depth collects every sensor in one query.
    """
    env = [device_id, "Sysdb", "environment", "archer"]
    return (
        ("system", [device_id, "Sysdb", "sys", "status", "system"]),
        ("version", [device_id, "Sysdb", "sys", "version"]),
        (
            "power_supplies",
            env + ["power", "status", "powerSupply", Wildcard()],
        ),
        (
            "temperature",
            env + ["temperature", "status", "system", Wildcard()],
        ),
        ("fans", env + ["cooling", "status", Wildcard()]),
    )


def _fetch(
    datadict: dict[str, Any], device_id: str, path: list, label: str
) -> tuple[str, dict[str, Any]]:
    token = normalize_api_token(datadict.get("cvtoken"))
    try:
        with GRPCClient(grpcAddr=_cvp_addr(datadict), tokenValue=token) as client:
            if path and isinstance(path[-1], Wildcard):
                # Keyed, or sibling sensors collapse onto one another.
                return label, get_device_path_keyed(client, device_id, path[1:])
            raw = get_device_path_either(client, device_id, path)
        data = serialize_cloudvision_data(raw)
        data = flatten_nested_device_map(data) if isinstance(data, dict) else {}
        return label, data
    except Exception as e:
        logging.debug("overlay fetch %s: %s", label, e)
        return label, {"_error": str(e)}


def _is_error_stub(value: Any) -> bool:
    """True when :func:`_fetch` signalled failure instead of returning readings.

    ``_fetch`` marks a failed subtree with a lone ``_error`` key. Serving that
    stub as a sensor reading would tell a caller a subtree had no data where in
    fact the query failed, and the stub text carries the serial and internal
    dataset path.
    """
    return isinstance(value, dict) and len(value) == 1 and "_error" in value


def grpc_get_features(datadict: dict[str, Any], device_id: str) -> dict[str, Any]:
    device_id = (device_id or "").strip()
    if not device_id:
        return tool_envelope(
            device_id=None,
            data_source="connector:device:Sysdb/feature",
            coverage="none",
            obj={},
            warnings=["missing_device_id"],
        )
    warnings: list[str] = []
    snapshots: dict[str, Any] = {}
    failed: list[str] = []
    for label, path in (
        (
            "features_guess",
            [device_id, "Sysdb", "feature", Wildcard()],
        ),
        (
            "openconfig_platform",
            [device_id, "Sysdb", "arista-openconfig", Wildcard()],
        ),
    ):
        _, data = _fetch(datadict, device_id, path, label)
        if _is_error_stub(data):
            failed.append(label)
            continue
        if data:
            snapshots[label] = data
    if failed:
        # Names only: stub text carries serial, dataset path, and gRPC status.
        warnings.append(f"feature_subtrees_failed:{','.join(failed)}")
    if not snapshots:
        warnings.append("no_feature_paths_returned_data")
    return tool_envelope(
        device_id=device_id,
        data_source="connector:device:Sysdb/feature",
        coverage="partial",
        obj={"device_id": device_id, "snapshots": snapshots},
        warnings=warnings,
    )


def grpc_get_evpn(datadict: dict[str, Any], device_id: str) -> dict[str, Any]:
    device_id = (device_id or "").strip()
    if not device_id:
        return tool_envelope(
            device_id=None,
            data_source="connector:device:Sysdb/evpn",
            coverage="none",
            obj={},
            warnings=["missing_device_id"],
        )
    warnings: list[str] = []
    _, data = _fetch(
        datadict,
        device_id,
        [device_id, "Sysdb", "evpn", Wildcard()],
        "evpn",
    )
    if _is_error_stub(data):
        # Do not serve the stub: its text carries serial, path, and gRPC status.
        warnings.append("evpn_fetch_failed")
        data = {}
    elif not data:
        warnings.append("no_evpn_data")
    return tool_envelope(
        device_id=device_id,
        data_source="connector:device:Sysdb/evpn",
        coverage="partial",
        obj={"device_id": device_id, "evpn": data},
        warnings=warnings,
    )


def grpc_get_vxlan(datadict: dict[str, Any], device_id: str) -> dict[str, Any]:
    device_id = (device_id or "").strip()
    if not device_id:
        return tool_envelope(
            device_id=None,
            data_source="connector:device:Sysdb/vxlan",
            coverage="none",
            obj={},
            warnings=["missing_device_id"],
        )
    warnings: list[str] = []
    paths = (
        [device_id, "Sysdb", "vxlan", Wildcard()],
        [device_id, "Sysdb", "interface", "config", "vxlan", Wildcard()],
    )
    merged: dict[str, Any] = {}
    failed: list[str] = []
    for path in paths:
        _, data = _fetch(datadict, device_id, list(path), "vxlan")
        key = "/".join(str(p) for p in path)
        if _is_error_stub(data):
            failed.append(key)
            continue
        if data:
            merged[key] = data
    if failed:
        warnings.append(f"vxlan_paths_failed:{','.join(failed)}")
    if not merged:
        warnings.append("no_vxlan_data")
    return tool_envelope(
        device_id=device_id,
        data_source="connector:device:Sysdb/vxlan",
        coverage="partial",
        obj={"device_id": device_id, "vxlan": merged},
        warnings=warnings,
    )


def grpc_get_system_health(datadict: dict[str, Any], device_id: str) -> dict[str, Any]:
    device_id = (device_id or "").strip()
    if not device_id:
        return tool_envelope(
            device_id=None,
            data_source="connector:device:Sysdb/sys+environment",
            coverage="none",
            obj={},
            warnings=["missing_device_id"],
        )
    warnings: list[str] = []
    parts: dict[str, Any] = {}
    failed: list[str] = []
    for label, path in health_paths(device_id):
        _, data = _fetch(datadict, device_id, path, label)
        if _is_error_stub(data):
            failed.append(label)
            continue
        parts[label] = data
    if failed:
        # Names only: the stub text carries the serial, the internal dataset
        # path, and the raw gRPC status.
        warnings.append(f"system_health_subtrees_failed:{','.join(failed)}")
    if not parts:
        warnings.append("no_system_health_data")
    return tool_envelope(
        device_id=device_id,
        data_source="connector:device:Sysdb/sys+environment",
        coverage="partial",
        obj={"device_id": device_id, "system": parts},
        warnings=warnings,
    )
