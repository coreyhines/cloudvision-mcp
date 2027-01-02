"""Studios Phase 2.3: compare-and-set MSS Service policy inputs at the root row.

Library only. Registration stays behind the writes env gate in
``cloudvision_mcp.py``. Spec: ``docs/studios-phase2-final-spec.md`` §D.

MSS Service (``studio-mss-service``) keeps its whole input tree in **one**
Inputs Resource row at ``path.values []``. The 2.1 generic writer refuses the
root on purpose, and its description-only allowlist could never express "add a
drop rule". This module is the 2.0 description-CAS shape applied to that root
row, with three differences:

* the edit is a bounded **operation vocabulary** (``upsert`` / ``remove`` /
  ``set_policy_rules`` over ``staticGroups`` / ``services`` / ``rules`` /
  ``policies``) instead of a single leaf;
* the CAS is a **digest** of the whole current document
  (``expected_inputs_sha256``, from ``get_cvp_studio_inputs``) instead of one
  leaf's current value;
* after the ops are applied the structural diff must stay inside the four
  writable collections (``tree_diff_outside_mss_scope``), which is the defence
  against a buggy applier touching ``securityDomains`` or a ``hidden*Mapper``.

Order of checks, everything before the first HTTP request:

1. ``writes_enabled()``, draft workspace id, well-formed digest, operations
   (shape, per-collection entry schema, EOS lint on the ops themselves);
2. workspace GET (pending), studio GET (overlay then mainline; not immutable /
   packaged);
3. root read (overlay else mainline; any truncation fails closed), digest CAS;
4. apply ops to a deep copy, referential integrity, blast-radius refusal,
   diff scope;
5. ``confirm=False`` → preview with a ``preview_token`` bound to the after
   digest; ``confirm=True`` → token check, one POST at ``path.values []``.

Never submits. The human reviews the built workspace in the CVP UI.
"""

from __future__ import annotations

import copy
import ipaddress
from typing import Any

from cvp_mcp.grpc.inputs_digest import canonical_json
from cvp_mcp.grpc.studio_root_cas import RootCasConfig, run_root_inputs_cas
from cvp_mcp.grpc.studios_write import _INPUTS_SOURCE, _disruptive_hits, _refused
from cvp_mcp.write_access import validate_workspace_id, writes_enabled

TOOL_NAME = "set_cvp_mss_policy_inputs"
MSS_STUDIO_ID = "studio-mss-service"

# The only top-level keys an operation may change. Everything else in the root
# document (AGNI groups, security domains, monitor objects, hidden mappers, …)
# is copied through untouched and guarded by the diff scope check.
WRITABLE_COLLECTIONS: tuple[str, ...] = (
    "staticGroups",
    "services",
    "rules",
    "policies",
)

_CAS_CONFIG = RootCasConfig(
    tool_name=TOOL_NAME,
    studio_id=MSS_STUDIO_ID,
    operation="set_mss_policy_inputs",
    writable_top_level_keys=WRITABLE_COLLECTIONS,
    scope_error_code="tree_diff_outside_mss_scope",
    scope_error_message=(
        "The applied operations changed leaves outside the writable MSS collections."
    ),
    load_error_message="Could not read the MSS Service root Inputs document.",
    digest_mismatch_message=(
        "The current MSS Service document does not match expected_inputs_sha256; "
        "re-read and retry."
    ),
)

ANY = "<any>"
MAX_OPERATIONS = 20
# A static group in this tool names hosts. Anything wider than these gets a
# ``mss_group_broad`` warning on the preview (not a refusal: a lab /16 is legal).
_BROAD_PREFIX: dict[int, int] = {4: 24, 6: 64}
_MAX_REPORTED = 10

_OPS: frozenset[str] = frozenset({"upsert", "remove", "set_policy_rules"})
_ACTIONS: frozenset[str] = frozenset({"forward", "drop"})
_PROTOCOLS: frozenset[str] = frozenset({"TCP/UDP", "ICMP"})
_CONFIG_PROTOCOLS: frozenset[str] = frozenset({"tcp", "udp", "icmp"})

