"""LLDP neighbor data via CloudVision Connector (device dataset, best-effort paths)."""

from __future__ import annotations

import logging
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import grpc
from cloudvision.Connector.codec import Wildcard
from cloudvision.Connector.grpc_client import GRPCClient, create_query

from cvp_mcp.env import cvp_credentials_missing_reasons, normalize_api_token
from cvp_mcp.errors import sanitize_warning
from cvp_mcp.grpc.connector import (
    get_device_path,
    path_key,
    serialize_cloudvision_data,
)
from cvp_mcp.grpc.envelope import tool_envelope
from cvp_mcp.grpc.sysdb_parse import eos_name, flatten_nested_device_map

# Primary tree: Sysdb/l2discovery/lldp/status/local/…/portStatus/<intf>/{remoteSystem,remoteSystemByMsap}/…
# Aeris shows fixed instance ids, e.g. …/local/1/portStatus/Ethernet6/remoteSystem/1/
LLDP_DATA_SOURCE = "connector:device:Sysdb/l2discovery/lldp"
LLDP_QUERY_FAILED = "lldp_query_failed"

_LLDP_MED_KEYS: tuple[str, ...] = (
    "lldpMedCapabilities",
    "lldpMedPolicy",
    "lldpMedLocation",
    "lldpMedInventory",
    "medCapabilities",
    "medPolicy",
    "medLocation",
    "medInventory",
)


def _cvp_addr(datadict: dict[str, Any]) -> str:
    cvp = (datadict.get("cvp") or "").strip()
    if cvp and ":" not in cvp:
        cvp = f"{cvp}:443"
    return cvp


def _get_path(
    datadict: dict[str, Any], device_id: str, path: list[Any]
) -> dict[str, Any]:
    token = normalize_api_token(datadict.get("cvtoken"))
    with GRPCClient(grpcAddr=_cvp_addr(datadict), tokenValue=token) as client:
        raw = get_device_path(client, device_id, path)
    raw = serialize_cloudvision_data(raw)
    return flatten_nested_device_map(raw) if isinstance(raw, dict) else {}


def _get_path_with_client(
    client: Any, device_id: str, path: list[Any]
) -> dict[str, Any]:
    """Like _get_path but uses an existing GRPCClient (no new TLS handshake)."""
    raw = get_device_path(client, device_id, path)
    raw = serialize_cloudvision_data(raw)
    return flatten_nested_device_map(raw) if isinstance(raw, dict) else {}


@contextmanager
def _make_lldp_client(datadict: dict[str, Any]) -> Generator[Any, None, None]:
    """Context manager yielding a single GRPCClient for reuse across multiple probes."""
    token = normalize_api_token(datadict.get("cvtoken"))
    with GRPCClient(grpcAddr=_cvp_addr(datadict), tokenValue=token) as client:
        yield client


def _path_for_log(path: list[Any]) -> str:
    """Human-readable path for logs (wildcards shown as ``*``)."""
    return "/".join("*" if isinstance(x, Wildcard) else str(x) for x in path)


def _is_expected_probe_not_found(error: Exception) -> bool:
    """
    True when a candidate Connector path miss is the normal gRPC NOT_FOUND case.

    LLDP probing intentionally tries several path variants; on many devices most
    variants return NOT_FOUND and should not be warning-level noise.
    """
    if isinstance(error, grpc.RpcError):
        try:
            return error.code() == grpc.StatusCode.NOT_FOUND
        except Exception:
            pass
    msg = str(error).lower()
    return "statuscode.not_found" in msg or "grpc_status:5" in msg


def _unwrap_lldp_container(flat: dict[str, Any]) -> dict[str, Any]:
    """If the snapshot is wrapped (neighborStatus / neighborTable / …), return inner map."""
    current = flat
    while isinstance(current, dict) and current:
        unwrapped = False
        for key in ("neighborStatus", "neighborTable", "neighbors", "status"):
            inner = current.get(key)
            if isinstance(inner, dict) and inner:
                if inner is current:
                    return current
                current = inner
                unwrapped = True
                break
        if not unwrapped:
            break
    return current


