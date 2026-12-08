"""Shared pytest fixtures for the cvp_mcp suite.

The transport hardening routes the allowlisted HTTP helpers through a private
``urllib.request.OpenerDirector`` (``uri_fetch._build_opener``) so every redirect
hop is re-checked against the host allowlist. Many tests patch the older seam,
``urllib.request.urlopen``; this autouse fixture bridges the two so an opener
built while a ``urlopen`` patch is active still calls that patch. Redirects in
production go through the real handler; here the patched ``urlopen`` is a mock,
so no real redirect is followed, and the cross-host redirect refusal is covered
directly in ``tests/test_uri_fetch.py``.
"""

from contextlib import ExitStack
from unittest.mock import patch

import pytest

from cvp_mcp.grpc import resource_write, uri_fetch


def _bridge(stack: ExitStack) -> None:
    """Send opener.open through urllib.request.urlopen, resolved at call time."""

    def _open_through_urlopen(opener):
        import urllib.request

        def _open(req, timeout=None):
            return urllib.request.urlopen(req, timeout=timeout)

        opener.open = _open
        return opener

    stack.enter_context(
        patch.object(
            uri_fetch,
            "_build_opener",
            lambda cvp, ctx: _open_through_urlopen(
                uri_fetch._orig_build_opener(cvp, ctx)
            ),
        )
    )
    stack.enter_context(
        patch.object(
            resource_write,
            "delete_opener",
            lambda cvp, ctx: _open_through_urlopen(
                uri_fetch._orig_build_opener(cvp, ctx)
            ),
        )
    )


@pytest.fixture(autouse=True)
def _bridge_urlopen_patches(request):
    """Route opener.open through urllib.request.urlopen (resolved at call time).

    Tests marked ``real_uri_opener`` skip the bridge so they can assert the
    production handlers (allowlist redirect + SSL context) are wired.
    """
    if request.node.get_closest_marker("real_uri_opener"):
        yield
        return
    with ExitStack() as stack:
        _bridge(stack)
        yield