# Accepted keys per collection. The 2026-09-02 capture
# (tests/fixtures/inputs_mss_service_root_2026-09-02.json) set the original
# allowlist and still wins over the draft spec wherever they disagreed
# (``monitorName`` is stored on drop rules too, rules carry no ``description``,
# service configurations may omit ``icmpTypes``). A later read of the live MSS
# Service studio showed every rule also stores ``sourcesOperation`` and
# ``destinationsOperation`` (``union`` or ``intersection``). Those keys are
# optional on input; the invented fixture
# tests/fixtures/inputs_mss_service_root_operations_invented.json shows the
# shape and is not a capture.
_GROUP_KEYS = frozenset({"name", "membership"})
_SERVICE_KEYS = frozenset({"name", "protocols", "configurations"})
_SERVICE_CONFIG_KEYS = frozenset(
    {"protocol", "sourceports", "destinationports", "icmpTypes"}
)
_SERVICE_CONFIG_REQUIRED = ("protocol", "sourceports", "destinationports")
_RULE_OPERATIONS = frozenset({"union", "intersection"})
_RULE_OPERATION_FIELDS = (
    ("sourcesOperation", "sources"),
    ("destinationsOperation", "destinations"),
)
_RULE_KEYS = frozenset(
    {
        "name",
        "action",
        "sources",
        "destinations",
        "services",
        "packet",
        "direction",
        "monitorName",
        "sourcesOperation",
        "destinationsOperation",
    }
)
_RULE_REQUIRED = (
    "name",
    "action",
    "sources",
    "destinations",
    "services",
    "packet",
    "direction",
)
_POLICY_KEYS = frozenset({"name", "description", "policyRules"})


