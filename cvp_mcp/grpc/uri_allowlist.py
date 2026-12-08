"""Host allowlist for CloudVision Resource API URI fetches (SSRF mitigation)."""

from __future__ import annotations

from urllib.parse import urlparse

from cvp_mcp.env import normalize_cvp_endpoint

# Known CloudVision / CVaaS API host suffixes (lowercase). Used only when no CVP
# endpoint is configured; with a CVP set, the allowlist is that host alone, so a
# bearer token cannot be sent to any other tenant on a shared Arista domain.
_CVP_HOST_SUFFIXES: tuple[str, ...] = (
    ".arista.io",
    ".cloudvisionportal.com",
    ".cv.arista.io",
)


def _cvp_hostname(cvp_endpoint: str | None) -> str:
    """Return the configured CVP host, bracket-preserving for IPv6 literals."""
    if not cvp_endpoint:
        return ""
    endpoint = cvp_endpoint.strip()
    if endpoint.startswith("["):
        closing = endpoint.find("]")
        if closing != -1:
            return endpoint[1:closing].strip().lower()
    host = urlparse(endpoint).hostname
    if host:
        return host.strip().lower()
    normalized = normalize_cvp_endpoint(cvp_endpoint)
    return normalized.split(":")[0].strip().lower()


def is_uri_host_allowed(uri: str, cvp_endpoint: str | None) -> bool:
    """
    Return True when ``uri`` targets the configured CVP host over TLS.

    Blocks bearer-token fetches to arbitrary third-party or internal URLs. When
    no CVP endpoint is configured, fall back to the known CVaaS suffixes.

    Plaintext ``http://`` is refused even for an allowlisted host: every caller
    of this check carries ``Authorization: Bearer``, and a tenant token on the
    wire in the clear is a leak whatever the host name says.
    """
    parsed = urlparse((uri or "").strip())
    if parsed.scheme != "https":
        return False
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        return False

    cvp_host = _cvp_hostname(cvp_endpoint)
    if cvp_host:
        return hostname == cvp_host

    for suffix in _CVP_HOST_SUFFIXES:
        if hostname.endswith(suffix) or hostname == suffix.lstrip("."):
            return True

    return False
