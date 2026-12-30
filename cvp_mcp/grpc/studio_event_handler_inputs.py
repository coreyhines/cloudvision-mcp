"""Compare-and-set event handlers in the EOS Event Handler studio.

Library only. MCP registration lives elsewhere, behind the writes env gate.

``studio-eos-event-handler-pkg`` keeps its whole Inputs tree in one root row at
``path.values []``, so this module offers a bounded operation vocabulary and
delegates load / digest CAS / scoped diff / preview / POST to
:func:`cvp_mcp.grpc.studio_root_cas.run_root_inputs_cas`.

An event handler's action runs as a shell command on the switch. So this writer
is narrower than the studio on purpose:

- the action may only start a script that already lies directly in
  ``/mnt/flash``; free shell text refuses;
- devices are named one by one in the tag query; ``device:*`` and other tags
  refuse;
- only the ``on-boot`` and ``on-logging`` triggers are offered.

Handlers made by hand in the CVP UI keep working and are never rewritten unless
an operation names them.

Ops:

- ``upsert_event_handler`` ``{query, handler}``: replace the handler with the
  same ``handlerName`` in the device set whose ``tags.query`` equals ``query``,
  else append it. The device set is created when there is none.
- ``remove_event_handler`` ``{query, handlerName}``. A device set left without
  handlers is removed too.

Never submits. The human reviews the built workspace in the CVP UI.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from cvp_mcp.grpc.inputs_digest import canonical_json
from cvp_mcp.grpc.studio_root_cas import (
    RootCasConfig,
    digest_malformed,
    run_root_inputs_cas,
)
from cvp_mcp.grpc.studios_write import _INPUTS_SOURCE, _disruptive_hits, _refused
from cvp_mcp.write_access import validate_workspace_id, writes_enabled

TOOL_NAME = "set_cvp_event_handler_inputs"
EVENT_HANDLER_STUDIO_ID = "studio-eos-event-handler-pkg"
MAX_OPERATIONS = 20

_CAS_CONFIG = RootCasConfig(
    tool_name=TOOL_NAME,
    studio_id=EVENT_HANDLER_STUDIO_ID,
    operation="set_event_handler_inputs",
    writable_top_level_keys=("deviceSets",),
    scope_error_code="event_handler_scope_violation",
    scope_error_message="The operations would change inputs outside deviceSets.",
    load_error_message="Could not read the current EOS Event Handler root document.",
    digest_mismatch_message=(
        "The current EOS Event Handler document does not match "
        "expected_inputs_sha256; re-read and retry."
    ),
    packaged_ok=True,
)

_OP_KEYS: dict[str, frozenset[str]] = {
    "upsert_event_handler": frozenset({"op", "query", "handler"}),
    "remove_event_handler": frozenset({"op", "query", "handlerName"}),
}
_HANDLER_REQUIRED = ("handlerName", "triggerType", "actionCommand")
_HANDLER_KEYS = frozenset(
    {
        *_HANDLER_REQUIRED,
        "asynchronous",
        "delay",
        "loggingPollInterval",
        "loggingRegex",
        "timeout",
        "timeoutTerminate",
    }
)
_TRIGGERS = ("on-boot", "on-logging")
_MAX_SECONDS = 3600
_MIN_TIMEOUT = 10  # the studio schema minimum

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_QUERY = re.compile(r"device:[A-Za-z0-9]+( OR device:[A-Za-z0-9]+)*")
# One script directly in /mnt/flash: no arguments, no subfolder, no shell syntax.
_ACTION = re.compile(
    r"(sudo )?(bash|python3) /mnt/flash/[A-Za-z0-9_][A-Za-z0-9._-]{0,127}"
)
_LOG_REGEX = re.compile(r"[!-~]([ -~]{0,198}[!-~])?")


class _Invalid(Exception):
    """One validation failure with the JSON-ish path of the offending value."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message


def _error(code: str, message: str, **details: Any) -> dict[str, Any]:
    return {"code": code, "message": message, "details": details}