class _Invalid(Exception):
    """One validation failure with the JSON-ish path of the offending value."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


# --- small validators -------------------------------------------------------


def _is_any(value: Any) -> bool:
    """The wildcard, spelled exactly. Lookalikes (`` <ANY> ``) are not wildcards."""
    return value == ANY


def _is_any_like(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() == ANY


def _entry_name(item: Any) -> str | None:
    """A plain, non-empty ``name`` or ``None``. Nothing here unwraps wire shapes."""
    if not isinstance(item, dict):
        return None
    name = item.get("name")
    if isinstance(name, str) and name and name == name.strip():
        return name
    return None


def _require_name(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _Invalid(path, "name must be a non-empty string")
    if value != value.strip():
        raise _Invalid(path, "name must not have surrounding whitespace")
    if _is_any_like(value):
        raise _Invalid(path, f"{ANY!r} is a reserved name")
    return value


def _require_keys(
    entry: Any, allowed: frozenset[str], required: tuple[str, ...], path: str
) -> None:
    if not isinstance(entry, dict):
        raise _Invalid(path, "must be an object")
    extra = sorted(set(entry) - allowed)
    if extra:
        raise _Invalid(f"{path}.{extra[0]}", "key not allowed")
    for key in required:
        if key not in entry:
            raise _Invalid(f"{path}.{key}", "required")


def _require_name_list(value: Any, path: str, *, allow_any: bool) -> list[str]:
    """A non-empty list of distinct names. ``<any>`` may only appear alone.

    ``["<any>", "trogdor"]`` means *any* on the wire; accepting it would let a
    rule slip past the blast-radius check by carrying a second element.
    """
    if not isinstance(value, list) or not value:
        raise _Invalid(path, "must be a non-empty list of names")
    out: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise _Invalid(f"{path}[{index}]", "must be a non-empty string")
        if _is_any_like(item) and (not allow_any or not _is_any(item)):
            raise _Invalid(
                f"{path}[{index}]",
                (
                    f"{ANY!r} not allowed here"
                    if not allow_any
                    else f"spell the wildcard exactly {ANY!r}"
                ),
            )
        if item in out:
            raise _Invalid(f"{path}[{index}]", f"duplicate {item!r}")
        out.append(item)
    if len(out) > 1 and any(_is_any(item) for item in out):
        raise _Invalid(path, f"{ANY!r} must be the only element")
    return out


def _validate_ports(value: Any, path: str) -> None:
    """``all``, a single port, ``a-b``, or a comma list of those (1–65535)."""
    if not isinstance(value, str) or not value:
        raise _Invalid(path, "must be 'all', a port, a range a-b, or a comma list")
    if value == "all":
        return
    for token in value.split(","):
        parts = token.split("-")
        if len(parts) not in (1, 2) or not all(p.isdigit() for p in parts):
            raise _Invalid(path, f"bad port token {token!r}")
        numbers = [int(p) for p in parts]
        if any(not 1 <= n <= 65535 for n in numbers) or numbers != sorted(numbers):
            raise _Invalid(path, f"bad port token {token!r}")


def _validate_icmp_types(value: Any, path: str) -> None:
    if not isinstance(value, str) or not value:
        raise _Invalid(path, "must be 'all' or a comma list of 0-255")
    if value == "all":
        return
    for token in value.split(","):
        if not token.isdigit() or not 0 <= int(token) <= 255:
            raise _Invalid(path, f"bad icmp type {token!r}")


def _validate_cidr(
    value: Any, path: str
) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    if not isinstance(value, str) or value != value.strip():
        raise _Invalid(path, "must be a CIDR string without surrounding whitespace")
    try:
        network = ipaddress.ip_network(value, strict=True)
    except ValueError as exc:
        # ``10.0.3.4/8`` is almost always a typo for ``/32``; stored verbatim it
        # would become a 16-million-address group. Refuse rather than widen.
        raise _Invalid(path, f"bad CIDR (host bits must be zero): {exc}") from None
    # ``0.0.0.0/0`` is ``<any>`` under another name and would defeat the
    # blast-radius refusal on drop rules.
    if network.prefixlen == 0:
        raise _Invalid(path, f"prefix length 0 is not allowed; use {ANY!r} in the rule")
    return network


def _validate_members(members: Any, path: str) -> None:
    if not isinstance(members, list) or not members:
        raise _Invalid(path, "must be a non-empty list of CIDRs")
    networks = [
        _validate_cidr(member, f"{path}[{index}]")
        for index, member in enumerate(members)
    ]
    # Two ``/1``s (or any union that collapses to the whole space) are ``/0``
    # spelled differently. Collapse per family and refuse a full cover.
    for version in (4, 6):
        family = [n for n in networks if n.version == version]
        if family and any(
            n.prefixlen == 0 for n in ipaddress.collapse_addresses(family)
        ):
            raise _Invalid(
                path, f"members cover the entire IPv{version} space; use {ANY!r}"
            )


# --- entry schema -----------------------------------------------------------


def _validate_entry(collection: str, entry: Any, path: str) -> None:
    """Shape and type checks for one ``upsert`` entry. Raises :class:`_Invalid`."""
    if collection == "staticGroups":
        _require_keys(entry, _GROUP_KEYS, ("name", "membership"), path)
        _require_name(entry["name"], f"{path}.name")
        membership = entry["membership"]
        _require_keys(
            membership, frozenset({"members"}), ("members",), f"{path}.membership"
        )
        _validate_members(membership["members"], f"{path}.membership.members")
        return

    if collection == "services":
        _require_keys(
            entry, _SERVICE_KEYS, ("name", "protocols", "configurations"), path
        )
        _require_name(entry["name"], f"{path}.name")
        if (
            not isinstance(entry["protocols"], str)
            or entry["protocols"] not in _PROTOCOLS
        ):
            raise _Invalid(f"{path}.protocols", f"must be one of {sorted(_PROTOCOLS)}")
        configurations = entry["configurations"]
        if not isinstance(configurations, list) or not configurations:
            raise _Invalid(f"{path}.configurations", "must be a non-empty list")
        for index, config in enumerate(configurations):
            cpath = f"{path}.configurations[{index}]"
            _require_keys(config, _SERVICE_CONFIG_KEYS, _SERVICE_CONFIG_REQUIRED, cpath)
            if (
                not isinstance(config["protocol"], str)
                or config["protocol"] not in _CONFIG_PROTOCOLS
            ):
                raise _Invalid(
                    f"{cpath}.protocol", f"must be one of {sorted(_CONFIG_PROTOCOLS)}"
                )
            _validate_ports(config["sourceports"], f"{cpath}.sourceports")
            _validate_ports(config["destinationports"], f"{cpath}.destinationports")
            if "icmpTypes" in config:
                _validate_icmp_types(config["icmpTypes"], f"{cpath}.icmpTypes")
        return

    if collection == "rules":
        _require_keys(entry, _RULE_KEYS, _RULE_REQUIRED, path)
        _require_name(entry["name"], f"{path}.name")
        if not isinstance(entry["action"], str) or entry["action"] not in _ACTIONS:
            raise _Invalid(f"{path}.action", f"must be one of {sorted(_ACTIONS)}")
        _require_name_list(entry["sources"], f"{path}.sources", allow_any=True)
        _require_name_list(
            entry["destinations"], f"{path}.destinations", allow_any=True
        )
        _require_name_list(entry["services"], f"{path}.services", allow_any=True)
        if entry["packet"] != "any":
            raise _Invalid(f"{path}.packet", "must be 'any'")
        if not isinstance(entry["direction"], bool):
            raise _Invalid(f"{path}.direction", "must be a boolean")
        if "monitorName" in entry and (
            not isinstance(entry["monitorName"], str)
            or not entry["monitorName"].strip()
        ):
            raise _Invalid(f"{path}.monitorName", "must be a non-empty string")
        allowed_ops = sorted(_RULE_OPERATIONS)
        for field, _side in _RULE_OPERATION_FIELDS:
            if field in entry and (
                not isinstance(entry[field], str)
                or entry[field] not in _RULE_OPERATIONS
            ):
                raise _Invalid(
                    f"{path}.{field}",
                    f"must be one of {allowed_ops}",
                )
        return

    if collection == "policies":
        _require_keys(entry, _POLICY_KEYS, ("name", "policyRules"), path)
        _require_name(entry["name"], f"{path}.name")
        if "description" in entry and not isinstance(
            entry["description"], (str, type(None))
        ):
            raise _Invalid(f"{path}.description", "must be a string or null")
        _validate_policy_rules(entry["policyRules"], f"{path}.policyRules")
        return

    raise _Invalid(f"{path}", "collection not allowed")


def _validate_policy_rules(value: Any, path: str) -> list[str]:
    names = _require_name_list(value, path, allow_any=False)
    if len(set(names)) != len(names):
        raise _Invalid(path, "rule names must be unique")
    return names


# --- operations -------------------------------------------------------------


def _normalize_operations(
    operations: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Structural + schema validation of ``operations`` (no document needed).

    Returns ``(normalized_ops, refusal)`` where ``refusal`` is
    ``{"code", "message", "details"}`` or ``None``.
    """
    if not isinstance(operations, list) or not operations:
        return [], {
            "code": "mss_operations_required",
            "message": "operations must be a non-empty list.",
            "details": {},
        }
    if len(operations) > MAX_OPERATIONS:
        return [], {
            "code": "mss_operations_too_many",
            "message": f"At most {MAX_OPERATIONS} operations per call; this is a hand-edit tool.",
            "details": {"count": len(operations), "max": MAX_OPERATIONS},
        }

    normalized: list[dict[str, Any]] = []
    try:
        for index, raw in enumerate(operations):
            path = f"operations[{index}]"
            if not isinstance(raw, dict):
                raise _Invalid(path, "must be an object")
            op = raw.get("op")
            if not isinstance(op, str) or op not in _OPS:
                raise _Invalid(f"{path}.op", f"must be one of {sorted(_OPS)}")

            if op == "set_policy_rules":
                _require_keys(
                    raw,
                    frozenset({"op", "policy", "policy_rules"}),
                    ("policy", "policy_rules"),
                    path,
                )
                policy = _require_name(raw["policy"], f"{path}.policy")
                rules = _validate_policy_rules(
                    raw["policy_rules"], f"{path}.policy_rules"
                )
                normalized.append({"op": op, "policy": policy, "policy_rules": rules})
                continue

            collection = raw.get("collection")
            if (
                not isinstance(collection, str)
                or collection not in WRITABLE_COLLECTIONS
            ):
                return [], {
                    "code": "mss_collection_not_allowed",
                    "message": f"collection must be one of {list(WRITABLE_COLLECTIONS)}.",
                    "details": {"path": f"{path}.collection", "collection": collection},
                }

            if op == "remove":
                _require_keys(
                    raw, frozenset({"op", "collection", "name"}), ("name",), path
                )
                if collection == "policies":
                    raise _Invalid(
                        path,
                        "policies cannot be removed here (hiddenPolicyIdMapper is out of scope)",
                    )
                name = _require_name(raw["name"], f"{path}.name")
                normalized.append({"op": op, "collection": collection, "name": name})
                continue

            _require_keys(
                raw, frozenset({"op", "collection", "entry"}), ("entry",), path
            )
            entry = raw["entry"]
            _validate_entry(collection, entry, f"{path}.entry")
            normalized.append(
                {"op": op, "collection": collection, "entry": copy.deepcopy(entry)}
            )
    except _Invalid as exc:
        return [], {
            "code": "mss_operation_invalid",
            "message": "An operation failed validation.",
            "details": {"path": exc.path, "reason": exc.message},
        }
    except TypeError as exc:  # backstop: a refusal, never a generic client_error
        return [], {
            "code": "mss_operation_invalid",
            "message": "An operation failed validation.",
            "details": {
                "path": "operations",
                "reason": f"unexpected value type: {exc}",
            },
        }
    return normalized, None