def _tlv_string(blob: Any) -> str:
    """String from EOS LLDP TLV blobs: plain str or { value: { value: "…" } } / valueStr."""
    if blob is None:
        return ""
    if isinstance(blob, str):
        return blob
    if isinstance(blob, dict):
        vs = blob.get("valueStr")
        if isinstance(vs, dict):
            inner = vs.get("value")
            if isinstance(inner, str):
                return inner
        val = blob.get("value")
        if isinstance(val, dict):
            inner = val.get("value")
            if isinstance(inner, str):
                return inner
            if inner is not None:
                return str(inner)
    return ""


def _flatten_scalar_strings(obj: Any, *, max_depth: int = 5) -> list[str]:
    """Flatten nested scalar-like values to strings, dropping empties."""
    if max_depth < 0:
        return []
    out: list[str] = []
    if obj is None:
        return out
    if isinstance(obj, (str, int, float, bool)):
        s = str(obj).strip()
        if s:
            out.append(s)
        return out
    if isinstance(obj, list):
        for v in obj:
            out.extend(_flatten_scalar_strings(v, max_depth=max_depth - 1))
        return out
    if isinstance(obj, dict):
        # Prefer common payload leaves first to avoid noisy keys in output.
        for k in ("valueStr", "value", "name", "id", "address", "ip", "ipAddress"):
            if k in obj:
                out.extend(_flatten_scalar_strings(obj.get(k), max_depth=max_depth - 1))
        if out:
            return out
        for v in obj.values():
            out.extend(_flatten_scalar_strings(v, max_depth=max_depth - 1))
    return out


