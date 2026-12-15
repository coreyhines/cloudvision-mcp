"""Port-channel membership via CloudVision Connector (device dataset).

Two Sysdb paths, neither of which carries configuration text, so this works
with a service account that is not allowed to read running configs:

- ``Sysdb/lag/input/config/cli/phyIntf/<Ethernet>`` -- configured membership.
  The ``lag`` field is a path pointer whose last element is the Port-Channel
  name; ``mode`` is the LACP mode (active/passive/on).
- ``Sysdb/lag/input/interface/lag/intfStatus/<Port-Channel>/member`` -- live
  (bundled) members; the update keys are the member port names.

Together they answer the question EndpointLocation leaves open: a MAC is
learned on ``Port-Channel8`` -- which physical port is that?
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

from cloudvision.Connector.codec import Wildcard
from cloudvision.Connector.grpc_client import GRPCClient

from cvp_mcp.env import normalize_api_token
from cvp_mcp.errors import sanitize_warning
from cvp_mcp.grpc.connector import get_device_path_keyed
from cvp_mcp.grpc.envelope import tool_envelope

DATA_SOURCE = "connector:device:Sysdb/lag"
_PO_RE = re.compile(r"(Port-Channel\d+)")


def _cvp_addr(datadict: dict[str, Any]) -> str:
    cvp = (datadict.get("cvp") or "").strip()
    if cvp and ":" not in cvp:
        cvp = f"{cvp}:443"
    return cvp


def _key_name(key: Any) -> str:
    """Render a Sysdb key as text; keyed values may arrive as ``{"value": x}``."""
    if isinstance(key, Mapping) and len(key) == 1 and "value" in key:
        return str(key["value"])
    return str(key)


def port_channel_name(ptr: Any) -> str | None:
    """Port-Channel name from a Sysdb path pointer.

    The Connector decodes pointers as ``codec.Path`` (keys in ``_keys``,
    ``repr`` is the key list); tests and REST responses hand us plain lists
    or ``{"ptr": [...]}`` dicts. Accept all of them.
    """
    if ptr is None:
        return None
    keys = getattr(ptr, "_keys", None)
    if keys is None and isinstance(ptr, Mapping):
        keys = ptr.get("ptr")
    if keys is None and isinstance(ptr, (list, tuple)):
        keys = ptr
    if keys:
        last = _key_name(keys[-1])
        return last if _PO_RE.fullmatch(last) else None
    m = _PO_RE.search(str(ptr))
    return m.group(1) if m else None


def _enum_name(value: Any) -> str | None:
    """LACP mode from an enum dict or string; drop the EOS ``lacpMode`` prefix."""
    if isinstance(value, Mapping):
        value = value.get("Name") or value.get("name")
    if value is None:
        return None
    name = str(value)
    if name.startswith("lacpMode"):
        name = name[len("lacpMode") :].lower() or name
    return name


def _natural_key(name: str) -> tuple[Any, ...]:
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", name))


def normalize_port_channel(value: str | None) -> str | None:
    """Accept ``Port-Channel8``, ``Po8``, ``port-channel8``, or ``8``."""
    wanted = (value or "").strip()
    if not wanted:
        return None
    m = re.fullmatch(r"(?i)(?:port-?channel|po)?\s*(\d+)", wanted)
    if m:
        # ``int`` drops leading zeros: Sysdb names are ``Port-Channel8``.
        return f"Port-Channel{int(m.group(1))}"
    return wanted


def parse_lag_membership(
    phy_cfg: Mapping[str, Any], live_members: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Rows per Port-Channel from the configured and live membership maps.

    ``phy_cfg`` is ``{<Ethernet>: {"lag": <ptr>, "mode": <enum>, ...}}``;
    ``live_members`` is ``{<Port-Channel>: {<Ethernet>: ...}}``.
    """
    rows: dict[str, dict[str, Any]] = {}

    def row(po: str) -> dict[str, Any]:
        return rows.setdefault(
            po,
            {
                "port_channel": po,
                "configured_members": [],
                "active_members": [],
                "lacp_mode": None,
            },
        )

    modes: dict[str, set[str]] = {}
    for port, attrs in phy_cfg.items():
        if not isinstance(attrs, Mapping):
            continue
        po = port_channel_name(attrs.get("lag"))
        if not po:
            continue
        r = row(po)
        r["configured_members"].append(_key_name(port))
        mode = _enum_name(attrs.get("mode"))
        if mode:
            modes.setdefault(po, set()).add(mode)
    # Members that disagree on LACP mode are reported as ``mixed`` rather than
    # keeping whichever port happened to be iterated first.
    for po, seen in modes.items():
        rows[po]["lacp_mode"] = seen.pop() if len(seen) == 1 else "mixed"

    for po, members in live_members.items():
        po_name = port_channel_name([po]) or str(po)
        if not _PO_RE.fullmatch(po_name):
            continue
        r = row(po_name)
        if isinstance(members, Mapping):
            r["active_members"].extend(_key_name(m) for m in members)

    out = []
    for po in sorted(rows, key=_natural_key):
        r = rows[po]
        r["configured_members"].sort(key=_natural_key)
        r["active_members"] = sorted(set(r["active_members"]), key=_natural_key)
        out.append(r)
    return out