def _entries(document: dict[str, Any], collection: str) -> list[dict[str, Any]]:
    """The collection list. Shape was validated by :func:`_validate_document_shape`."""
    return document[collection]


def _names(document: dict[str, Any], collection: str) -> list[str]:
    return [
        name
        for name in (_entry_name(item) for item in document.get(collection) or [])
        if name is not None
    ]


_RULE_LIST_FIELDS = ("sources", "destinations", "services")


def _validate_document_shape(document: dict[str, Any]) -> dict[str, Any] | None:
    """Refuse a wire document this tool cannot reason about.

    The operations are validated against a schema; the document CVP returns is
    not, and it is re-posted whole. A collection that is not a list, an entry
    without a plain string ``name``, duplicate names, or a rule whose
    ``sources`` is a string would either be silently rewritten or slip past
    the blast-radius and reference checks. Returns refusal details or ``None``.
    """

    def bad(path: str, reason: str) -> dict[str, Any]:
        return {
            "code": "mss_document_malformed",
            "message": "The current MSS Service document has a shape this tool refuses to rewrite.",
            "details": {"path": path, "reason": reason},
        }

    for collection in (*WRITABLE_COLLECTIONS, "acceptedGroups", "monitorObjects"):
        writable = collection in WRITABLE_COLLECTIONS
        if collection not in document:
            if writable:
                return bad(f"$.{collection}", "missing")
            continue
        entries = document[collection]
        if not isinstance(entries, list):
            return bad(f"$.{collection}", "not a list")
        seen: set[str] = set()
        for index, entry in enumerate(entries):
            path = f"$.{collection}[{index}]"
            name = _entry_name(entry)
            if name is None:
                return bad(
                    f"{path}.name", "entry is not an object with a plain non-empty name"
                )
            if name in seen:
                return bad(f"{path}.name", f"duplicate name {name!r}")
            seen.add(name)
            if collection == "rules":
                for field in _RULE_LIST_FIELDS:
                    value = entry.get(field)
                    if not isinstance(value, list) or not all(
                        isinstance(v, str) for v in value
                    ):
                        return bad(f"{path}.{field}", "must be a list of strings")
                monitor = entry.get("monitorName")
                if monitor is not None and not isinstance(monitor, str):
                    return bad(f"{path}.monitorName", "must be a string or absent")
                if not isinstance(entry.get("action"), str):
                    return bad(f"{path}.action", "must be a string")
                for field, _side in _RULE_OPERATION_FIELDS:
                    value = entry.get(field)
                    if value is not None and not isinstance(value, str):
                        return bad(f"{path}.{field}", "must be a string or absent")
            if collection == "policies":
                value = entry.get("policyRules")
                if not isinstance(value, list) or not all(
                    isinstance(v, str) for v in value
                ):
                    return bad(f"{path}.policyRules", "must be a list of strings")
    return None


