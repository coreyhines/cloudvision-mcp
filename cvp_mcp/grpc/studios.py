"""Phase 1 Studios / workspace / designed-config Resource API + compliance reads."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any
from urllib.parse import quote, urlencode

from cvp_mcp.errors import sanitize_warning
from cvp_mcp.grpc.config import (
    _cvp_https_base,
    _inventory_lookup_device,
    _run_async_in_sync_context,
)
from cvp_mcp.grpc.config_async_flow import (
    _extract_config_from_response,
    extract_designed_sources,
    get_config_payload,
    now_ns,
    studio_keys_from_sources,
)
from cvp_mcp.grpc.envelope import tool_envelope
from cvp_mcp.grpc.inputs_digest import inputs_sha256
from cvp_mcp.grpc.uri_fetch import (
    get_json_with_bearer,
    get_ndjson_all_values_with_bearer,
    workspace_filter,
)

_MAINLINE_WORKSPACE_ID = ""
# Unfiltered, Studio/all on this CVaaS tenant is 86 MB (2026-12-29), nearly all
# of it workspace copies. Mainline alone is 3.5 MB, so always filter.
_NDJSON_MAX_BYTES = 96_000_000
_TEMPLATE_BODY_WARN_BYTES = 100_000
# An /all stream with either of these markers lost rows: truncated against the
# byte cap, or a line that would not parse. Same markers the 2.x write paths
# refuse on (studio_tags._INCOMPLETE_WARNINGS, _load_root_inputs); a Phase 1
# list reader must not answer coverage="full" on a stream it knows is partial.
_INCOMPLETE_STREAM_MARKERS: tuple[str, ...] = (
    "truncated_to_",
    "ndjson_skip_invalid_line",
)


def _stream_incomplete(warnings: list[str]) -> bool:
    """True when any warning shows the /all stream was not fully read."""
    return any(
        marker in str(warning)
        for warning in warnings
        for marker in _INCOMPLETE_STREAM_MARKERS
    )


def _token_base(datadict: dict[str, Any]) -> tuple[str, str, list[str]]:
    warnings: list[str] = []
    token = (datadict.get("cvtoken") or "").strip()
    base = _cvp_https_base(str(datadict.get("cvp") or ""))
    if not token:
        warnings.append("missing_token")
    if not base:
        warnings.append("missing_cvp")
    return token, base, warnings


def _as_str(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        inner = value.get("value")
        if isinstance(inner, str):
            return inner
    return ""


def _unwrap_resource_message(obj: Any) -> dict[str, Any] | None:
    """Normalize keyed Resource API JSON to a message with ``value``."""
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("value"), dict):
        return obj
    result = obj.get("result")
    if isinstance(result, dict) and isinstance(result.get("value"), dict):
        return result
    return None


def _studio_key_fields(value: dict[str, Any]) -> tuple[str, str]:
    key = value.get("key")
    if isinstance(key, dict):
        return (
            _as_str(key.get("studioId") or key.get("studio_id")),
            _as_str(key.get("workspaceId") or key.get("workspace_id")),
        )
    return "", ""


def _template_type(value: dict[str, Any]) -> str | None:
    tmpl = value.get("template")
    if isinstance(tmpl, dict):
        t = tmpl.get("type") or tmpl.get("templateType") or tmpl.get("template_type")
        return _as_str(t) or None
    if isinstance(tmpl, str) and tmpl.strip():
        return "string"
    return None


def _mako_source(template: Any) -> str:
    if isinstance(template, str):
        return template
    if isinstance(template, dict):
        for k in ("body", "source", "value", "template", "mako"):
            v = template.get(k)
            if isinstance(v, str):
                return v
            if isinstance(v, dict):
                inner = v.get("value")
                if isinstance(inner, str):
                    return inner
    return ""


def _input_schema_field_names(schema: Any) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            name = obj.get("name") or obj.get("id")
            if isinstance(name, str) and name and name not in seen:
                seen.add(name)
                names.append(name)
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(schema)
    return names


def _summarize_studio(value: dict[str, Any]) -> dict[str, Any]:
    studio_id, workspace_id = _studio_key_fields(value)
    return {
        "studio_id": studio_id,
        "workspace_id": workspace_id,
        "display_name": _as_str(value.get("displayName") or value.get("display_name")),
        "description": _as_str(value.get("description")),
        "created_by": _as_str(value.get("createdBy") or value.get("created_by")),
        "last_modified_at": _as_str(
            value.get("lastModifiedAt") or value.get("last_modified_at")
        ),
        "template_type": _template_type(value),
        "immutable": value.get("immutable"),
        "from_package": value.get("fromPackage") or value.get("from_package"),
        "in_use": value.get("inUse") or value.get("in_use"),
    }


def _in_scope(
    values: list[dict[str, Any]] | None, workspace_id: str | None
) -> list[dict[str, Any]]:
    """Drop rows the server filter should not have returned."""
    wanted = {_MAINLINE_WORKSPACE_ID, workspace_id or _MAINLINE_WORKSPACE_ID}
    return [v for v in values or [] if _studio_key_fields(v)[1] in wanted]


def get_cvp_studios(
    datadict: dict[str, Any], workspace_id: str | None = None
) -> dict[str, Any]:
    """List mainline studios, plus one workspace's own copies (no template bodies)."""
    token, base, warnings = _token_base(datadict)
    if "missing_token" in warnings or "missing_cvp" in warnings:
        return tool_envelope(
            data_source="resource_api:studio.v1",
            coverage="none",
            items=[],
            warnings=warnings,
        )
    uri = f"{base}/api/resources/studio/v1/Studio/all"
    values, err, nd_warns = get_ndjson_all_values_with_bearer(
        uri,
        token,
        cafile=datadict.get("cert"),
        cvp_endpoint=str(datadict.get("cvp") or ""),
        max_bytes=_NDJSON_MAX_BYTES,
        partial_eq_filter=workspace_filter(workspace_id),
    )
    warnings.extend(nd_warns)
    if err:
        warnings.append(err)
        return tool_envelope(
            data_source="resource_api:studio.v1",
            coverage="none",
            items=[],
            warnings=warnings,
        )
    items = [_summarize_studio(v) for v in _in_scope(values, workspace_id)]
    coverage = "full" if items else "none"
    if items and _stream_incomplete(warnings):
        # Rows the stream lost are gone; the list is not "everything".
        coverage = "partial"
    return tool_envelope(
        data_source="resource_api:studio.v1",
        coverage=coverage,
        items=items,
        warnings=warnings,
    )


