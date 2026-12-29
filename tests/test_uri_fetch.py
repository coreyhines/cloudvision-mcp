"""Tests for URI allowlist and fetch helpers."""

import json
from unittest.mock import patch

import pytest

from cvp_mcp.grpc import uri_allowlist, uri_fetch

_STUDIO_URI = "https://cvp.example.com/api/resources/studio/v1/Studio?key.studioId=s1"


def _get_json(body: bytes):
    """Serve ``body`` from the opener and return the helper's decode result."""
    with patch.object(uri_fetch, "_build_opener") as mock_build:
        resp = mock_build.return_value.open.return_value.__enter__.return_value
        resp.read.return_value = body
        return uri_fetch.get_json_with_bearer(
            _STUDIO_URI, "token", cvp_endpoint="cvp.example.com"
        )


def test_is_uri_host_allowed_cvp_host():
    assert uri_allowlist.is_uri_host_allowed(
        "https://cvp.example.com/api/config/1", "cvp.example.com"
    )


def test_is_uri_host_allowed_arista_suffix():
    assert uri_allowlist.is_uri_host_allowed("https://api.arista.io/v1/resource", None)


def test_is_uri_host_allowed_blocks_unknown():
    assert not uri_allowlist.is_uri_host_allowed(
        "https://evil.example.net/steal", "cvp.example.com"
    )


# With a CVP configured the allowlist is that host alone. A shared CloudVision
# suffix would otherwise let a bearer token reach any other tenant on
# *.arista.io / *.cloudvisionportal.com.
def test_is_uri_host_allowed_blocks_other_tenant_on_shared_suffix():
    assert not uri_allowlist.is_uri_host_allowed(
        "https://api.arista.io/v1/resource", "www.cv-staging.corp.arista.io"
    )
    assert not uri_allowlist.is_uri_host_allowed(
        "https://attacker.arista.io/steal", "customer-cvp.arista.io"
    )


def test_is_uri_host_allowed_cvp_host_with_port_and_url_form():
    assert uri_allowlist.is_uri_host_allowed(
        "https://www.cv-staging.corp.arista.io:8443/x",
        "www.cv-staging.corp.arista.io",
    )
    assert uri_allowlist.is_uri_host_allowed(
        "https://www.cv-staging.corp.arista.io/x",
        "https://www.cv-staging.corp.arista.io:443",
    )


def test_is_uri_host_allowed_cvp_ipv6_literal():
    assert uri_allowlist.is_uri_host_allowed(
        "https://[2001:db8::1]/x", "https://[2001:db8::1]"
    )
    assert not uri_allowlist.is_uri_host_allowed(
        "https://[2001:db8::2]/x", "[2001:db8::1]"
    )


def test_is_uri_host_allowed_suffix_trap_rejected():
    assert not uri_allowlist.is_uri_host_allowed(
        "https://cvp.example.com.evil.net/x", "cvp.example.com"
    )


# Every fetch helper below sends `Authorization: Bearer`, so a plaintext URI
# would put the tenant token on the wire in the clear.
def test_is_uri_host_allowed_blocks_cleartext_scheme():
    assert not uri_allowlist.is_uri_host_allowed(
        "http://cvp.example.com/config/1", "cvp.example.com"
    )
    assert not uri_allowlist.is_uri_host_allowed(
        "http://api.arista.io/v1/resource", None
    )


def test_fetch_uri_with_bearer_refuses_cleartext_to_configured_host():
    with patch.object(uri_fetch, "_build_opener") as mock_build:
        text, err = uri_fetch.fetch_uri_with_bearer(
            "http://cvp.example.com/config/1",
            "token",
            cvp_endpoint="cvp.example.com",
        )
    assert text is None
    assert err == "uri_host_not_allowed"
    mock_build.assert_not_called()


def test_fetch_uri_with_bearer_blocks_disallowed_host():
    text, err = uri_fetch.fetch_uri_with_bearer(
        "https://internal.corp/config",
        "token",
        cvp_endpoint="cvp.example.com",
    )
    assert text is None
    assert err == "uri_host_not_allowed"


def test_fetch_uri_with_bearer_allows_cvp_host():
    with patch.object(uri_fetch, "_build_opener") as mock_build:
        mock_open = mock_build.return_value.open
        mock_resp = mock_open.return_value.__enter__.return_value
        mock_resp.read.return_value = b"config text"
        text, err = uri_fetch.fetch_uri_with_bearer(
            "https://cvp.example.com/config/1",
            "token",
            cvp_endpoint="cvp.example.com",
        )
    assert err is None
    assert text == "config text"