# --- operation validation ---------------------------------------------------


def _match(value: Any, pattern: re.Pattern[str], path: str, message: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise _Invalid(path, message)
    return value


def _seconds(value: Any, minimum: int, path: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= _MAX_SECONDS
    ):
        raise _Invalid(path, f"must be an integer from {minimum} to {_MAX_SECONDS}")
    return value


def _flag(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        raise _Invalid(path, "must be true or false")
    return value


def _query(value: Any, path: str) -> str:
    return _match(
        value,
        _QUERY,
        path,
        "must name devices by serial, e.g. 'device:SER1 OR device:SER2'; "
        "wildcards and other tags are refused",
    )


def _handler(raw: Any, path: str) -> dict[str, Any]:
    """Validate one flat handler and return it in the studio's nested shape."""
    if not isinstance(raw, dict):
        raise _Invalid(path, "must be an object")
    for key in raw:
        if key not in _HANDLER_KEYS:
            raise _Invalid(f"{path}.{key}", "is not a supported key")
    for key in _HANDLER_REQUIRED:
        if key not in raw:
            raise _Invalid(f"{path}.{key}", "is required")

    trigger = raw["triggerType"]
    if trigger not in _TRIGGERS:
        raise _Invalid(f"{path}.triggerType", f"must be one of {', '.join(_TRIGGERS)}")
    logging: dict[str, Any] = {}
    if trigger == "on-logging":
        logging["loggingRegex"] = _match(
            raw.get("loggingRegex"),
            _LOG_REGEX,
            f"{path}.loggingRegex",
            "is required for on-logging: 1 to 200 printable ASCII characters, "
            "no space at either end",
        )
        if "loggingPollInterval" in raw:
            logging["loggingPollInterval"] = _seconds(
                raw["loggingPollInterval"], 1, f"{path}.loggingPollInterval"
            )
    else:
        for key in ("loggingRegex", "loggingPollInterval"):
            if key in raw:
                raise _Invalid(f"{path}.{key}", "is only valid with on-logging")

    advanced: dict[str, Any] = {}
    if "timeout" in raw:
        advanced["timeout"] = _seconds(raw["timeout"], _MIN_TIMEOUT, f"{path}.timeout")
    if "timeoutTerminate" in raw:
        advanced["timeoutTerminate"] = _flag(
            raw["timeoutTerminate"], f"{path}.timeoutTerminate"
        )
        if advanced["timeoutTerminate"] and "timeout" not in raw:
            raise _Invalid(f"{path}.timeoutTerminate", "needs a timeout")
    if "asynchronous" in raw:
        advanced["asynchronous"] = _flag(raw["asynchronous"], f"{path}.asynchronous")

    # The key set the CVP UI writes, so that the UI shows the entry normally.
    entry: dict[str, Any] = {
        "handlerName": _match(
            raw["handlerName"],
            _NAME,
            f"{path}.handlerName",
            "must be 1 to 64 letters, digits, '_' or '-'",
        ),
        "triggerType": trigger,
        "actionCommand": _match(
            raw["actionCommand"],
            _ACTION,
            f"{path}.actionCommand",
            "must be '[sudo ]bash|python3 /mnt/flash/<file>' without arguments",
        ),
        "advancedConfig": advanced,
        "onCountersConfig": {},
        "onCustomConditionConfig": {},
        "onIntfConfig": {},
        "onLoggingConfig": logging,
        "triggerOnConfigDisabled": False,
    }
    if "delay" in raw:
        entry["delay"] = _seconds(raw["delay"], 0, f"{path}.delay")
    return entry


def normalize_operations(
    operations: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Validate ``operations``; return ``(ops, error_or_None)``."""
    if not isinstance(operations, list) or not operations:
        return [], _error(
            "event_handler_operations_required",
            "operations must be a non-empty list.",
        )
    if len(operations) > MAX_OPERATIONS:
        return [], _error(
            "event_handler_operations_too_many",
            "Too many operations in one call.",
            max=MAX_OPERATIONS,
        )
    ops: list[dict[str, Any]] = []
    try:
        for index, raw in enumerate(operations):
            path = f"operations[{index}]"
            if not isinstance(raw, dict):
                raise _Invalid(path, "must be an object")
            kind = raw.get("op")
            if not isinstance(kind, str) or kind not in _OP_KEYS:
                raise _Invalid(f"{path}.op", f"must be one of {sorted(_OP_KEYS)}")
            for key in raw:
                if key not in _OP_KEYS[kind]:
                    raise _Invalid(f"{path}.{key}", "is not a supported key")
            op: dict[str, Any] = {
                "op": kind,
                "query": _query(raw.get("query"), f"{path}.query"),
            }
            if kind == "upsert_event_handler":
                op["handler"] = _handler(raw.get("handler"), f"{path}.handler")
            else:
                op["handlerName"] = _match(
                    raw.get("handlerName"),
                    _NAME,
                    f"{path}.handlerName",
                    "must be 1 to 64 letters, digits, '_' or '-'",
                )
            ops.append(op)
    except _Invalid as exc:
        return [], _error(
            "event_handler_operation_invalid",
            f"{exc.path} {exc.message}.",
            path=exc.path,
        )
    return ops, None


# --- apply ------------------------------------------------------------------


def _set_query(device_set: dict[str, Any]) -> Any:
    return (device_set.get("tags") or {}).get("query")


def _set_handlers(device_set: dict[str, Any]) -> list[dict[str, Any]]:
    config = (device_set.get("inputs") or {}).get("config") or {}
    return config.get("eventHandlers") or []


def _shape_ok(document: dict[str, Any]) -> bool:
    """False for a tree this module does not understand; nothing is written then."""
    device_sets = document.get("deviceSets", [])
    if not isinstance(device_sets, list):
        return False
    for item in device_sets:
        if not isinstance(item, dict):
            return False
        tags, inputs = item.get("tags"), item.get("inputs")
        if not isinstance(tags, dict | None) or not isinstance(inputs, dict | None):
            return False
        config = (inputs or {}).get("config")
        if not isinstance(config, dict | None):
            return False
        handlers = (config or {}).get("eventHandlers")
        if not isinstance(handlers, list | None):
            return False
        if not all(isinstance(h, dict) for h in handlers or []):
            return False
    return True


def apply_operations(
    document: dict[str, Any], ops: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    """Apply normalized ``ops`` to a copy: ``(after, summary, error_or_None)``."""
    after = copy.deepcopy(document)
    summary: dict[str, Any] = {
        "added": [],
        "replaced": [],
        "removed": [],
        "warnings": [],
    }
    if not _shape_ok(after):
        return (
            after,
            summary,
            _error(
                "event_handler_document_unexpected",
                "The current studio inputs do not have the expected shape.",
            ),
        )
    device_sets = after.setdefault("deviceSets", [])

    for op in ops:
        query = op["query"]
        matches = [s for s in device_sets if _set_query(s) == query]
        if len(matches) > 1:
            return (
                after,
                summary,
                _error(
                    "event_handler_device_set_ambiguous",
                    "More than one device set has this query; edit it in the CVP UI.",
                    query=query,
                ),
            )
        device_set = matches[0] if matches else None

        name = op.get("handlerName") or op["handler"]["handlerName"]
        handlers = _set_handlers(device_set) if device_set else []
        same = [i for i, h in enumerate(handlers) if h.get("handlerName") == name]
        if len(same) > 1:
            return (
                after,
                summary,
                _error(
                    "event_handler_name_ambiguous",
                    "The device set has this handler name more than once; "
                    "edit it in the CVP UI.",
                    query=query,
                    handlerName=name,
                ),
            )

        if op["op"] == "remove_event_handler":
            kept = [h for h in handlers if h.get("handlerName") != name]
            if device_set is None or not same:
                return (
                    after,
                    summary,
                    _error(
                        "event_handler_not_found",
                        "remove_event_handler names a handler that is not in "
                        "the device set with this query.",
                        query=query,
                        handlerName=name,
                    ),
                )
            if kept:
                device_set["inputs"]["config"]["eventHandlers"] = kept
            else:
                device_sets.remove(device_set)
            summary["removed"].append(f"{query}: {name}")
            continue

        entry = copy.deepcopy(op["handler"])
        label = f"{query}: {name}"
        if device_set is None:
            device_set = {"inputs": {}, "tags": {"query": query}}
            device_sets.append(device_set)
        if not device_set.get("inputs"):
            device_set["inputs"] = {}
        if not device_set["inputs"].get("config"):
            device_set["inputs"]["config"] = {}
        config = device_set["inputs"]["config"]
        handlers = config["eventHandlers"] = _set_handlers(device_set)
        if same:
            handlers[same[0]] = entry
            summary["replaced"].append(label)
        else:
            handlers.append(entry)
            summary["added"].append(label)

    # The template keeps one handler per name and device: the later set wins.
    for name in sorted({op["handler"]["handlerName"] for op in ops if "handler" in op}):
        queries = [
            str(_set_query(s))
            for s in device_sets
            if any(h.get("handlerName") == name for h in _set_handlers(s))
        ]
        if len(queries) > 1:
            summary["warnings"].append(
                f"event handler {name} is in {len(queries)} device sets "
                f"({'; '.join(queries)}); a device in more than one gets only "
                "the last"
            )
    return after, summary, None


# --- entry point ------------------------------------------------------------


def set_cvp_event_handler_inputs(
    datadict: dict[str, Any],
    workspace_id: str,
    expected_inputs_sha256: str,
    operations: list[dict[str, Any]],
    confirm: bool = False,
    *,
    preview_token_value: str | None = None,
) -> dict[str, Any]:
    """Compare-and-set event handlers in the EOS Event Handler studio.

    ``expected_inputs_sha256`` is the ``inputs_sha256`` from
    ``get_cvp_studio_inputs`` for the document the caller read. Dry-run unless
    ``confirm=True`` with the matching ``preview_token``. Never submits.
    """

    def refuse(code: str, message: str, workspace: str | None, **details: Any):
        return _refused(
            TOOL_NAME,
            _INPUTS_SOURCE,
            code,
            message,
            details={"studio_id": EVENT_HANDLER_STUDIO_ID, **details},
            workspace_id=workspace,
        )

    # Same early order as the other root writers: gate, id, digest, ops, lint,
    # then the shared pipeline (which re-checks the first three).
    if not writes_enabled():
        return refuse(
            "writes_disabled",
            "Writes are disabled; set CLOUDVISION_MCP_ALLOW_WRITES=1 and restart.",
            None,
        )
    workspace = (workspace_id or "").strip()
    id_error = validate_workspace_id(workspace)
    if id_error:
        return refuse(
            id_error,
            "Workspace id must be a non-builtin draft id starting with 'ws-mcp-'.",
            workspace or None,
        )
    if digest_malformed(expected_inputs_sha256):
        return refuse(
            "expected_inputs_sha256_required",
            "expected_inputs_sha256 must be the 64-hex inputs_sha256 from "
            "get_cvp_studio_inputs.",
            workspace,
        )
    ops, op_error = normalize_operations(operations)
    if op_error:
        return refuse(
            op_error["code"], op_error["message"], workspace, **op_error["details"]
        )
    lint_hits = _disruptive_hits(canonical_json(ops))
    if lint_hits:
        return refuse(
            "disruptive_content_forbidden",
            "The operations contain EOS-disruptive text.",
            workspace,
            matched=lint_hits,
        )

    return run_root_inputs_cas(
        datadict,
        workspace,
        expected_inputs_sha256,
        config=_CAS_CONFIG,
        operations=ops,
        apply=lambda document: apply_operations(document, ops),
        confirm=confirm,
        preview_token_value=preview_token_value,
    )