def _connector_lag_maps(
    datadict: dict[str, Any], device_id: str
) -> tuple[dict, dict, list[str]]:
    """Return ``(phy_cfg, live_members, live_warnings)``."""
    token = normalize_api_token(datadict.get("cvtoken"))
    cfg_path = ["Sysdb", "lag", "input", "config", "cli", "phyIntf", Wildcard()]
    live_path = [
        "Sysdb",
        "lag",
        "input",
        "interface",
        "lag",
        "intfStatus",
        Wildcard(),
        "member",
    ]
    live_warnings: list[str] = []
    with GRPCClient(grpcAddr=_cvp_addr(datadict), tokenValue=token) as client:
        phy_cfg = get_device_path_keyed(client, device_id, cfg_path)
        try:
            # Every notification ends in the literal ``member``; key by the
            # Port-Channel element so siblings do not collapse onto one entry.
            live = get_device_path_keyed(client, device_id, live_path, key_index=-2)
        except Exception as e:
            logging.error("get_lag_members live %s: %s", device_id, e)
            live = {}
            live_warnings.append(
                sanitize_warning("live_member_status_unavailable", log_exc=e)
            )
    # An empty live map after a successful read means no members are bundled
    # right now — that is not unavailability. Only the exception path above
    # sets live_member_status_unavailable.
    if live and not phy_cfg:
        # Bundled members exist, so configured membership must too: an empty
        # config map means that path was unreadable, not that nothing is set.
        live_warnings.append("configured_membership_unavailable")
    return phy_cfg, live, live_warnings


def grpc_get_lag_members(
    datadict: dict[str, Any], device_id: str, port_channel: str | None = None
) -> dict[str, Any]:
    """Port-Channel -> member ports for one device, optionally one Port-Channel."""
    device_id = (device_id or "").strip()
    wanted = normalize_port_channel(port_channel)
    if not device_id:
        return tool_envelope(
            device_id=None,
            data_source=DATA_SOURCE,
            coverage="none",
            items=[],
            warnings=["missing_device_id"],
        )
    try:
        phy_cfg, live, warnings = _connector_lag_maps(datadict, device_id)
        items = parse_lag_membership(phy_cfg, live)
        if wanted:
            items = [r for r in items if r["port_channel"] == wanted]
            if not items:
                warnings.append("port_channel_not_found")
        if not items and "port_channel_not_found" not in warnings:
            warnings.append("no_lag_data_returned")
        partial_codes = {
            "live_member_status_unavailable",
            "configured_membership_unavailable",
        }
        if items and any(w in partial_codes for w in warnings):
            coverage = "partial"
        elif items:
            coverage = "full"
        else:
            coverage = "none"
        return tool_envelope(
            device_id=device_id,
            data_source=DATA_SOURCE,
            coverage=coverage,
            items=items,
            obj={"port_channel_filter": wanted},
            warnings=warnings,
        )
    except Exception as e:  # noqa: BLE001 - members return an envelope, never raise
        logging.error("get_lag_members %s: %s", device_id, e)
        return tool_envelope(
            device_id=device_id,
            data_source=DATA_SOURCE,
            coverage="none",
            items=[],
            warnings=[sanitize_warning("lag_members_failed", log_exc=e)],
        )