def test_fetch_uri_with_bearer_refuses_cross_host_redirect():
    """A 30x from the CVP host must not carry the bearer to another host.

    urllib follows redirects transparently; the guarded redirect handler
    re-checks the allowlist per hop and refuses a disallowed target.
    """
    from urllib.error import URLError

    handler = uri_fetch._AllowlistRedirect("cvp.example.com")
    req = uri_fetch.urllib.request.Request("https://cvp.example.com/config/1")
    with pytest.raises(URLError) as excinfo:
        handler.redirect_request(
            req, None, 302, "Found", {}, "https://evil.example.net/steal"
        )
    assert "redirect_host_not_allowed:" in str(excinfo.value.reason)
    # Same-host GET redirect passes through to the default handler behavior.
    assert (
        handler.redirect_request(
            req, None, 302, "Found", {}, "https://cvp.example.com/config/2"
        )
        is not None
    )


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_write_methods_refuse_same_host_redirect(method):
    """Sync writes must match async allow_redirects=False (no POST→GET rewrite)."""
    from urllib.error import URLError

    handler = uri_fetch._AllowlistRedirect("cvp.example.com")
    req = uri_fetch.urllib.request.Request(
        "https://cvp.example.com/api/resources/studio/v1/InputsConfig",
        data=b"{}",
        method=method,
    )
    with pytest.raises(URLError) as excinfo:
        handler.redirect_request(
            req, None, 302, "Found", {}, "https://cvp.example.com/elsewhere"
        )
    assert "redirect_refused:" in str(excinfo.value.reason)


@pytest.mark.real_uri_opener
def test_build_opener_wires_allowlist_redirect_and_ssl_context():
    """Production opener must keep the redirect guard and the caller's SSL ctx.

    The autouse urlopen bridge is skipped for this test so CI notices if
    ``_build_opener`` drops either handler.
    """
    import ssl
    import urllib.request

    ctx = ssl.create_default_context()
    opener = uri_fetch._build_opener("cvp.example.com", ctx)
    assert any(isinstance(h, uri_fetch._AllowlistRedirect) for h in opener.handlers)
    https_handlers = [
        h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)
    ]
    assert https_handlers
    assert https_handlers[0]._context is ctx


def test_get_json_with_bearer_accepts_plain_single_object():
    body = json.dumps({"result": {"value": {"key": {"studioId": "s1"}}}})
    obj, err = _get_json(body.encode())
    assert err is None
    assert obj["result"]["value"]["key"]["studioId"] == "s1"


def test_get_json_with_bearer_accepts_pretty_printed_single_object():
    body = json.dumps(
        {"result": {"value": {"key": {"studioId": "s1"}, "displayName": "one"}}},
        indent=2,
    )
    obj, err = _get_json(body.encode())
    assert err is None
    assert obj["result"]["value"]["displayName"] == "one"


# A keyed GET that answers with NDJSON is the wrong shape for this helper.
# The line fallback silently keeps only the first object, so the caller would
# read studio "s1" as the answer for a request that could name either.
def test_get_json_with_bearer_reports_line_fallback():
    ndjson = (
        json.dumps({"result": {"value": {"key": {"studioId": "s1"}}}})
        + "\n"
        + json.dumps({"result": {"value": {"key": {"studioId": "s2"}}}})
    )
    obj, err = _get_json(ndjson.encode())
    assert err == "not_a_single_json_object"


def test_get_json_with_bearer_reports_second_document_on_later_line():
    """A second resource's body arriving as its own line is not a first object."""
    body = (
        '{"result": {"value": {"studioId": "s1"}}}\n'
        '{"result": {"value": {"studioId": "s2"}}}'
    )
    obj, err = _get_json(body.encode())
    assert err == "not_a_single_json_object"


def test_get_json_with_bearer_reports_ndjson_with_blank_lines_between():
    body = '{"a": 1}\n\n\n{"b": 2}\n'
    obj, err = _get_json(body.encode())
    assert err == "not_a_single_json_object"


def test_get_json_with_bearer_reports_ndjson_of_json_arrays():
    body = '[{"studioId": "s1"}]\n[{"studioId": "s2"}]\n'
    obj, err = _get_json(body.encode())
    assert err == "not_a_single_json_object"


def test_get_json_with_bearer_still_rejects_unparsable_body():
    obj, err = _get_json(b"{not json at all")
    assert obj is None
    assert err == "invalid_json_response"


def test_get_json_with_bearer_reports_xssi_wrapped_multi_line_body():
    """The `)]}'` XSSI guard leaves a real NDJSON stream underneath."""
    ndjson = (
        json.dumps({"result": {"value": {"key": {"studioId": "s1"}}}})
        + "\n"
        + json.dumps({"result": {"value": {"key": {"studioId": "s2"}}}})
    )
    obj, err = _get_json((")]}'\n" + ndjson).encode())
    assert err == "not_a_single_json_object"


