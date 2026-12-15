"""Interface, VLAN, and L3 addressing via CloudVision Connector (device dataset)."""

from __future__ import annotations

import logging
import re
from typing import Any

from cloudvision.Connector.codec import Wildcard
from cloudvision.Connector.grpc_client import GRPCClient

from cvp_mcp.env import normalize_api_token
from cvp_mcp.errors import sanitize_warning
from cvp_mcp.grpc.connector import (
    get_device_path_keyed,
)
from cvp_mcp.grpc.envelope import tool_envelope
from cvp_mcp.grpc.sysdb_parse import (
    eos_name,
    merge_intfcfg_and_status,
    parse_switchport_vlan_rows,
    parse_vlan_database,
)


def render_path(path: list[Any]) -> list[str]:
    """Render path elements for display, wildcards as ``*``.

    ``str(Wildcard())`` leaks a repr like
    ``<cloudvision.Connector.codec.custom_types.Wildcard object at 0x...>``.
    """
    return ["*" if isinstance(p, Wildcard) else str(p) for p in path]


def vlan_database_paths(device_id: str) -> tuple[list[Any], ...]:
    """Candidate paths for the VLAN database.

    ``Sysdb/bridging/vlan`` has a single child, ``status``, so wildcarding
    there produced one row with vlan_id "status" instead of the VLAN ids.
    The ids live under ``vlan/status/vlanStatus``.
    """
    return (
        # config first: it carries configuredName and adminState. The status
        # tree has only a numeric name, which surfaced as name == vlan_id.
        [device_id, "Sysdb", "bridging", "config", "vlanConfig", Wildcard()],
        [device_id, "Sysdb", "bridging", "vlan", "status", "vlanStatus", Wildcard()],
        [device_id, "Sysdb", "bridging", "status", "vlan", Wildcard()],
    )


def _cvp_addr(datadict: dict[str, Any]) -> str:
    cvp = (datadict.get("cvp") or "").strip()
    if cvp and ":" not in cvp:
        cvp = f"{cvp}:443"
    return cvp


def _connector_device_config(
    datadict: dict[str, Any], device_id: str
) -> dict[str, Any]:
    token = normalize_api_token(datadict.get("cvtoken"))
    path_base = [
        device_id,
        "Sysdb",
        "interface",
        "config",
        "eth",
        "phy",
        "slice",
        Wildcard(),
        "intfConfig",
        Wildcard(),
    ]
    path_status = [
        device_id,
        "Sysdb",
        "interface",
        "status",
        "eth",
        "phy",
        "slice",
        Wildcard(),
        "intfStatus",
        Wildcard(),
    ]
    with GRPCClient(grpcAddr=_cvp_addr(datadict), tokenValue=token) as client:
        # Keyed by notification path: a plain merge collapses all interfaces
        # onto one, yielding attribute names where interface names belong.
        cfg_map = get_device_path_keyed(client, device_id, path_base[1:])
        st_map = get_device_path_keyed(client, device_id, path_status[1:])
    return {"intfConfig": cfg_map, "intfStatus": st_map}


def _connector_device_config_with_client(
    client: Any, datadict: dict[str, Any], device_id: str
) -> dict[str, Any]:
    """Like _connector_device_config but uses an existing GRPCClient."""
    path_base = [
        device_id,
        "Sysdb",
        "interface",
        "config",
        "eth",
        "phy",
        "slice",
        Wildcard(),
        "intfConfig",
        Wildcard(),
    ]
    path_status = [
        device_id,
        "Sysdb",
        "interface",
        "status",
        "eth",
        "phy",
        "slice",
        Wildcard(),
        "intfStatus",
        Wildcard(),
    ]
    # Keyed by notification path: a plain merge collapses all interfaces onto
    # one, yielding attribute names where interface names belong.
    cfg_map = get_device_path_keyed(client, device_id, path_base[1:])
    st_map = get_device_path_keyed(client, device_id, path_status[1:])
    return {"intfConfig": cfg_map, "intfStatus": st_map}