def get_cvp_studio(
    datadict: dict[str, Any],
    studio_id: str,
    workspace_id: str | None = None,
    *,
    body: bool = False,
) -> dict[str, Any]:
    """Keyed Studio GET (mainline workspace_id defaults to \"\")."""
    warnings: list[str] = []
    sid = (studio_id or "").strip()
    wid = _MAINLINE_WORKSPACE_ID if workspace_id is None else str(workspace_id)
    if not sid:
        return tool_envelope(
            data_source="resource_api:studio.v1",
            coverage="none",
            obj={},
            warnings=["missing_studio_id"],
        )
    token, base, cred_warns = _token_base(datadict)
    warnings.extend(cred_warns)
    if cred_warns:
        return tool_envelope(
            data_source="resource_api:studio.v1",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    # Empty workspaceId must remain in the query string as key.workspaceId=
    q = urlencode({"key.studioId": sid, "key.workspaceId": wid})
    uri = f"{base}/api/resources/studio/v1/Studio?{q}"
    obj, err = get_json_with_bearer(
        uri,
        token,
        cafile=datadict.get("cert"),
        cvp_endpoint=str(datadict.get("cvp") or ""),
        max_bytes=_NDJSON_MAX_BYTES,
    )
    if err:
        warnings.append(err)
        return tool_envelope(
            data_source="resource_api:studio.v1",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    msg = _unwrap_resource_message(obj)
    value = msg.get("value") if msg else None
    if not isinstance(value, dict):
        warnings.append("missing_value")
        return tool_envelope(
            data_source="resource_api:studio.v1",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    summary = _summarize_studio(value)
    schema = value.get("inputSchema") or value.get("input_schema")
    summary["input_schema_fields"] = _input_schema_field_names(schema)
    mako = _mako_source(value.get("template"))
    raw_bytes = mako.encode("utf-8")
    summary["template_bytes"] = len(raw_bytes)
    summary["template_sha256"] = (
        hashlib.sha256(raw_bytes).hexdigest() if raw_bytes else None
    )
    if body:
        summary["template"] = value.get("template")
        if len(raw_bytes) > _TEMPLATE_BODY_WARN_BYTES:
            warnings.append(f"template_body_large:{len(raw_bytes)}")
    return tool_envelope(
        data_source="resource_api:studio.v1",
        coverage="full",
        obj=summary,
        warnings=warnings,
    )


def _parse_inputs_field(raw: Any) -> Any:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw
    return raw


def get_cvp_studio_inputs(
    datadict: dict[str, Any],
    studio_id: str,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Current studio inputs from Inputs/all, one studio in one workspace."""
    warnings: list[str] = []
    sid = (studio_id or "").strip()
    wid = _MAINLINE_WORKSPACE_ID if workspace_id is None else str(workspace_id)
    if not sid:
        return tool_envelope(
            data_source="resource_api:studio.v1.inputs",
            coverage="none",
            items=[],
            warnings=["missing_studio_id"],
        )
    token, base, cred_warns = _token_base(datadict)
    warnings.extend(cred_warns)
    if cred_warns:
        return tool_envelope(
            data_source="resource_api:studio.v1.inputs",
            coverage="none",
            items=[],
            warnings=warnings,
        )
    uri = f"{base}/api/resources/studio/v1/Inputs/all"
    values, err, nd_warns = get_ndjson_all_values_with_bearer(
        uri,
        token,
        cafile=datadict.get("cert"),
        cvp_endpoint=str(datadict.get("cvp") or ""),
        max_bytes=_NDJSON_MAX_BYTES,
        partial_eq_filter=workspace_filter(wid, sid),
    )
    warnings.extend(nd_warns)
    if err == "empty_response":
        # The server sends an empty body when this studio has no inputs.
        values, err = [], None
        warnings.append("no_studio_inputs")
    if err:
        warnings.append(err)
        return tool_envelope(
            data_source="resource_api:studio.v1.inputs",
            coverage="none",
            items=[],
            warnings=warnings,
        )
    items: list[dict[str, Any]] = []
    for value in values or []:
        key = value.get("key") if isinstance(value.get("key"), dict) else {}
        row_sid = _as_str(key.get("studioId") or key.get("studio_id"))
        row_wid = _as_str(key.get("workspaceId") or key.get("workspace_id"))
        if row_sid != sid or row_wid != wid:
            continue
        path = key.get("path") if isinstance(key.get("path"), dict) else {}
        path_values = path.get("values")
        if path_values is None:
            path_values = []
        elif not isinstance(path_values, list):
            path_values = [path_values]
        parsed_inputs = _parse_inputs_field(value.get("inputs"))
        items.append(
            {
                "studio_id": row_sid,
                "workspace_id": row_wid,
                "path_values": path_values,
                "inputs": parsed_inputs,
                # CAS token for the 2.3 MSS root write; ``None`` when the row
                # did not parse (the write side refuses that row anyway).
                "inputs_sha256": inputs_sha256(parsed_inputs),
            }
        )
    if items:
        # A digest taken from a truncated/skipped stream would never match the
        # whole document, and a row the client filter dropped is unknown; the
        # coverage marker says the items are a fragment.
        coverage = "partial" if _stream_incomplete(warnings) else "full"
    else:
        coverage = "none"
    return tool_envelope(
        data_source="resource_api:studio.v1.inputs",
        coverage=coverage,
        items=items,
        warnings=warnings,
    )


def _walk_string_hits(
    obj: Any,
    pattern: str,
    *,
    path: str = "$",
    under_template: bool = False,
    under_input_schema: bool = False,
    include_input_schema: bool,
    hits: list[dict[str, Any]],
    max_hits: int,
) -> None:
    if len(hits) >= max_hits:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if len(hits) >= max_hits:
                return
            child_path = f"{path}.{k}"
            next_under_template = under_template or k in (
                "template",
                "body",
                "source",
                "mako",
            )
            next_under_schema = under_input_schema or k in (
                "inputSchema",
                "input_schema",
            )
            if next_under_schema and not include_input_schema:
                continue
            if isinstance(v, str):
                if pattern in v:
                    snippet = v if len(v) <= 200 else v[:200] + "…"
                    hits.append(
                        {
                            "json_path": child_path,
                            "snippet": snippet,
                            "in_template": bool(
                                next_under_template and not next_under_schema
                            ),
                        }
                    )
            else:
                _walk_string_hits(
                    v,
                    pattern,
                    path=child_path,
                    under_template=next_under_template,
                    under_input_schema=next_under_schema,
                    include_input_schema=include_input_schema,
                    hits=hits,
                    max_hits=max_hits,
                )
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            if len(hits) >= max_hits:
                return
            _walk_string_hits(
                item,
                pattern,
                path=f"{path}[{i}]",
                under_template=under_template,
                under_input_schema=under_input_schema,
                include_input_schema=include_input_schema,
                hits=hits,
                max_hits=max_hits,
            )


def search_cvp_studio_templates(
    datadict: dict[str, Any],
    pattern: str,
    *,
    include_input_schema: bool = True,
    max_hits: int = 100,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Substring search over Studio/all parsed values (not StudioConfig/all).

    Searches mainline, plus one workspace's own copies when given.
    """
    warnings: list[str] = []
    pat = pattern or ""
    if not pat:
        return tool_envelope(
            data_source="resource_api:studio.v1",
            coverage="none",
            items=[],
            warnings=["missing_pattern"],
        )
    if max_hits < 1:
        max_hits = 1
    token, base, cred_warns = _token_base(datadict)
    warnings.extend(cred_warns)
    if cred_warns:
        return tool_envelope(
            data_source="resource_api:studio.v1",
            coverage="none",
            items=[],
            warnings=warnings,
        )
    uri = f"{base}/api/resources/studio/v1/Studio/all"
    values, err, nd_warns = get_ndjson_all_values_with_bearer(
        uri,
        token,
        cafile=datadict.get("cert"),
        cvp_endpoint=str(datadict.get("cvp") or ""),
        max_bytes=_NDJSON_MAX_BYTES,
        partial_eq_filter=workspace_filter(workspace_id),
    )
    warnings.extend(nd_warns)
    if err:
        warnings.append(err)
        return tool_envelope(
            data_source="resource_api:studio.v1",
            coverage="none",
            items=[],
            warnings=warnings,
        )
    items: list[dict[str, Any]] = []
    for value in _in_scope(values, workspace_id):
        if len(items) >= max_hits:
            warnings.append("max_hits_reached")
            break
        local: list[dict[str, Any]] = []
        _walk_string_hits(
            value,
            pat,
            include_input_schema=include_input_schema,
            hits=local,
            max_hits=max_hits - len(items),
        )
        if not local:
            continue
        studio_id, workspace_id = _studio_key_fields(value)
        display = _as_str(value.get("displayName") or value.get("display_name"))
        for hit in local:
            items.append(
                {
                    "studio_id": studio_id,
                    "workspace_id": workspace_id,
                    "display_name": display,
                    **hit,
                }
            )
            if len(items) >= max_hits:
                break
    items_present = bool(items)
    return tool_envelope(
        data_source="resource_api:studio.v1",
        coverage=(
            "full"
            if items_present and not _stream_incomplete(warnings)
            else "partial" if items_present else "none"
        ),
        items=items,
        warnings=warnings,
    )


def _summarize_workspace(value: dict[str, Any]) -> dict[str, Any]:
    key = value.get("key") if isinstance(value.get("key"), dict) else {}
    wid = _as_str(key.get("workspaceId") or key.get("workspace_id"))
    cc = value.get("ccIds") or value.get("cc_ids") or {}
    responses = value.get("responses")
    response_ids: list[str] = []
    if isinstance(responses, dict):
        vals = responses.get("values")
        if isinstance(vals, dict):
            response_ids = list(vals.keys())
    return {
        "workspace_id": wid,
        "display_name": _as_str(value.get("displayName") or value.get("display_name")),
        "state": _as_str(value.get("state")),
        "cc_ids": cc,
        "last_build_id": _as_str(
            value.get("lastBuildId") or value.get("last_build_id")
        ),
        "response_ids": response_ids,
        "last_modified_at": _as_str(
            value.get("lastModifiedAt") or value.get("last_modified_at")
        ),
    }


WORKSPACE_STATES = ("pending", "submitted", "abandoned", "conflicts", "rolled_back")


def get_cvp_workspaces(
    datadict: dict[str, Any], state: str | None = "pending"
) -> dict[str, Any]:
    """Workspaces in one state, open ones by default.

    There is no way to ask for every state at once: a tenant keeps thousands
    of finished workspaces, and that read is not filtered on the server.
    """
    wanted = (state or "pending").strip().lower()
    if wanted not in WORKSPACE_STATES:
        return tool_envelope(
            data_source="resource_api:workspace.v1",
            coverage="none",
            items=[],
            warnings=["invalid_state"],
            obj={"valid_states": [*WORKSPACE_STATES]},
        )
    state_name = f"WORKSPACE_STATE_{wanted.upper()}"
    token, base, warnings = _token_base(datadict)
    if warnings:
        return tool_envelope(
            data_source="resource_api:workspace.v1",
            coverage="none",
            items=[],
            warnings=warnings,
        )
    uri = f"{base}/api/resources/workspace/v1/Workspace/all"
    values, err, nd_warns = get_ndjson_all_values_with_bearer(
        uri,
        token,
        cafile=datadict.get("cert"),
        cvp_endpoint=str(datadict.get("cvp") or ""),
        max_bytes=_NDJSON_MAX_BYTES,
        partial_eq_filter=[{"state": state_name}],
    )
    warnings.extend(nd_warns)
    if err == "empty_response":
        # The server sends an empty body when no workspace is in this state.
        values, err = [], None
    if err:
        warnings.append(err)
        return tool_envelope(
            data_source="resource_api:workspace.v1",
            coverage="none",
            items=[],
            warnings=warnings,
        )
    items = [_summarize_workspace(v) for v in (values or [])]
    items = [item for item in items if item["state"] == state_name]
    # A clean read that finds nothing in one state is an answer, not a failure.
    coverage = "full"
    if _stream_incomplete(warnings):
        coverage = "partial" if items else "none"
    return tool_envelope(
        data_source="resource_api:workspace.v1",
        coverage=coverage,
        items=items,
        warnings=warnings,
        obj={"state": wanted},
    )


def get_cvp_workspace(datadict: dict[str, Any], workspace_id: str) -> dict[str, Any]:
    warnings: list[str] = []
    wid = (workspace_id or "").strip()
    if not wid:
        return tool_envelope(
            data_source="resource_api:workspace.v1",
            coverage="none",
            obj={},
            warnings=["missing_workspace_id"],
        )
    token, base, cred_warns = _token_base(datadict)
    warnings.extend(cred_warns)
    if cred_warns:
        return tool_envelope(
            data_source="resource_api:workspace.v1",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    uri = (
        f"{base}/api/resources/workspace/v1/Workspace?"
        f"key.workspaceId={quote(wid, safe='')}"
    )
    obj, err = get_json_with_bearer(
        uri,
        token,
        cafile=datadict.get("cert"),
        cvp_endpoint=str(datadict.get("cvp") or ""),
    )
    if err:
        warnings.append(err)
        return tool_envelope(
            data_source="resource_api:workspace.v1",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    msg = _unwrap_resource_message(obj)
    value = msg.get("value") if msg else None
    if not isinstance(value, dict):
        warnings.append("missing_value")
        return tool_envelope(
            data_source="resource_api:workspace.v1",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    summary = _summarize_workspace(value)
    summary["responses"] = value.get("responses")
    summary["needs_build"] = value.get("needsBuild") or value.get("needs_build")
    summary["needs_rebase"] = value.get("needsRebase") or value.get("needs_rebase")
    return tool_envelope(
        data_source="resource_api:workspace.v1",
        coverage="full",
        obj=summary,
        warnings=warnings,
    )


# Failed-build error payload caps. Device details can quote generated CLI.
MAX_BUILD_ERROR_DEVICES = 25
MAX_BUILD_ERROR_MESSAGES = 10
MAX_BUILD_ERROR_MESSAGE_CHARS = 240
_FAILED_BUILD_STATE = "BUILD_STATE_FAIL"
# Error text can quote configuration. Everything after a word that introduces a
# secret is dropped up to the end of the line, quoted or not. When the word ends
# the line, the next line goes too. The words also count inside names such as
# admin_password or apiKey; the short ones only as a part of their own.
_SECRET_WORDS = re.compile(
    r"(\b[\w-]*(?:secret|password|passwd|passphrase|community|token|bearer"
    r"|authorization|credential)[\w-]*"
    r"|\b(?:[\w-]*[_-])?(?:key|md5|sha512|auth|priv|psk)(?:[_-][\w-]*)?\b"
    r"|\b(?i:api|private|secret|shared|access)key\b)"
    r"(?:[ \t]*\r?\n)?[^\r\n]+",
    re.IGNORECASE,
)
_PEM_BLOCK = re.compile(r"-----BEGIN .*?(?:-----END [^\r\n]*|\Z)", re.DOTALL)
_CRYPT_HASH = re.compile(r"\$\d\w?\$\S+")
_URL_LOGIN = re.compile(r"(?<=://)[^/\s@]+@|[^/\s@:]+:[^/\s@]+@")
_REDACTED = "[redacted]"


def _map_values(container: Any) -> dict[str, Any]:
    if not isinstance(container, dict):
        return {}
    values = container.get("values")
    return values if isinstance(values, dict) else {}


def _list_values(container: Any) -> list[Any]:
    if isinstance(container, list):
        return container
    if isinstance(container, dict):
        values = container.get("values")
        if isinstance(values, list):
            return values
    return []


def _redact_secrets(message: str) -> str:
    message = _PEM_BLOCK.sub(_REDACTED, message)
    message = _SECRET_WORDS.sub(rf"\1 {_REDACTED}", message)
    message = _CRYPT_HASH.sub(_REDACTED, message)
    return _URL_LOGIN.sub(f"{_REDACTED}@", message)


def _clip_error_message(message: str) -> tuple[str, bool]:
    cleaned = _redact_secrets(message)
    if len(cleaned) <= MAX_BUILD_ERROR_MESSAGE_CHARS:
        return cleaned, False
    return cleaned[:MAX_BUILD_ERROR_MESSAGE_CHARS], True


def _error_row(stage: str, studio: str | None, message: str) -> dict[str, Any] | None:
    text = (message or "").strip()
    if not text:
        return None
    clipped, truncated = _clip_error_message(text)
    row: dict[str, Any] = {
        "stage": stage,
        "studio": studio,
        "message": clipped,
    }
    if truncated:
        row["message_truncated"] = True
    return row


def _input_error_messages(errors: Any) -> list[str]:
    out: list[str] = []
    for item in _list_values(errors):
        if isinstance(item, str):
            out.append(item)
            continue
        if isinstance(item, dict):
            out.append(_as_str(item.get("message")))
    return out


def _collect_detail_errors(row: dict[str, Any]) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []

    def _add(
        stage: str,
        studio: str | None,
        message: str,
        **where: Any,
    ) -> None:
        item = _error_row(stage, studio, message)
        if item is not None:
            item.update({k: v for k, v in where.items() if v not in (None, "")})
            errors.append(item)

    input_stage = "BUILD_STAGE_INPUT_VALIDATION"
    input_results = row.get("inputValidationResults") or row.get(
        "input_validation_results"
    )
    for studio, result in _map_values(input_results).items():
        if not isinstance(result, dict):
            continue
        studio_id = str(studio) if studio else None
        for message in _input_error_messages(
            result.get("inputSchemaErrors") or result.get("input_schema_errors")
        ):
            _add(input_stage, studio_id, message)
        for message in _input_error_messages(
            result.get("inputValueErrors") or result.get("input_value_errors")
        ):
            _add(input_stage, studio_id, message)
        for message in _input_error_messages(
            result.get("otherErrors") or result.get("other_errors")
        ):
            _add(input_stage, studio_id, message)
        hierarchy = result.get("hierarchyErrors") or result.get("hierarchy_errors")
        for item in _list_values(hierarchy):
            if isinstance(item, dict):
                _add(input_stage, studio_id, _as_str(item.get("message")))

    configlet_stage = "BUILD_STAGE_CONFIGLET_BUILD"
    configlet_results = row.get("configletBuildResults") or row.get(
        "configlet_build_results"
    )
    for studio, result in _map_values(configlet_results).items():
        if not isinstance(result, dict):
            continue
        studio_id = str(studio) if studio else None
        template_errors = result.get("templateErrors") or result.get("template_errors")
        for item in _list_values(template_errors):
            if not isinstance(item, dict):
                continue
            # ``detail`` is a backtrace and can quote generated config.
            message = _as_str(item.get("exceptionMsg") or item.get("exception_msg"))
            if not message:
                message = _as_str(item.get("exception"))
            _add(configlet_stage, studio_id, message)
        _add(
            configlet_stage,
            studio_id,
            _as_str(result.get("otherError") or result.get("other_error")),
        )
        for message in _input_error_messages(
            result.get("inputErrors") or result.get("input_errors")
        ):
            _add(configlet_stage, studio_id, message)

    config_stage = "BUILD_STAGE_CONFIG_VALIDATION"
    config_result = row.get("configValidationResult") or row.get(
        "config_validation_result"
    )
    if isinstance(config_result, dict):
        for item in _list_values(config_result.get("errors")):
            if isinstance(item, dict):
                _add(
                    config_stage,
                    None,
                    _as_str(item.get("errorMsg") or item.get("error_msg")),
                    configlet=item.get("configletName") or item.get("configlet_name"),
                    line=item.get("lineNum") or item.get("line_num"),
                )

    image_stage = "BUILD_STAGE_IMAGE_VALIDATION"
    image_result = row.get("imageValidationResult") or row.get(
        "image_validation_result"
    )
    if isinstance(image_result, dict):
        for item in _list_values(image_result.get("errors")):
            if isinstance(item, dict):
                _add(
                    image_stage,
                    None,
                    _as_str(item.get("errorMsg") or item.get("error_msg")),
                )
        _add(
            image_stage,
            None,
            _as_str(
                image_result.get("imageInputError")
                or image_result.get("image_input_error")
            ),
        )
    return errors


def _detail_in_scope(row: dict[str, Any], workspace_id: str, build_id: str) -> bool:
    key = row.get("key") if isinstance(row.get("key"), dict) else {}
    wid = _as_str(key.get("workspaceId") or key.get("workspace_id"))
    bid = _as_str(key.get("buildId") or key.get("build_id"))
    return wid == workspace_id and bid == build_id


def _device_id_from_detail(row: dict[str, Any]) -> str:
    key = row.get("key") if isinstance(row.get("key"), dict) else {}
    return _as_str(key.get("deviceId") or key.get("device_id"))


def _attach_failed_build_details(
    datadict: dict[str, Any],
    token: str,
    base: str,
    workspace_id: str,
    build_id: str,
    out: dict[str, Any],
    warnings: list[str],
) -> str:
    """Load per-device errors for a failed build. Never raises."""
    uri = f"{base}/api/resources/workspace/v1/WorkspaceBuildDetails/all"
    try:
        values, err, nd_warns = get_ndjson_all_values_with_bearer(
            uri,
            token,
            cafile=datadict.get("cert"),
            cvp_endpoint=str(datadict.get("cvp") or ""),
            max_bytes=_NDJSON_MAX_BYTES,
            partial_eq_filter=[
                {"key": {"workspaceId": workspace_id, "buildId": build_id}}
            ],
        )
    except Exception as exc:
        warnings.append(sanitize_warning("build_details_unavailable", log_exc=exc))
        return "partial"
    warnings.extend(nd_warns)
    if err or values is None:
        reason = err or "empty_response"
        warnings.append(f"build_details_unavailable:{reason}")
        return "partial"

    devices: list[dict[str, Any]] = []
    for row in values:
        if not isinstance(row, dict) or not _detail_in_scope(
            row, workspace_id, build_id
        ):
            continue
        collected = _collect_detail_errors(row)
        state = _as_str(row.get("state"))
        if not collected and state != _FAILED_BUILD_STATE:
            continue
        devices.append(
            {
                "device_id": _device_id_from_detail(row),
                "stage": _as_str(row.get("stage")),
                "errors": collected,
                "error_count": len(collected),
            }
        )
    devices.sort(key=lambda item: item["device_id"])
    total_devices = len(devices)
    coverage = "full"
    if _stream_incomplete(warnings):
        coverage = "partial"
    if total_devices > MAX_BUILD_ERROR_DEVICES:
        warnings.append(
            f"device_errors_truncated:{MAX_BUILD_ERROR_DEVICES}_of_{total_devices}"
        )
        devices = devices[:MAX_BUILD_ERROR_DEVICES]
        coverage = "partial"
    for device in devices:
        total_messages = device["error_count"]
        if total_messages > MAX_BUILD_ERROR_MESSAGES:
            warnings.append(
                "device_error_messages_truncated:"
                f"{device['device_id']}:{MAX_BUILD_ERROR_MESSAGES}_of_{total_messages}"
            )
            device["errors"] = device["errors"][:MAX_BUILD_ERROR_MESSAGES]
            coverage = "partial"
        if any(err.get("message_truncated") for err in device["errors"]):
            warnings.append(f"device_error_message_truncated:{device['device_id']}")
            coverage = "partial"
    out["device_errors"] = devices
    out["device_error_count"] = total_devices
    return coverage


def get_cvp_workspace_build(
    datadict: dict[str, Any], workspace_id: str, build_id: str
) -> dict[str, Any]:
    warnings: list[str] = []
    wid = (workspace_id or "").strip()
    bid = (build_id or "").strip()
    if not wid or not bid:
        return tool_envelope(
            data_source="resource_api:workspace.v1",
            coverage="none",
            obj={},
            warnings=["missing_workspace_id_or_build_id"],
        )
    token, base, cred_warns = _token_base(datadict)
    warnings.extend(cred_warns)
    if cred_warns:
        return tool_envelope(
            data_source="resource_api:workspace.v1",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    q = urlencode({"key.workspaceId": wid, "key.buildId": bid})
    uri = f"{base}/api/resources/workspace/v1/WorkspaceBuild?{q}"
    obj, err = get_json_with_bearer(
        uri,
        token,
        cafile=datadict.get("cert"),
        cvp_endpoint=str(datadict.get("cvp") or ""),
    )
    if err:
        warnings.append(err)
        return tool_envelope(
            data_source="resource_api:workspace.v1",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    msg = _unwrap_resource_message(obj)
    value = msg.get("value") if msg else None
    if not isinstance(value, dict):
        warnings.append("missing_value")
        return tool_envelope(
            data_source="resource_api:workspace.v1",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    key = value.get("key") if isinstance(value.get("key"), dict) else {}
    out = {
        "workspace_id": _as_str(key.get("workspaceId") or key.get("workspace_id")),
        "build_id": _as_str(key.get("buildId") or key.get("build_id")),
        "state": _as_str(value.get("state")),
        "error": _redact_secrets(_as_str(value.get("error"))),
        "built_by": _as_str(value.get("builtBy") or value.get("built_by")),
        "time": _as_str(msg.get("time") if msg else None),
    }
    coverage = "full"
    if out["state"] == _FAILED_BUILD_STATE:
        coverage = _attach_failed_build_details(
            datadict, token, base, wid, bid, out, warnings
        )
    return tool_envelope(
        data_source="resource_api:workspace.v1",
        coverage=coverage,
        obj=out,
        warnings=warnings,
    )


def get_cvp_designed_config(datadict: dict[str, Any], device_id: str) -> dict[str, Any]:
    """Designed config provenance via compliance GetConfig DESIGNED_CONFIG."""
    warnings: list[str] = []
    target = (device_id or "").strip()
    if not target:
        return tool_envelope(
            device_id=None,
            data_source="service_api:compliancecheck.getconfig",
            coverage="none",
            obj={},
            warnings=["missing_device_id"],
        )
    token, base, cred_warns = _token_base(datadict)
    warnings.extend(cred_warns)
    if cred_warns:
        return tool_envelope(
            device_id=target,
            data_source="service_api:compliancecheck.getconfig",
            coverage="none",
            obj={},
            warnings=warnings,
        )

    serial = target
    facts, inv_err = _inventory_lookup_device(datadict, target)
    if facts.get("serial_number"):
        serial = facts["serial_number"]
    elif inv_err and inv_err != "not_found":
        warnings.append(f"inventory_rest_lookup:{inv_err}")
    elif inv_err == "not_found":
        warnings.append("inventory_not_found_using_input_as_device_id")

    url = f"{base}/api/v3/services/compliancecheck.Compliance/GetConfig"
    cafile = datadict.get("cert")
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    timestamp = now_ns()

    async def _run() -> tuple[Any | None, str | None]:
        import ssl

        import aiohttp

        timeout = aiohttp.ClientTimeout(total=180.0)
        ssl_ctx = None
        if cafile:
            ssl_ctx = ssl.create_default_context(cafile=cafile)
        connector = aiohttp.TCPConnector(ssl=ssl_ctx)
        async with aiohttp.ClientSession(
            headers=headers, timeout=timeout, connector=connector
        ) as session:
            return await get_config_payload(
                session,
                url,
                serial,
                timestamp,
                config_type="DESIGNED_CONFIG",
            )

    try:
        data, err = _run_async_in_sync_context(_run())
    except TimeoutError:
        warnings.append("async_helper_timeout")
        return tool_envelope(
            device_id=serial,
            data_source="service_api:compliancecheck.getconfig",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    except Exception as e:  # noqa: BLE001
        logging.debug("designed config fetch failed: %s", e)
        warnings.append("designed_config_fetch_failed")
        return tool_envelope(
            device_id=serial,
            data_source="service_api:compliancecheck.getconfig",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    if err:
        warnings.append(err)
        return tool_envelope(
            device_id=serial,
            data_source="service_api:compliancecheck.getconfig",
            coverage="none",
            obj={},
            warnings=warnings,
        )
    sources = extract_designed_sources(data)
    studio_keys = studio_keys_from_sources(sources)
    designed_text = _extract_config_from_response(data)
    if not sources:
        warnings.append("missing_sources")
    if not designed_text:
        warnings.append("missing_designed_config_text")
    coverage = "full"
    if not sources and not designed_text:
        coverage = "none"
    elif not sources or not designed_text:
        coverage = "partial"
    return tool_envelope(
        device_id=serial,
        data_source="service_api:compliancecheck.getconfig",
        coverage=coverage,
        obj={
            "sources": sources,
            "studio_keys": studio_keys,
            "designed_config_text": designed_text,
        },
        warnings=warnings,
    )
