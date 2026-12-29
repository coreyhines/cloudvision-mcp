"""Fetch config or diff bodies referenced by CloudVision Resource API URIs."""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from cvp_mcp.grpc.uri_allowlist import is_uri_host_allowed

try:
    import aiohttp
except Exception:  # pragma: no cover - optional at runtime
    aiohttp = None

_DEFAULT_MAX_CONCURRENT = 10


def _check_uri_allowed(uri: str, cvp_endpoint: str | None) -> str | None:
    if not is_uri_host_allowed(uri, cvp_endpoint):
        logging.error("URI fetch blocked (host not allowlisted): %s", uri)
        return "uri_host_not_allowed"
    return None


class _AllowlistRedirect(urllib.request.HTTPRedirectHandler):
    """Re-check the host allowlist on every redirect hop.

    urllib follows redirects transparently, and a 30x from an allowlisted CVP
    host would otherwise carry the ``Authorization`` header to any host —
    including one the initial allowlist would have rejected. Re-check the
    scheme+host of each hop and refuse when it is not allowlisted.

    Write methods (POST/PUT/PATCH/DELETE) refuse redirects entirely, matching
    the async aiohttp ``allow_redirects=False`` policy. A same-host 302 would
    otherwise rewrite POST→GET and let a GET body look like write success.
    """

    _NO_REDIRECT_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

    def __init__(self, cvp_endpoint: str | None):
        self._cvp_endpoint = cvp_endpoint

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        method = req.get_method() if req is not None else "GET"
        if method in self._NO_REDIRECT_METHODS:
            logging.error(
                "URI fetch redirect refused for %s (async parity): %s", method, newurl
            )
            raise urllib.error.URLError(f"redirect_refused:{newurl}")
        if not is_uri_host_allowed(newurl, self._cvp_endpoint):
            logging.error(
                "URI fetch redirect blocked (host not allowlisted): %s", newurl
            )
            # URLError (not HTTPError) so callers map this to
            # redirect_host_not_allowed instead of http_error:3xx.
            raise urllib.error.URLError(f"redirect_host_not_allowed:{newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def map_url_error(exc: urllib.error.URLError) -> str:
    """Map guarded redirect URLErrors to stable client codes.

    Returns an empty string when the error is not a known redirect refusal.
    """
    reason = str(getattr(exc, "reason", exc))
    if reason.startswith("redirect_host_not_allowed:"):
        return "redirect_host_not_allowed"
    if reason.startswith("redirect_refused:"):
        return "http_error:redirect_refused"
    return ""


def _build_opener(
    cvp_endpoint: str | None, ctx: ssl.SSLContext
) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ctx),
        _AllowlistRedirect(cvp_endpoint),
    )


# The DELETE write path resolves this name so the test bridge can route it
# through a patched urllib.request.urlopen, same as the fetch helpers.
delete_opener = _build_opener

# Restored reference for the test bridge in tests/conftest.py, which routes
# opener.open back through a patched urllib.request.urlopen.
_orig_build_opener = _build_opener


def _narrows(entry: Any) -> bool:
    """True when a filter entry matches on a field this server is known to use.

    Only known fields count, so a mistyped one, which the API may ignore, is
    not taken for a filter. ``""`` is a value: it is the mainline workspace id.
    """
    if not isinstance(entry, dict):
        return False
    key = entry.get("key")
    if isinstance(key, dict) and any(
        isinstance(key.get(name), str) for name in ("workspaceId", "studioId")
    ):
        return True
    state = entry.get("state")
    return (
        isinstance(state, str)
        and state.startswith("WORKSPACE_STATE_")
        and state != "WORKSPACE_STATE_UNSPECIFIED"
    )


def _is_unfiltered_bulk_read(uri: str, json_body: dict[str, Any] | None) -> bool:
    """True for a Resource API ``/all`` read that could return every row."""
    path = urllib.parse.unquote(urllib.parse.urlsplit(uri.strip()).path)
    if not path.rstrip("/").lower().endswith("/all"):
        return False
    entries = (json_body or {}).get("partialEqFilter")
    # Entries are ORed, so one that matches everything undoes the others.
    return not (
        isinstance(entries, list) and entries and all(_narrows(e) for e in entries)
    )