def _apply_operations(
    document: dict[str, Any], operations: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, list[str]], dict[str, Any] | None]:
    """Apply validated ops to a deep copy. Returns ``(after, summary, refusal)``."""
    after = copy.deepcopy(document)
    summary: dict[str, list[str]] = {
        "added": [],
        "replaced": [],
        "removed": [],
        "warnings": [],
    }
    accepted_names = set(_names(after, "acceptedGroups"))
    monitor_names = set(_names(after, "monitorObjects"))

    for index, op in enumerate(operations):
        document_uses_operations = _document_uses_rule_operations(after)
        path = f"operations[{index}]"
        kind = op["op"]

        if kind == "set_policy_rules":
            policies = _entries(after, "policies")
            for policy in policies:
                if _entry_name(policy) == op["policy"]:
                    policy["policyRules"] = list(op["policy_rules"])
                    summary["replaced"].append(f"policies:{op['policy']}")
                    break
            else:
                return (
                    after,
                    summary,
                    {
                        "code": "mss_entry_not_found",
                        "message": "set_policy_rules names a policy that does not exist.",
                        "details": {"path": f"{path}.policy", "policy": op["policy"]},
                    },
                )
            continue

        collection = op["collection"]
        entries = _entries(after, collection)

        if kind == "remove":
            before = len(entries)
            entries[:] = [e for e in entries if _entry_name(e) != op["name"]]
            if len(entries) == before:
                return (
                    after,
                    summary,
                    {
                        "code": "mss_entry_not_found",
                        "message": "remove names an entry that does not exist.",
                        "details": {
                            "path": f"{path}.name",
                            "collection": collection,
                            "name": op["name"],
                        },
                    },
                )
            summary["removed"].append(f"{collection}:{op['name']}")
            continue

        entry = op["entry"]
        name = entry["name"]
        if collection == "rules" and entry.get("monitorName") is not None:
            if entry["monitorName"] not in monitor_names:
                return (
                    after,
                    summary,
                    {
                        "code": "mss_operation_invalid",
                        "message": "monitorName must name an existing monitor object.",
                        "details": {
                            "path": f"{path}.entry.monitorName",
                            "reason": "unknown monitor object",
                            "monitorName": entry["monitorName"],
                        },
                    },
                )
        if collection == "staticGroups" and name in accepted_names:
            return (
                after,
                summary,
                {
                    "code": "mss_operation_invalid",
                    "message": "A static group may not share a name with an AGNI accepted group.",
                    "details": {
                        "path": f"{path}.entry.name",
                        "reason": "collides with acceptedGroups",
                        "name": name,
                    },
                },
            )
        label = f"{collection}:{name}"
        for position, existing in enumerate(entries):
            if _entry_name(existing) == name:
                # Merge, do not replace: keys the op does not name (an optional
                # ``description``, a stored rule operation, or a field CVP adds
                # later) survive the edit.
                entries[position] = {**existing, **copy.deepcopy(entry)}
                if collection == "rules":
                    fill_error = _complete_rule_operations(
                        entries[position],
                        entry,
                        document_uses_operations,
                        f"{path}.entry",
                        summary["warnings"],
                    )
                    if fill_error:
                        return after, summary, fill_error
                if label not in summary["added"] and label not in summary["replaced"]:
                    summary["replaced"].append(label)
                break
        else:
            if collection == "policies":
                return (
                    after,
                    summary,
                    {
                        "code": "mss_entry_not_found",
                        "message": "New policies cannot be created here (hiddenPolicyIdMapper is out of scope); upsert an existing policy or use set_policy_rules.",
                        "details": {"path": f"{path}.entry.name", "policy": name},
                    },
                )
            written = copy.deepcopy(entry)
            if collection == "rules":
                fill_error = _complete_rule_operations(
                    written,
                    entry,
                    document_uses_operations,
                    f"{path}.entry",
                    summary["warnings"],
                )
                if fill_error:
                    return after, summary, fill_error
            entries.append(written)
            summary["added"].append(label)

    return after, summary, None