def _dedup_preserve(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for v in values:
        if v in seen:
            continue
        seen.add(v)
        out.append(v)
    return out


def _extract_management_addresses(nb: dict[str, Any]) -> list[str]:
    vals: list[str] = []
    for k in ("managementAddress", "managementAddresses", "mgmtAddr", "mgmtAddress"):
        if k in nb:
            vals.extend(_flatten_scalar_strings(nb.get(k)))
    # Some payloads nest management addresses in TLV-ish dicts.
    for k in ("management", "mgmt"):
        if isinstance(nb.get(k), dict):
            vals.extend(_flatten_scalar_strings(nb.get(k)))
    return _dedup_preserve(vals)


def _extract_capability_fields(nb: dict[str, Any]) -> tuple[list[str], list[str]]:
    caps: list[str] = []
    enabled: list[str] = []
    for k in ("systemCapabilities", "capabilities"):
        if k in nb:
            caps.extend(_flatten_scalar_strings(nb.get(k)))
    for k in ("enabledSystemCapabilities", "enabledCapabilities"):
        if k in nb:
            enabled.extend(_flatten_scalar_strings(nb.get(k)))
    return _dedup_preserve(caps), _dedup_preserve(enabled)


def _extract_vlan_fields(nb: dict[str, Any]) -> tuple[str, list[str]]:
    pvid = ""
    pvid_vals = _flatten_scalar_strings(nb.get("pvid"))
    if pvid_vals:
        pvid = pvid_vals[0]
    vlans: list[str] = []
    for k in ("vlanId", "vlanName", "vlans", "portVlans", "vlan"):
        if k in nb:
            vlans.extend(_flatten_scalar_strings(nb.get(k)))
    return pvid, _dedup_preserve(vlans)


def _extract_lldp_med_fields(nb: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    med: dict[str, Any] = {}
    for k in _LLDP_MED_KEYS:
        if k not in nb:
            continue
        vals = _flatten_scalar_strings(nb.get(k))
        if vals:
            med[k] = vals
    if med:
        out["lldp_med"] = med
    return out


def _msap_fields(nb: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    m = nb.get("msap")
    if not isinstance(m, dict):
        return out
    pid = m.get("portIdentifier")
    if isinstance(pid, dict) and pid.get("portId") is not None:
        out["remote_port_id"] = str(pid.get("portId"))
    cid = m.get("chassisIdentifier")
    if isinstance(cid, dict) and cid.get("chassisId") is not None:
        out["remote_chassis_id"] = str(cid.get("chassisId"))
    return out


def _l2_remote_row(
    local_interface: str,
    neighbor_key: str,
    nb: dict[str, Any],
    *,
    neighbor_source: str,
) -> dict[str, Any]:
    """One row from l2discovery LLDP remoteSystem* buckets (Aeris / EOS 4.35+ style)."""
    row: dict[str, Any] = {
        "local_interface": local_interface,
        "neighbor_key": neighbor_key,
        "neighbor_source": neighbor_source,
    }
    name = _tlv_string(nb.get("sysName"))
    if name:
        row["system_name"] = name
    desc = _tlv_string(nb.get("sysDesc"))
    if desc:
        row["system_description"] = desc
    eth = nb.get("ethAddr")
    if isinstance(eth, str) and eth:
        row["eth_addr"] = eth
    row.update(_msap_fields(nb))
    mgmt = _extract_management_addresses(nb)
    if mgmt:
        row["management_address"] = mgmt[0]
        row["management_addresses"] = mgmt
    caps, enabled_caps = _extract_capability_fields(nb)
    if caps:
        row["system_capabilities"] = caps
    if enabled_caps:
        row["enabled_system_capabilities"] = enabled_caps
    pvid, vlans = _extract_vlan_fields(nb)
    if pvid:
        row["pvid"] = pvid
    if vlans:
        row["vlans"] = vlans
    row.update(_extract_lldp_med_fields(nb))
    ttl = nb.get("ttl")
    if isinstance(ttl, (int, float)):
        row["ttl_sec"] = int(ttl)
    return row


def _collect_l2discovery_port_status(obj: Any, items: list[dict[str, Any]]) -> None:
    """Recurse and harvest portStatus/*/remoteSystem*/* leaves."""
    if not isinstance(obj, dict):
        return
    ps = obj.get("portStatus")
    if isinstance(ps, dict):
        for intf_name, pnode in ps.items():
            if not isinstance(pnode, dict):
                continue
            for bucket, label in (
                ("remoteSystem", "remoteSystem"),
                ("remoteSystemByMsap", "remoteSystemByMsap"),
            ):
                rs = pnode.get(bucket)
                if not isinstance(rs, dict):
                    continue
                for ridx, rnode in rs.items():
                    if isinstance(rnode, dict):
                        items.append(
                            _l2_remote_row(
                                str(intf_name),
                                str(ridx),
                                rnode,
                                neighbor_source=label,
                            )
                        )
        return
    for v in obj.values():
        _collect_l2discovery_port_status(v, items)


def _parse_l2discovery_lldp_tree(flat: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    _collect_l2discovery_port_status(flat, items)
    return items


def _neighbor_row(
    local_interface: str, neighbor_key: str, nb: dict[str, Any]
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "local_interface": local_interface,
        "neighbor_key": neighbor_key,
    }
    if "systemName" in nb:
        row["system_name"] = eos_name(nb.get("systemName"))
    if "systemNameStr" in nb:
        row["system_name_str"] = eos_name(nb.get("systemNameStr"))
    if "portId" in nb:
        row["port_id"] = eos_name(nb.get("portId"))
    if "portIdStr" in nb:
        row["port_id_str"] = eos_name(nb.get("portIdStr"))
    if "chassisId" in nb:
        row["chassis_id"] = eos_name(nb.get("chassisId"))
    if "chassisIdStr" in nb:
        row["chassis_id_str"] = eos_name(nb.get("chassisIdStr"))
    if "managementAddress" in nb:
        row["management_address"] = nb["managementAddress"]
    if "mgmtAddr" in nb:
        row["mgmt_addr"] = nb["mgmtAddr"]
    mgmt = _extract_management_addresses(nb)
    if mgmt:
        row["management_addresses"] = mgmt
        row.setdefault("management_address", mgmt[0])
    sn = _tlv_string(nb.get("sysName"))
    if sn and "system_name" not in row:
        row["system_name"] = sn
    desc = _tlv_string(nb.get("sysDesc"))
    if desc:
        row["system_description"] = desc
    caps, enabled_caps = _extract_capability_fields(nb)
    if caps:
        row["system_capabilities"] = caps
    if enabled_caps:
        row["enabled_system_capabilities"] = enabled_caps
    pvid, vlans = _extract_vlan_fields(nb)
    if pvid:
        row["pvid"] = pvid
    if vlans:
        row["vlans"] = vlans
    row.update(_extract_lldp_med_fields(nb))
    return row


def _parse_l2discovery_remote_leaf(flat: dict[str, Any]) -> list[dict[str, Any]]:
    """Handle a Get that returns only one remoteSystem object (no portStatus wrapper)."""
    if not flat:
        return []
    if flat.get("msap") is not None or isinstance(flat.get("sysName"), dict):
        idx = str(flat.get("index", flat.get("name", "0")))
        return [_l2_remote_row("", idx, flat, neighbor_source="remoteLeaf")]
    if flat.get("ethAddr") and (
        flat.get("index") is not None or flat.get("name") is not None
    ):
        idx = str(flat.get("index", flat.get("name", "0")))
        return [_l2_remote_row("", idx, flat, neighbor_source="remoteLeaf")]
    return []


def parse_lldp_flat_to_items(flat: dict[str, Any]) -> list[dict[str, Any]]:
    """Map flattened LLDP Sysdb snapshot to stable rows for MCP clients."""
    items: list[dict[str, Any]] = []
    if not flat:
        return items
    l2 = _parse_l2discovery_lldp_tree(flat)
    if l2:
        l2.sort(
            key=lambda r: (r.get("local_interface") or "", r.get("neighbor_key") or "")
        )
        return l2
    leaf = _parse_lldp_remote_leaf(flat)
    if leaf:
        return leaf
    work = _unwrap_lldp_container(flat)
    for local_intf, node in work.items():
        if not isinstance(node, dict):
            continue
        for nb_key, nb in node.items():
            if not isinstance(nb, dict):
                continue
            items.append(_neighbor_row(str(local_intf), str(nb_key), nb))
    items.sort(
        key=lambda r: (r.get("local_interface") or "", r.get("neighbor_key") or "")
    )
    return items


def _local_interface_from_path_hint(path_hint: str) -> str:
    """Extract ``EthernetN`` from a Connector path hint when rows lack ``local_interface``."""
    parts = (path_hint or "").split("/")
    try:
        idx = parts.index("portStatus")
    except ValueError:
        return ""
    if idx + 1 < len(parts):
        return parts[idx + 1]
    return ""


def _fetch_lldp_snapshot(
    datadict: dict[str, Any],
    device_id: str,
    candidate_paths: tuple[list[Any], ...],
    *,
    _shared_client: Any = None,
) -> tuple[dict[str, Any], str]:
    flat: dict[str, Any] = {}
    path_used = ""
    for p in candidate_paths:
        path_line = _path_for_log(p)
        try:
            if _shared_client is not None:
                snap = _get_path_with_client(_shared_client, device_id, list(p))
            else:
                snap = _get_path(datadict, device_id, list(p))
            n = len(snap) if isinstance(snap, dict) else 0
            preview = list(snap.keys())[:12] if isinstance(snap, dict) and snap else []
            logging.info(
                "lldp connector: device=%s path=%s key_count=%s keys=%s",
                device_id,
                path_line,
                n,
                preview,
            )
            if snap:
                flat = snap
                path_used = path_line
                break
        except Exception as e:
            if _is_expected_probe_not_found(e):
                logging.debug(
                    "lldp connector probe miss: device=%s path=%s (not found)",
                    device_id,
                    path_line,
                )
            else:
                logging.warning(
                    "lldp connector: device=%s path=%s failed: %s",
                    device_id,
                    path_line,
                    e,
                )
    return flat, path_used


def _envelope_from_lldp_snapshot(
    device_id: str,
    flat: dict[str, Any],
    path_used: str,
    *,
    default_local_interface: str = "",
) -> dict[str, Any]:
    warnings: list[str] = []
    items = parse_lldp_flat_to_items(flat)
    if default_local_interface:
        for row in items:
            if not row.get("local_interface"):
                row["local_interface"] = default_local_interface
    elif path_used:
        inferred = _local_interface_from_path_hint(path_used)
        if inferred:
            for row in items:
                if not row.get("local_interface"):
                    row["local_interface"] = inferred
    obj: dict[str, Any] = {"path_hint": path_used, "raw_key_count": len(flat)}
    if flat and not items:
        warnings.append("lldp_data_unparsed")
        obj["next_steps"] = [
            "retry_with_port_name: use a concrete interface (for example Ethernet6)",
            "if_unparsed_persists: use map_cvp_network_topology with batched device_serial_allowlist",
            "merge_topology_batches: dedupe by local_serial+local_port+remote_eth_addr_or_remote_chassis_id",
        ]
    if not items and not flat:
        warnings.append("no_lldp_data_at_known_paths")
    logging.info(
        "lldp result: device=%s path_used=%s items=%s warnings=%s",
        device_id,
        path_used or "(none)",
        len(items),
        warnings,
    )
    cov = "full" if items else ("partial" if flat else "none")
    return tool_envelope(
        device_id=device_id,
        data_source=LLDP_DATA_SOURCE,
        coverage=cov,
        items=items,
        obj=obj,
        warnings=warnings,
    )


def _parse_lldp_remote_leaf(flat: dict[str, Any]) -> list[dict[str, Any]]:
    """Handle a Get that returns only one remoteSystem object (no portStatus wrapper)."""
    return _parse_l2discovery_remote_leaf(flat)


def _legacy_lldp_paths() -> tuple[list[Any], ...]:
    """Trees used before ``l2discovery``; tried only when that tree is absent.

    No leading serial: the query names the device, and a repeated serial makes
    the server return nothing.
    """
    return (
        ["Sysdb", "lldp", "status", "neighborStatus", Wildcard()],
        ["Sysdb", "lldp", "status", "neighborTable", Wildcard()],
        ["Sysdb", "lldp", "status", Wildcard()],
        ["Smash", "lldp", Wildcard()],
    )


def _fetch_lldp_port_tree(
    client: Any, device_id: str, port_name: str = "", remote_neighbor_key: str = ""
) -> dict[str, dict[str, Any]]:
    """Every LLDP neighbor of a device (or one port) in a single request.

    Returns ``{port: {"remoteSystem": {index: attributes}}}``. A port with no
    neighbor is present with no buckets, so an empty dict means the device has
    no such tree, not that it has no neighbors. Nodes are keyed by notification
    path: one neighbor arrives as several notifications, and one port can have
    several neighbors, so a plain merge would mix them.
    """
    port = [
        "Sysdb",
        "l2discovery",
        "lldp",
        "status",
        "local",
        Wildcard(),
        "portStatus",
        port_name or Wildcard(),
    ]
    remote = remote_neighbor_key or Wildcard()
    # The index is a number in the tree; the same digits as text match nothing.
    index_key = int(remote) if remote_neighbor_key.isdecimal() else remote
    queries = [
        create_query([(path, keys)], device_id)
        for path, keys in (
            (port, ["name"]),
            ([*port, "remoteSystem", index_key], []),
            ([*port, "remoteSystemByMsap", remote], []),
        )
    ]
    ports: dict[str, dict[str, Any]] = {}
    for batch in client.get(queries):
        for notif in batch["notifications"]:
            path = [path_key(x) for x in notif.get("path_elements") or []]
            if len(path) < len(port):
                continue
            node = ports.setdefault(path[len(port) - 1], {})
            if len(path) == len(port) + 2:
                bucket, index = path[-2:]
                updates = serialize_cloudvision_data(notif["updates"])
                node.setdefault(bucket, {}).setdefault(index, {}).update(updates)
    for node in ports.values():
        # Both buckets describe the same neighbors; keep one.
        if node.get("remoteSystem"):
            node.pop("remoteSystemByMsap", None)
    return ports


def _get_lldp_neighbors(
    datadict: dict[str, Any],
    device_id: str,
    port_name: str,
    remote_neighbor_key: str,
    client: Any,
) -> dict[str, Any]:
    try:
        ports = _fetch_lldp_port_tree(client, device_id, port_name, remote_neighbor_key)
    except Exception as e:
        if not _is_expected_probe_not_found(e):
            logging.warning("lldp connector: device=%s failed: %s", device_id, e)
            return tool_envelope(
                device_id=device_id,
                data_source=LLDP_DATA_SOURCE,
                coverage="none",
                items=[],
                warnings=[sanitize_warning(LLDP_QUERY_FAILED, log_exc=e)],
            )
        ports = {}
    if ports:
        items = _parse_l2discovery_lldp_tree({"portStatus": ports})
        items.sort(key=lambda r: (r["local_interface"], r["neighbor_key"]))
        with_neighbors = {row["local_interface"] for row in items}
        return tool_envelope(
            device_id=device_id,
            data_source=LLDP_DATA_SOURCE,
            coverage="full",
            items=items,
            obj={
                "ports_read": len(ports),
                "ports_with_neighbors": len(with_neighbors),
            },
            warnings=[] if items else ["no_lldp_neighbors"],
        )
    flat, path_used = _fetch_lldp_snapshot(
        datadict, device_id, _legacy_lldp_paths(), _shared_client=client
    )
    out = _envelope_from_lldp_snapshot(device_id, flat, path_used)
    if port_name:
        out["items"] = [
            row for row in out["items"] if row.get("local_interface") == port_name
        ]
        if not out["items"]:
            out["coverage"] = "none"
    return out


def grpc_get_lldp_neighbors(
    datadict: dict[str, Any],
    device_id: str,
    port_name: str = "",
    remote_neighbor_key: str = "",
    *,
    _shared_client: Any = None,
) -> dict[str, Any]:
    device_id = (device_id or "").strip()
    if not device_id:
        return tool_envelope(
            device_id=None,
            data_source=LLDP_DATA_SOURCE,
            coverage="none",
            items=[],
            warnings=["missing_device_id"],
        )
    cred_miss = cvp_credentials_missing_reasons(datadict)
    if cred_miss:
        return tool_envelope(
            device_id=device_id,
            data_source=LLDP_DATA_SOURCE,
            coverage="none",
            items=[],
            warnings=cred_miss
            + [
                "mcp_server_missing_cloudvision_credentials",
            ],
            obj={
                "hint": "Set CVP (apiserver host:port) and CVPTOKEN on the MCP server "
                "process environment. MCP clients and remote agents cannot inject these; "
                "use --env-file, container env, or systemd Environment=.",
            },
        )
    port_filter = (port_name or "").strip()
    remote_key = (remote_neighbor_key or "").strip()
    if _shared_client is not None:
        return _get_lldp_neighbors(
            datadict, device_id, port_filter, remote_key, _shared_client
        )
    with _make_lldp_client(datadict) as client:
        return _get_lldp_neighbors(datadict, device_id, port_filter, remote_key, client)
