"""Tests for URI allowlist and fetch helpers."""

from unittest.mock import patch

import pytest

from cvp_mcp.grpc import uri_allowlist, uri_fetch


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
    from urllib.error import HTTPError

    handler = uri_fetch._AllowlistRedirect("cvp.example.com")
    req = uri_fetch.urllib.request.Request("https://cvp.example.com/config/1")
    with pytest.raises(HTTPError) as excinfo:
        handler.redirect_request(
            req, None, 302, "Found", {}, "https://evil.example.net/steal"
        )
    assert excinfo.value.code == 302
    # Same-host redirect passes through to the default handler behavior.
    assert (
        handler.redirect_request(
            req, None, 302, "Found", {}, "https://cvp.example.com/config/2"
        )
        is not None
    )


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
        )
    assert err is None
    assert values is not None
    assert len(values) == 2
    assert values[0]["displayName"] == "two"
    assert values[1]["displayName"] == "b"
    assert any(w.startswith("ndjson_skip_invalid_line") for w in warnings)