def _document_uses_rule_operations(document: dict[str, Any]) -> bool:
    """True when stored rules carry an operation key, or there are no rules yet."""
    rules = document.get("rules") or []
    if not rules:
        return True
    for rule in rules:
        if isinstance(rule, dict) and any(
            rule.get(field) is not None for field, _side in _RULE_OPERATION_FIELDS
        ):
            return True
    return False


def _complete_rule_operations(
    rule: dict[str, Any],
    entry: dict[str, Any],
    document_uses_operations: bool,
    path: str,
    warnings: list[str],
) -> dict[str, Any] | None:
    """Keep stored operations; fill ``intersection`` only when it is unambiguous.

    A document whose rules already store the keys needs them on every rule the
    studio will build. One group (or ``<any>``) is the same under union and
    intersection, so a missing value becomes ``intersection``. Several groups
    are not guessed: union matches more sources than intersection.
    """
    require = document_uses_operations or any(
        field in entry for field, _side in _RULE_OPERATION_FIELDS
    )
    if not require:
        return None
    allowed = sorted(_RULE_OPERATIONS)
    for field, side in _RULE_OPERATION_FIELDS:
        if rule.get(field) is not None:
            continue
        groups = rule.get(side) or []
        if isinstance(groups, list) and len(groups) > 1:
            return {
                "code": "mss_operation_invalid",
                "message": (
                    f"{field} is required when {side} names several groups; "
                    f"must be one of {allowed}."
                ),
                "details": {
                    "path": f"{path}.{field}",
                    "reason": (
                        f"required when {side} has several groups; "
                        f"must be one of {allowed}"
                    ),
                },
            }
        rule[field] = "intersection"
        warnings.append(
            f"mss_rule_operation_filled:{rule['name']}:{field}:intersection"
        )
    return None