def fetch_uri_with_bearer(
    uri: str,
    bearer_token: str,
    *,
    cafile: str | None = None,
    cvp_endpoint: str | None = None,
    max_bytes: int = 2_000_000,
    timeout_sec: float = 60.0,
    json_body: dict[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    """
    Read ``uri`` with ``Authorization: Bearer``. Returns (text, error_message).

    GET, or POST when ``json_body`` is given (a filtered Resource API ``/all``).

    An ``/all`` read without a filter is refused before anything is sent: on
    this tenant one is up to 86 MB, and the server ignores a filter in a query
    string, so a forgotten filter would otherwise go unnoticed.
    """
    if not uri or not uri.strip():
        return None, "empty_uri"
    if not bearer_token:
        return None, "missing_token"

    blocked = _check_uri_allowed(uri, cvp_endpoint)
    if blocked:
        return None, blocked
    if _is_unfiltered_bulk_read(uri, json_body):
        logging.error("Refused unfiltered bulk read: %s", uri)
        return None, "unfiltered_bulk_read_refused"

    headers = {"Authorization": f"Bearer {bearer_token}"}
    data = None
    if json_body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(json_body).encode("utf-8")
    req = urllib.request.Request(
        uri.strip(),
        data=data,
        headers=headers,
        method="GET" if data is None else "POST",
    )
    ctx = ssl.create_default_context(cafile=cafile if cafile else None)
    opener = _build_opener(cvp_endpoint, ctx)
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            raw = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as e:
        logging.error("URI fetch HTTP error: %s %s", e.code, uri)
        return None, f"http_error:{e.code}"
    except urllib.error.URLError as e:
        mapped = map_url_error(e)
        if mapped:
            return None, mapped
        logging.error("URI fetch error: %s %s", uri, e)
        return None, "uri_fetch_failed"
    except Exception as e:
        logging.error("URI fetch error: %s %s", uri, e)
        return None, "uri_fetch_failed"

    if len(raw) > max_bytes:
        return (
            raw[:max_bytes].decode("utf-8", errors="replace"),
            f"truncated_to_{max_bytes}_bytes",
        )
    return raw.decode("utf-8", errors="replace"), None


def get_json_with_bearer(
    uri: str,
    bearer_token: str,
    *,
    cafile: str | None = None,
    cvp_endpoint: str | None = None,
    max_bytes: int = 5_000_000,
    timeout_sec: float = 60.0,
) -> tuple[dict | list | None, str | None]:
    """GET URI with bearer auth and decode response JSON.

    For Resource API ``/all`` NDJSON streams, use
    :func:`get_ndjson_all_values_with_bearer` instead. This helper's first-line
    fallback returns only one object and is wrong for list tools.
    """
    text, err = fetch_uri_with_bearer(
        uri,
        bearer_token,
        cafile=cafile,
        cvp_endpoint=cvp_endpoint,
        max_bytes=max_bytes,
        timeout_sec=timeout_sec,
    )
    if err:
        return None, err
    if not text:
        return None, "empty_response"
    text = text.strip()
    if text.startswith(")]}'"):
        nl = text.find("\n")
        if nl != -1:
            text = text[nl + 1 :].strip()
    try:
        obj = json.loads(text)
    except Exception:
        # A pretty-printed object is still one object: one top-level JSON
        # document spread over several lines parses whole. Two or more top-level
        # documents — an NDJSON stream, or a first line followed by a corrupted
        # tail — are a body this keyed helper cannot represent as one value.
        depth = 0
        in_string = False
        escaped = False
        top_level = 0
        for ch in text:
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
                continue
            if ch == '"':
                in_string = True
            elif ch in "{[":
                depth += 1
                if depth == 1:
                    top_level += 1
            elif ch in "}]":
                depth -= 1
        if top_level > 1:
            # Returning the first document would answer a keyed GET with some
            # other resource's body while the caller sees a clean 200.
            logging.error(
                "URI fetch: body holds %d top-level JSON documents, not one: %s",
                top_level,
                uri,
            )
            return None, "not_a_single_json_object"
        # Some endpoints can return JSON lines; parse the first valid object line.
        obj = None
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                break
            except Exception:
                continue
        if obj is None:
            return None, "invalid_json_response"
    if not isinstance(obj, (dict, list)):
        return None, "unexpected_json_type"
    return obj, None


def _resource_dedupe_key(value: dict[str, Any]) -> str | None:
    key = value.get("key")
    if isinstance(key, dict) and key:
        return json.dumps(key, sort_keys=True, default=str)
    for candidate in (
        "studioId",
        "studio_id",
        "workspaceId",
        "workspace_id",
        "deviceId",
        "device_id",
        "id",
    ):
        if candidate in value and value[candidate] is not None:
            return f"{candidate}:{value[candidate]}"
    return None


def workspace_filter(
    workspace_id: str | None = None, studio_id: str | None = None
) -> list[dict[str, Any]]:
    """``partialEqFilter`` for mainline plus, if given, one workspace.

    ``studio_id`` narrows both to one studio.

    Mainline is workspace ``""``. It is always included because it normally has
    rows, so callers can keep treating an empty answer as a failed read. With
    ``studio_id`` an empty answer can also mean the studio has no rows.
    """
    ids = dict.fromkeys(["", workspace_id or ""])
    studio = {"studioId": studio_id} if studio_id else {}
    return [{"key": {"workspaceId": wid, **studio}} for wid in ids]


def get_ndjson_all_values_with_bearer(
    uri: str,
    bearer_token: str,
    *,
    partial_eq_filter: list[dict[str, Any]],
    cafile: str | None = None,
    cvp_endpoint: str | None = None,
    max_bytes: int = 96_000_000,
    timeout_sec: float = 180.0,
) -> tuple[list[dict[str, Any]] | None, str | None, list[str]]:
    """
    Read a Resource API ``/all`` NDJSON stream and return every ``result.value``.

    ``partial_eq_filter`` is applied by the server: a row is returned if it
    matches any entry. It is sent as a POST body because the server ignores it
    in a GET query string and returns everything (live check, 2026-12-29).

    Parses **all** lines (not first-object-only). Skips blank lines and invalid
    JSON lines. Dedupes by ``value.key`` (or common id fields): last occurrence
    wins, and the collapse is reported as ``ndjson_dedupe_collapse:<count>`` so
    a caller reading "this is everything" can see rows were replaced.
    Returns ``(values, error, warnings)``.
    """
    warnings: list[str] = []
    text, err = fetch_uri_with_bearer(
        uri,
        bearer_token,
        cafile=cafile,
        cvp_endpoint=cvp_endpoint,
        max_bytes=max_bytes,
        timeout_sec=timeout_sec,
        json_body={"partialEqFilter": partial_eq_filter},
    )
    if err and not (text and err.startswith("truncated_to_")):
        return None, err, warnings
    if err and err.startswith("truncated_to_"):
        warnings.append(err)
    if not text:
        return None, "empty_response", warnings

    body = text.lstrip()
    if body.startswith(")]}'"):
        nl = body.find("\n")
        if nl != -1:
            body = body[nl + 1 :]

    ordered_keys: list[str] = []
    by_key: dict[str, dict[str, Any]] = {}
    no_key: list[dict[str, Any]] = []
    invalid_lines = 0
    collapsed = 0

    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            invalid_lines += 1
            continue
        if not isinstance(obj, dict):
            invalid_lines += 1
            continue
        result = obj.get("result")
        if not isinstance(result, dict):
            continue
        value = result.get("value")
        if not isinstance(value, dict):
            continue
        dedupe = _resource_dedupe_key(value)
        if dedupe is None:
            no_key.append(value)
            continue
        if dedupe not in by_key:
            ordered_keys.append(dedupe)
        elif dedupe in by_key:
            # Last occurrence wins, which the Resource API treats as an update
            # to the same resource. Report it anyway: a caller whose whole
            # contract is "this is everything" cannot otherwise tell a stream
            # that replaced a row from one that only ever had one.
            collapsed += 1
        by_key[dedupe] = value

    if invalid_lines:
        warnings.append(f"ndjson_skip_invalid_line:{invalid_lines}")
    if collapsed:
        warnings.append(f"ndjson_dedupe_collapse:{collapsed}")

    values = [by_key[k] for k in ordered_keys] + no_key
    return values, None, warnings


def post_json_with_bearer(
    uri: str,
    payload: dict,
    bearer_token: str,
    *,
    cafile: str | None = None,
    cvp_endpoint: str | None = None,
    max_bytes: int = 2_000_000,
    timeout_sec: float = 60.0,
) -> tuple[dict | list | None, str | None]:
    """POST JSON with bearer auth and decode response JSON."""
    if not uri or not uri.strip():
        return None, "empty_uri"
    if not bearer_token:
        return None, "missing_token"

    blocked = _check_uri_allowed(uri, cvp_endpoint)
    if blocked:
        return None, blocked

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        uri.strip(),
        data=data,
        headers={
            "Authorization": f"Bearer {bearer_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    ctx = ssl.create_default_context(cafile=cafile if cafile else None)
    opener = _build_opener(cvp_endpoint, ctx)
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            raw = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as e:
        logging.error("POST HTTP error: %s %s", e.code, uri)
        return None, f"http_error:{e.code}"
    except urllib.error.URLError as e:
        mapped = map_url_error(e)
        if mapped:
            return None, mapped
        logging.error("POST error: %s %s", uri, e)
        return None, "uri_post_failed"
    except Exception as e:
        logging.error("POST error: %s %s", uri, e)
        return None, "uri_post_failed"

    if len(raw) > max_bytes:
        # Match GET: a truncated POST body is not a trustworthy ack. Silent
        # slicing used to let a write confirm path treat a partial response as OK.
        return None, f"truncated_to_{max_bytes}_bytes"
    try:
        obj = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return None, "invalid_json_response"
    if not isinstance(obj, (dict, list)):
        return None, "unexpected_json_type"
    return obj, None


def post_raw_with_bearer(
    uri: str,
    body: str,
    bearer_token: str,
    *,
    cafile: str | None = None,
    cvp_endpoint: str | None = None,
    content_type: str = "application/json",
    max_bytes: int = 2_000_000,
    timeout_sec: float = 60.0,
) -> tuple[str | None, str | None]:
    """POST raw text body with bearer auth."""
    if not uri or not uri.strip():
        return None, "empty_uri"
    if not bearer_token:
        return None, "missing_token"

    blocked = _check_uri_allowed(uri, cvp_endpoint)
    if blocked:
        return None, blocked

    req = urllib.request.Request(
        uri.strip(),
        data=body.encode("utf-8"),
        headers={
            "Authorization": f"Bearer {bearer_token}",
            "Content-Type": content_type,
            "Accept": "application/json, text/plain, */*",
        },
        method="POST",
    )
    ctx = ssl.create_default_context(cafile=cafile if cafile else None)
    opener = _build_opener(cvp_endpoint, ctx)
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            raw = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as e:
        logging.error("POST HTTP error: %s %s", e.code, uri)
        return None, f"http_error:{e.code}"
    except urllib.error.URLError as e:
        mapped = map_url_error(e)
        if mapped:
            return None, mapped
        logging.error("POST raw error: %s %s", uri, e)
        return None, "uri_post_failed"
    except Exception as e:
        logging.error("POST raw error: %s %s", uri, e)
        return None, "uri_post_failed"

    if len(raw) > max_bytes:
        return None, f"truncated_to_{max_bytes}_bytes"
    return raw.decode("utf-8", errors="replace"), None


async def post_json_many_with_bearer_async(
    uri: str,
    payloads: list[Any],
    bearer_token: str,
    *,
    cafile: str | None = None,
    cvp_endpoint: str | None = None,
    max_bytes: int = 2_000_000,
    timeout_sec: float = 60.0,
    max_concurrent: int = _DEFAULT_MAX_CONCURRENT,
) -> tuple[list[dict | list | None], str | None]:
    """POST many JSON payloads concurrently using aiohttp."""
    if not uri or not uri.strip():
        return [], "empty_uri"
    if not bearer_token:
        return [], "missing_token"
    if aiohttp is None:
        return [], "aiohttp_not_installed"

    blocked = _check_uri_allowed(uri, cvp_endpoint)
    if blocked:
        return [], blocked

    ssl_ctx = ssl.create_default_context(cafile=cafile if cafile else None)
    timeout = aiohttp.ClientTimeout(total=timeout_sec)
    headers = {
        "Authorization": f"Bearer {bearer_token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    results: list[dict | list | None] = [None] * len(payloads)
    errors: list[str] = []
    sem = asyncio.Semaphore(max(1, max_concurrent))

    async def _one(session: aiohttp.ClientSession, idx: int, payload: Any):
        async with sem:
            try:
                # POSTs to the Resource API do not need redirects; following one
                # would reintroduce the cross-host bearer hop the sync opener
                # already refuses. aiohttp strips Authorization on cross-origin
                # redirects, but refusing is clearer and matches the sync path.
                async with session.post(
                    uri.strip(),
                    json=payload,
                    ssl=ssl_ctx,
                    allow_redirects=False,
                ) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        errors.append("http_error:redirect_refused")
                        return idx, None
                    if resp.status >= 400:
                        errors.append(f"http_error:{resp.status}")
                        return idx, None
                    text = await resp.text()
                    if len(text.encode("utf-8", errors="ignore")) > max_bytes:
                        errors.append(f"truncated_to_{max_bytes}_bytes")
                        return idx, None
                    obj = json.loads(text)
                    if isinstance(obj, (dict, list)):
                        return idx, obj
                    return idx, None
            except Exception as e:
                logging.debug("POST async item %s failed: %s", idx, e)
                errors.append("uri_post_failed")
                return idx, None

    try:
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            tasks = [_one(session, i, p) for i, p in enumerate(payloads)]
            done = await asyncio.gather(*tasks, return_exceptions=False)
            for idx, obj in done:
                results[idx] = obj
            if errors:
                return results, errors[-1]
            return results, None
    except Exception as e:
        logging.error("POST async error: %s %s", uri, e)
        return [], "uri_post_failed"