def grpc_get_interfaces(datadict: dict[str, Any], device_id: str) -> dict[str, Any]:
    warnings: list[str] = []
    device_id = (device_id or "").strip()
    if not device_id:
        return tool_envelope(
            device_id=None,
            data_source="connector:device:Sysdb/interface",
            coverage="none",
            items=[],
            warnings=["missing_device_id"],
        )
    try:
        blob = _connector_device_config(datadict, device_id)
        items = merge_intfcfg_and_status(blob["intfConfig"], blob["intfStatus"])
        items.sort(key=lambda r: r["interface_name"])
        cov = "full" if items else "partial"
        if not items:
            warnings.append("no_interface_data_returned")
        return tool_envelope(
            device_id=device_id,
            data_source="connector:device:Sysdb/interface",
            coverage=cov,
            items=items,
            warnings=warnings,
        )
    except Exception as e:
        logging.error("get_interfaces: %s", e)
        return tool_envelope(
            device_id=device_id,
            data_source="connector:device:Sysdb/interface",
            coverage="none",
            items=[],
            warnings=[sanitize_warning("interfaces_failed", log_exc=e)],
        )


def grpc_get_vlans(datadict: dict[str, Any], device_id: str) -> dict[str, Any]:
    """VLANs + switchport membership from Sysdb bridging paths."""
    warnings: list[str] = []
    device_id = (device_id or "").strip()
    if not device_id:
        return tool_envelope(
            device_id=None,
            data_source="connector:device:Sysdb/bridging",
            coverage="none",
            items=[],
            warnings=["missing_device_id"],
        )
    token = normalize_api_token(datadict.get("cvtoken"))
    rows: list[dict[str, Any]] = []
    try:
        with GRPCClient(grpcAddr=_cvp_addr(datadict), tokenValue=token) as client:
            # Port membership is decoration for the VLAN list. A failure here must
            # not abort the primary VLAN-database query below, so read it in its
            # own try and only warn.
            sw_path = [
                device_id,
                "Sysdb",
                "bridging",
                "switchIntfConfig",
                "switchIntfConfig",
                Wildcard(),
            ]
            try:
                sw_raw = get_device_path_keyed(client, device_id, sw_path[1:])
                if not isinstance(sw_raw, dict):
                    sw_raw = {}
                member_rows = parse_switchport_vlan_rows(sw_raw)
                for m in member_rows:
                    m["device_id"] = device_id
                rows.extend(member_rows)
            except Exception as e:
                logging.debug("switchport membership read: %s", e)
                warnings.append("switchport_membership_failed")

            # Candidate paths are ordered alternatives, not a cumulative sweep.
            # A miss on path N then a hit on N+1 is full coverage for this device;
            # only report path failures when no candidate returned rows.
            path_failures: list[str] = []
            for vlan_path in vlan_database_paths(device_id):
                try:
                    vraw = get_device_path_keyed(client, device_id, vlan_path[1:])
                    if isinstance(vraw, dict) and vraw:
                        vrows = parse_vlan_database(vraw)
                        for v in vrows:
                            v["device_id"] = device_id
                            v["_path_hint"] = "/".join(render_path(vlan_path))
                        rows.extend(vrows)
                        path_failures.clear()
                        break
                except Exception as e:
                    logging.debug("vlan path %s: %s", vlan_path, e)
                    path_failures.append(
                        f"vlan_path_failed:{'/'.join(render_path(vlan_path))}"
                    )
            warnings.extend(path_failures)
    except Exception as e:
        logging.error("get_vlans: %s", e)
        warnings.append(sanitize_warning("vlans_failed", log_exc=e))

    cov = "partial" if warnings or not rows else "full"
    if not rows:
        warnings.append("no_vlan_data_returned")
    return tool_envelope(
        device_id=device_id,
        data_source="connector:device:Sysdb/bridging",
        coverage=cov,
        items=rows,
        warnings=warnings,
    )