def _intersected_mapper_covers(document: dict[str, Any], groups: list[str]) -> bool:
    mapper = document.get("hiddenIntersectedGroupsMapper")
    if not isinstance(mapper, list):
        return False
    # The studio template looks the sorted group list up in this key.
    wanted = sorted(groups)
    return any(
        isinstance(item, dict) and item.get("intersectedGroups") == wanted
        for item in mapper
    )


# --- result checks ----------------------------------------------------------


def _field_is_any(rule: dict[str, Any], field: str) -> bool:
    """``<any>`` anywhere in the list means any; a second element does not narrow it."""
    value = rule.get(field)
    return isinstance(value, list) and any(_is_any(item) for item in value)


def _rule_is_all_any(rule: dict[str, Any]) -> bool:
    return all(_field_is_any(rule, f) for f in ("sources", "destinations", "services"))


def _endpoints_any(rule: dict[str, Any]) -> bool:
    return all(_field_is_any(rule, f) for f in ("sources", "destinations"))


def _check_result(
    after: dict[str, Any], touched: set[str]
) -> tuple[dict[str, Any] | None, list[str]]:
    """Referential integrity, blast radius and advisory warnings on the result.

    ``touched`` holds ``<collection>:<name>`` for entries this call added or
    replaced. Refusals that judge an entry's *content* (fabric-wide drop, empty
    policy, wide group) are scoped to touched entries, so state the UI left
    behind cannot brick every unrelated edit — the same pre-existing oddity is
    surfaced as a warning instead. Referential integrity looks at everything:
    a ``remove`` that dangles a reference must refuse regardless.
    """
    groups = set(_names(after, "staticGroups")) | set(_names(after, "acceptedGroups"))
    services = set(_names(after, "services"))
    rules = {name: rule for rule in after["rules"] if (name := _entry_name(rule))}
    unresolved: list[dict[str, str]] = []
    for rule_name, rule in rules.items():
        for field, universe in (
            ("sources", groups),
            ("destinations", groups),
            ("services", services),
        ):
            for ref in rule[field]:
                if not _is_any(ref) and ref not in universe:
                    unresolved.append(
                        {
                            "referrer": f"rules:{rule_name}",
                            "field": field,
                            "missing": ref,
                        }
                    )
    for policy in after["policies"]:
        policy_name = _entry_name(policy)
        policy_rules = policy["policyRules"]
        if not policy_rules and f"policies:{policy_name}" in touched:
            return {
                "code": "mss_operation_invalid",
                "message": "A policy must keep at least one rule.",
                "details": {
                    "path": f"policies:{policy_name}.policyRules",
                    "reason": "empty",
                },
            }, []
        for ref in policy_rules:
            if ref not in rules:
                unresolved.append(
                    {
                        "referrer": f"policies:{policy_name}",
                        "field": "policyRules",
                        "missing": ref,
                    }
                )
    if unresolved:
        return {
            "code": "mss_reference_unresolved",
            "message": "The result document references names that do not exist.",
            "details": {
                "unresolved": unresolved[:_MAX_REPORTED],
                "count": len(unresolved),
            },
        }, []

    warnings: list[str] = []
    for rule_name, rule in rules.items():
        if rule["action"] == "drop" and _rule_is_all_any(rule):
            if f"rules:{rule_name}" in touched:
                return {
                    "code": "mss_rule_too_broad",
                    "message": "A drop rule with <any> sources, destinations and services drops the fabric at ingress.",
                    "details": {"rule": rule_name},
                }, []
            warnings.append(f"mss_rule_too_broad_existing:{rule_name}")
    for group in after["staticGroups"]:
        group_name = _entry_name(group)
        if f"staticGroups:{group_name}" not in touched:
            continue
        for member in (group.get("membership") or {}).get("members") or []:
            try:
                network = ipaddress.ip_network(member, strict=False)
            except ValueError:
                continue
            if network.prefixlen < _BROAD_PREFIX[network.version]:
                warnings.append(f"mss_group_broad:{group_name}:{member}")
                break
    for rule_name, rule in rules.items():
        if (
            f"rules:{rule_name}" in touched
            and rule["action"] == "drop"
            and _endpoints_any(rule)
        ):
            warnings.append(f"mss_rule_broad:{rule_name}")
        if f"rules:{rule_name}" not in touched:
            continue
        for field, side in _RULE_OPERATION_FIELDS:
            groups = rule.get(side) or []
            if (
                rule.get(field) == "intersection"
                and isinstance(groups, list)
                and len(groups) > 1
                and not _intersected_mapper_covers(after, groups)
            ):
                warnings.append(
                    f"mss_rule_intersection_mapper_missing:{rule_name}:{field}"
                )
    for policy in after["policies"]:
        ordered = [rules[n] for n in policy["policyRules"] if n in rules]
        for position, rule in enumerate(ordered):
            if rule["action"] == "forward" and _rule_is_all_any(rule):
                if any(later["action"] == "drop" for later in ordered[position + 1 :]):
                    warnings.append(
                        f"mss_rule_shadowed:{_entry_name(policy)}:{rule['name']}"
                    )
    return None, warnings