def test_get_ndjson_all_values_last_wins_and_skips_blank():
    ndjson = (
        '{"result":{"value":{"key":{"studioId":"a","workspaceId":""},"displayName":"one"}}}\n'
        "\n"
        '{"result":{"value":{"key":{"studioId":"a","workspaceId":""},"displayName":"two"}}}\n'
        "not-json\n"
        '{"result":{"value":{"key":{"studioId":"b","workspaceId":""},"displayName":"b"}}}\n'
    )
    with patch.object(uri_fetch, "_build_opener") as mock_build:
        mock_open = mock_build.return_value.open
        mock_resp = mock_open.return_value.__enter__.return_value
        mock_resp.read.return_value = ndjson.encode()
        values, err, warnings = uri_fetch.get_ndjson_all_values_with_bearer(
            "https://cvp.example.com/api/resources/studio/v1/Studio/all",
            "token",
            cvp_endpoint="cvp.example.com",
            partial_eq_filter=uri_fetch.workspace_filter("ws-1"),
        )
    assert err is None
    assert values is not None
    assert len(values) == 2
    assert values[0]["displayName"] == "two"
    assert values[1]["displayName"] == "b"
    assert any(w.startswith("ndjson_skip_invalid_line") for w in warnings)
    # The same-key repeat collapsed here; the warning names it.
    assert "ndjson_dedupe_collapse:1" in warnings


def test_get_ndjson_all_values_reports_same_key_collapse():
    """Last-wins is specified, but the replacement is reported, not silent.

    A same-key repeat is an update to one resource, so the helper still returns
    one row. Without ``ndjson_dedupe_collapse`` a caller reading "this is
    everything" cannot tell a replaced row from a single one.
    """
    ndjson = (
        '{"result":{"value":{"key":{"studioId":"a","workspaceId":""},"query":"one"}}}\n'
        '{"result":{"value":{"key":{"studioId":"a","workspaceId":""},"query":"two"}}}\n'
    )
    with patch.object(uri_fetch, "_build_opener") as mock_build:
        resp = mock_build.return_value.open.return_value.__enter__.return_value
        resp.read.return_value = ndjson.encode()
        values, err, warnings = uri_fetch.get_ndjson_all_values_with_bearer(
            "https://cvp.example.com/api/resources/studio/v1/AssignedTags/all",
            "token",
            cvp_endpoint="cvp.example.com",
            partial_eq_filter=uri_fetch.workspace_filter("ws-1"),
        )
    assert err is None
    assert values == [{"key": {"studioId": "a", "workspaceId": ""}, "query": "two"}]
    assert warnings == ["ndjson_dedupe_collapse:1"]


def test_get_ndjson_all_values_no_warning_when_keys_are_distinct():
    """An overlay + mainline pair are different resources and stay silent."""
    ndjson = (
        '{"result":{"value":{"key":{"studioId":"a","workspaceId":""},"query":"main"}}}\n'
        '{"result":{"value":{"key":{"studioId":"a","workspaceId":"ws-1"},"query":"draft"}}}\n'
    )
    with patch.object(uri_fetch, "_build_opener") as mock_build:
        resp = mock_build.return_value.open.return_value.__enter__.return_value
        resp.read.return_value = ndjson.encode()
        values, err, warnings = uri_fetch.get_ndjson_all_values_with_bearer(
            "https://cvp.example.com/api/resources/studio/v1/AssignedTags/all",
            "token",
            cvp_endpoint="cvp.example.com",
            partial_eq_filter=uri_fetch.workspace_filter("ws-1"),
        )
    assert err is None
    assert len(values) == 2
    assert warnings == []


def test_post_json_with_bearer_refuses_truncated_body():
    """A sliced POST response must not parse as a successful ack."""
    with patch.object(uri_fetch, "_build_opener") as mock_build:
        resp = mock_build.return_value.open.return_value.__enter__.return_value
        resp.read.return_value = b"{" + (b"x" * 50)
        obj, err = uri_fetch.post_json_with_bearer(
            "https://cvp.example.com/api/resources/studio/v1/InputsConfig",
            {"key": "k"},
            "token",
            cvp_endpoint="cvp.example.com",
            max_bytes=20,
        )
    assert obj is None
    assert err == "truncated_to_20_bytes"


def test_post_raw_with_bearer_refuses_truncated_body():
    with patch.object(uri_fetch, "_build_opener") as mock_build:
        resp = mock_build.return_value.open.return_value.__enter__.return_value
        resp.read.return_value = b"ok" + (b"!" * 50)
        text, err = uri_fetch.post_raw_with_bearer(
            "https://cvp.example.com/api/resources/studio/v1/InputsConfig",
            "{}",
            "token",
            cvp_endpoint="cvp.example.com",
            max_bytes=10,
        )
    assert text is None
    assert err == "truncated_to_10_bytes"


def test_post_json_maps_redirect_refused():
    from urllib.error import URLError

    with patch.object(uri_fetch, "_build_opener") as mock_build:
        mock_build.return_value.open.side_effect = URLError(
            "redirect_refused:https://cvp.example.com/x"
        )
        obj, err = uri_fetch.post_json_with_bearer(
            "https://cvp.example.com/api/resources/studio/v1/InputsConfig",
            {"key": "k"},
            "token",
            cvp_endpoint="cvp.example.com",
        )
    assert obj is None
    assert err == "http_error:redirect_refused"