def ip_interface_paths(device_id: str) -> tuple[list[Any], ...]:
    """Candidate paths for L3 addressing.

    Sysdb/ip/config has a single child, ipIntfConfig, keyed by interface.
    The older addr/ and ifAddr/ paths do not exist on this platform.
    """
    return (
        [device_id, "Sysdb", "ip", "config", "ipIntfConfig", Wildcard()],
        [device_id, "Sysdb", "ip", "config", "addr", Wildcard()],
        [device_id, "Sysdb", "ip", "config", "ifAddr", Wildcard()],
    )


# The config tree writes these when no static address is set. Reporting them
# verbatim made a DHCP interface look like it held a default route.
_UNSET_ADDRS = frozenset({"0.0.0.0/0", "::/0", "0.0.0.0", "::"})


def _configured_addr(value: Any) -> str:
    """Return a configured address, treating unset placeholders as absent."""
    if not isinstance(value, str):
        return ""
    addr = value.strip()
    return "" if addr in _UNSET_ADDRS else addr


def _address_family(addr: str) -> str:
    if not addr:
        return ""
    if ":" in addr:
        return "ipv6"
    return "ipv4" if "." in addr else ""


def _parse_ip_intf_config(raw: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """Rows from ipIntfConfig, which is already keyed by interface name.

    Returns ``(rows, dropped)`` where ``dropped`` counts interface keys whose
    node was not a dict, so a caller can warn that some interfaces were skipped.
    """
    out: list[dict[str, Any]] = []
    dropped = 0
    for iface, node in raw.items():
        if not isinstance(node, dict):
            dropped += 1
            continue
        addr = _configured_addr(node.get("addrWithMask"))
        out.append(
            {
                "interface": str(iface),
                "address_family": _address_family(addr),
                "address": addr,
                "virtual_address": _configured_addr(node.get("virtualAddrWithMask")),
                "primary": bool(addr),
                "origin": eos_name(node.get("addrSource")) or "",
            }
        )
    out.sort(key=lambda r: r["interface"])
    return out, dropped


def _parse_ip_addrs_from_map(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Best-effort extract interface -> addresses from nested Sysdb ip maps."""
    out: list[dict[str, Any]] = []
    if not isinstance(raw, dict):
        return out

    def walk(prefix: str, node: Any, depth: int) -> None:
        if depth > 12:
            return
        if not isinstance(node, dict):
            return
        if "address" in node or "prefix" in node or "ipAddr" in str(node.keys()):
            iface = prefix or "unknown"
            addr = node.get("address") or node.get("prefix") or node.get("ipAddr")
            primary = node.get("primary")
            origin = node.get("originType") or node.get("addrType")
            out.append(
                {
                    "interface": iface,
                    "address_family": "unknown",
                    "address": str(addr) if addr is not None else "",
                    "primary": bool(primary) if primary is not None else False,
                    "origin": str(origin) if origin else "",
                    "raw": {k: node[k] for k in list(node.keys())[:15]},
                }
            )
            return
        for k, v in node.items():
            if k in ("Name", "name", "value"):
                continue
            next_prefix = f"{prefix}/{k}" if prefix else str(k)
            walk(next_prefix, v, depth + 1)

    walk("", raw, 0)
    return out


def grpc_get_ip_interfaces(datadict: dict[str, Any], device_id: str) -> dict[str, Any]:
    warnings: list[str] = []
    device_id = (device_id or "").strip()
    if not device_id:
        return tool_envelope(
            device_id=None,
            data_source="connector:device:Sysdb/ip",
            coverage="none",
            items=[],
            warnings=["missing_device_id"],
        )
    token = normalize_api_token(datadict.get("cvtoken"))
    items: list[dict[str, Any]] = []
    try:
        with GRPCClient(grpcAddr=_cvp_addr(datadict), tokenValue=token) as client:
            path_failures: list[str] = []
            for ip_path in ip_interface_paths(device_id):
                try:
                    raw = get_device_path_keyed(client, device_id, ip_path[1:])
                    if isinstance(raw, dict) and raw:
                        if "ipIntfConfig" in ip_path:
                            found, dropped = _parse_ip_intf_config(raw)
                        else:
                            found, dropped = _parse_ip_addrs_from_map(raw), 0
                        for f in found:
                            f["device_id"] = device_id
                            f["_path_hint"] = "/".join(render_path(ip_path))
                        items.extend(found)
                        if dropped:
                            warnings.append(f"ip_interface_rows_skipped:{dropped}")
                        path_failures.clear()
                        break
                except Exception as e:
                    logging.debug("ip path %s: %s", ip_path, e)
                    path_failures.append(
                        f"ip_path_failed:{'/'.join(render_path(ip_path))}"
                    )
            warnings.extend(path_failures)
    except Exception as e:
        logging.error("get_ip_interfaces: %s", e)
        warnings.append(sanitize_warning("ip_interfaces_failed", log_exc=e))

    cov = "partial" if warnings or not items else "full"
    if not items:
        warnings.append("no_ip_interface_data_returned")
    return tool_envelope(
        device_id=device_id,
        data_source="connector:device:Sysdb/ip",
        coverage=cov,
        items=items,
        warnings=warnings,
    )


def _is_physical_switch_port_name(name: str) -> bool:
    n = (name or "").strip()
    return bool(
        re.match(
            r"^(Ethernet|Et|Management|Ma|Port-Channel|Po)\d+([/.]\d+)*$",
            n,
            re.I,
        )
    )


def _interface_row_reports_oper_up(row: dict[str, Any]) -> bool:
    """True when Sysdb oper status indicates the interface has link / is forwarding."""
    oper = (row.get("oper_status") or "").strip()
    if not oper:
        return False
    low = oper.lower()
    if any(
        x in low
        for x in (
            "intfoperdown",
            "lowerlayerdown",
            "notpresent",
        )
    ):
        return False
    if "operup" in low:
        return True
    if low in ("linkup", "connected", "up"):
        return True
    return False


def _natural_port_name_key(name: str) -> tuple[Any, ...]:
    parts = re.split(r"(\d+)", name)
    key: list[Any] = []
    for p in parts:
        if p.isdigit():
            key.append(int(p))
        else:
            key.append(p.lower())
    return tuple(key)


def grpc_list_oper_up_physical_ports_for_lldp(
    datadict: dict[str, Any],
    device_id: str,
    *,
    _shared_client: Any = None,
) -> tuple[list[str], list[str]]:
    """
    Short names of physical ports (Ethernet*, Management*) with oper-up status.

    Used to avoid probing every ``Ethernet1..N`` for LLDP when Connector returns
    interface Sysdb. Returns ``([], warnings)`` on failure or when no rows qualify.
    Pass ``_shared_client`` to reuse an existing GRPCClient instead of opening a new one.
    """
    warnings: list[str] = []
    device_id = (device_id or "").strip()
    if not device_id:
        return [], ["missing_device_id"]
    try:
        if _shared_client is not None:
            blob = _connector_device_config_with_client(
                _shared_client, datadict, device_id
            )
        else:
            blob = _connector_device_config(datadict, device_id)
        items = merge_intfcfg_and_status(blob["intfConfig"], blob["intfStatus"])
        out: list[str] = []
        for row in items:
            name = str(row.get("interface_name") or "")
            if not _is_physical_switch_port_name(name):
                continue
            if not _interface_row_reports_oper_up(row):
                continue
            out.append(name)
        out.sort(key=_natural_port_name_key)
        if not out:
            warnings.append("no_oper_up_physical_ports_from_interface_sysdb")
        return out, warnings
    except Exception as e:
        logging.warning("oper_up_ports_for_lldp %s: %s", device_id, e)
        return [], [f"interface_port_list_failed:{e}"]