def _digest_error(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return True
    return any(ch not in "0123456789abcdef" for ch in value)


# --- tool -------------------------------------------------------------------


def set_cvp_mss_policy_inputs(
    datadict: dict[str, Any],
    workspace_id: str,
    expected_inputs_sha256: str,
    operations: list[dict[str, Any]],
    confirm: bool = False,
    *,
    preview_token_value: str | None = None,
) -> dict[str, Any]:
    """Compare-and-set MSS Service groups / services / rules / policy order.

    ``expected_inputs_sha256`` is the ``inputs_sha256`` reported by
    ``get_cvp_studio_inputs`` for the document the caller read. Dry-run unless
    ``confirm=True`` with the matching ``preview_token``. Never submits.
    """
    tool = TOOL_NAME
    if not writes_enabled():
        return _refused(
            tool,
            _INPUTS_SOURCE,
            "writes_disabled",
            "Writes are disabled; set CLOUDVISION_MCP_ALLOW_WRITES=1 and restart.",
        )

    workspace = (workspace_id or "").strip()
    id_error = validate_workspace_id(workspace)
    if id_error:
        return _refused(
            tool,
            _INPUTS_SOURCE,
            id_error,
            "Workspace id must be a non-builtin draft id starting with 'ws-mcp-'.",
            details={"studio_id": MSS_STUDIO_ID},
            workspace_id=workspace or None,
        )

    if _digest_error(expected_inputs_sha256):
        return _refused(
            tool,
            _INPUTS_SOURCE,
            "expected_inputs_sha256_required",
            "expected_inputs_sha256 must be the 64-hex inputs_sha256 from get_cvp_studio_inputs.",
            details={"studio_id": MSS_STUDIO_ID},
            workspace_id=workspace,
        )

    ops, op_error = _normalize_operations(operations)
    if op_error:
        return _refused(
            tool,
            _INPUTS_SOURCE,
            op_error["code"],
            op_error["message"],
            details={"studio_id": MSS_STUDIO_ID, **op_error["details"]},
            workspace_id=workspace,
        )

    # The ops are the only source of new text in the document, so they are
    # what the EOS lint reads. Linting the after-document and subtracting the
    # before-document's hits would mask a new ``shutdown`` whenever any
    # pre-existing string already matched (review F-C1).
    lint_hits = _disruptive_hits(canonical_json(ops))
    if lint_hits:
        return _refused(
            tool,
            _INPUTS_SOURCE,
            "disruptive_content_forbidden",
            "The operations contain EOS-disruptive text.",
            details={"matched": lint_hits},
            workspace_id=workspace,
        )

    operations_to_apply = ops

    def apply(
        document: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
        shape_error = _validate_document_shape(document)
        if shape_error:
            return document, {}, shape_error
        after, entry_summary, apply_error = _apply_operations(
            document, operations_to_apply
        )
        if apply_error:
            return after, entry_summary, apply_error
        touched = set(entry_summary["added"]) | set(entry_summary["replaced"])
        result_error, result_warnings = _check_result(after, touched)
        if result_error:
            return after, entry_summary, result_error
        fill_warnings = list(entry_summary.get("warnings") or [])
        return (
            after,
            {**entry_summary, "warnings": [*fill_warnings, *result_warnings]},
            None,
        )

    return run_root_inputs_cas(
        datadict,
        workspace,
        expected_inputs_sha256,
        config=_CAS_CONFIG,
        operations=ops,
        apply=apply,
        confirm=confirm,
        preview_token_value=preview_token_value,
    )
