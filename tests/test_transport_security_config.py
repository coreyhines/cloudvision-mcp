"""Tests for MCP transport security behind reverse proxies."""

import asyncio

from mcp.server.transport_security import TransportSecurityMiddleware
from starlette.requests import Request

from cvp_mcp.transport_security_config import build_transport_security


def test_build_transport_security_allows_public_host(monkeypatch):
    monkeypatch.delenv("CVP_MCP_DISABLE_DNS_REBINDING", raising=False)
    monkeypatch.setenv("CLOUDVISION_MCP_PUBLIC_HOST", "cloudvision-mcp.freeblizz.com")
    settings = build_transport_security()
    assert settings is not None
    assert settings.enable_dns_rebinding_protection is True
    assert "cloudvision-mcp.freeblizz.com" in settings.allowed_hosts
    assert "cloudvision-mcp.freeblizz.com:*" in settings.allowed_hosts
    assert "127.0.0.1:*" in settings.allowed_hosts


def test_build_transport_security_disable_via_env(monkeypatch):
    monkeypatch.setenv("CVP_MCP_DISABLE_DNS_REBINDING", "1")
    settings = build_transport_security()
    assert settings is not None
    assert settings.enable_dns_rebinding_protection is False


def test_build_transport_security_default_none_without_public_host(monkeypatch):
    monkeypatch.delenv("CVP_MCP_DISABLE_DNS_REBINDING", raising=False)
    monkeypatch.delenv("CLOUDVISION_MCP_PUBLIC_HOST", raising=False)
    monkeypatch.delenv("CVP_MCP_ALLOWED_HOSTS", raising=False)
    assert build_transport_security() is None


# ---------------------------------------------------------------------------
# allowed_origins — the SDK rejects any Origin header absent from this list,
# which defaults to empty, so clients that send Origin got a 403.
# ---------------------------------------------------------------------------


def _validate(settings, host: str, origin: str | None = None) -> int | str:
    """Run the real SDK middleware; return the status code or "PASS"."""
    middleware = TransportSecurityMiddleware(settings)
    raw = [
        (b":method", b"GET"),
        (b":path", b"/mcp"),
        (b":scheme", b"https"),
        (b"host", host.encode()),
    ]
    if origin is not None:
        raw.append((b"origin", origin.encode()))
    request = Request(
        {
            "type": "http",
            "headers": raw,
            "method": "GET",
            "path": "/mcp",
            "query_string": b"",
        }
    )
    response = asyncio.run(middleware.validate_request(request))
    return "PASS" if response is None else response.status_code


def test_public_host_origin_is_accepted(monkeypatch):
    monkeypatch.delenv("CVP_MCP_DISABLE_DNS_REBINDING", raising=False)
    monkeypatch.delenv("CVP_MCP_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("CLOUDVISION_MCP_PUBLIC_HOST", "cloudvision-mcp.freeblizz.com")
    settings = build_transport_security()

    assert _validate(settings, "cloudvision-mcp.freeblizz.com") == "PASS"
    assert (
        _validate(
            settings,
            "cloudvision-mcp.freeblizz.com",
            "https://cloudvision-mcp.freeblizz.com",
        )
        == "PASS"
    )
    assert (
        _validate(
            settings,
            "cloudvision-mcp.freeblizz.com",
            "https://cloudvision-mcp.freeblizz.com:443",
        )
        == "PASS"
    )


def test_localhost_origin_is_accepted(monkeypatch):
    monkeypatch.delenv("CVP_MCP_DISABLE_DNS_REBINDING", raising=False)
    monkeypatch.setenv("CLOUDVISION_MCP_PUBLIC_HOST", "cloudvision-mcp.freeblizz.com")
    settings = build_transport_security()

    assert _validate(settings, "127.0.0.1:8000") == "PASS"
    assert _validate(settings, "127.0.0.1:8000", "http://localhost:3000") == "PASS"
    assert _validate(settings, "127.0.0.1:8000", "http://127.0.0.1:5173") == "PASS"


def test_allowed_hosts_env_also_populates_origins(monkeypatch):
    monkeypatch.delenv("CVP_MCP_DISABLE_DNS_REBINDING", raising=False)
    monkeypatch.delenv("CLOUDVISION_MCP_PUBLIC_HOST", raising=False)
    monkeypatch.setenv("CVP_MCP_ALLOWED_HOSTS", "mcp.internal.example.com")
    settings = build_transport_security()

    assert settings is not None
    # Set membership (not substring) — keeps CodeQL from flagging incomplete
    # URL sanitization on a test assertion.
    assert {
        "https://mcp.internal.example.com",
        "https://mcp.internal.example.com:*",
    } <= set(settings.allowed_origins)
    assert (
        _validate(
            settings,
            "mcp.internal.example.com",
            "https://mcp.internal.example.com",
        )
        == "PASS"
    )


def test_foreign_origin_still_rejected(monkeypatch):
    monkeypatch.delenv("CVP_MCP_DISABLE_DNS_REBINDING", raising=False)
    monkeypatch.delenv("CVP_MCP_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("CLOUDVISION_MCP_PUBLIC_HOST", "cloudvision-mcp.freeblizz.com")
    settings = build_transport_security()

    assert (
        _validate(settings, "cloudvision-mcp.freeblizz.com", "https://evil.example.com")
        == 403
    )
    assert (
        _validate(
            settings, "cloudvision-mcp.freeblizz.com", "http://evil.example.com:9999"
        )
        == 403
    )


def test_foreign_host_still_rejected(monkeypatch):
    monkeypatch.delenv("CVP_MCP_DISABLE_DNS_REBINDING", raising=False)
    monkeypatch.delenv("CVP_MCP_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("CLOUDVISION_MCP_PUBLIC_HOST", "cloudvision-mcp.freeblizz.com")
    settings = build_transport_security()

    assert _validate(settings, "evil.example.com") == 421
