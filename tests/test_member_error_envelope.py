"""Member callables return a sanitized error dict instead of escaping exceptions.

The grouped dispatcher ends in ``return member.call(**cleaned)`` with no
try/except, and the FastMCP handler does not catch either. A raw ``grpc.RpcError``
out of a member therefore reaches the MCP client as a protocol error rather than
a tool-level ``{"error": ...}`` payload. ``errors.client_error`` documents the
house pattern; these members missed it.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock

import grpc
import pytest

from cvp_mcp.members import compliance, endpoints, inventory, probes
from cvp_mcp.tool_groups import build_groups

DATADICT = {"cvp": "cvp.example.com:443", "cvtoken": "token", "cert": None}

_MODULES = {
    "inventory": inventory,
    "endpoints": endpoints,
    "probes": probes,
    "compliance": compliance,
}

_FAILURES: tuple[tuple[str, str, str, tuple[Any, ...]], ...] = (
    ("inventory", "inventory_list", "inventory_list_failed", ()),
    ("endpoints", "endpoint_get", "endpoint_get_failed", ("10.0.2.2",)),
    ("endpoints", "endpoint_list", "endpoint_list_failed", ()),
    ("endpoints", "endpoint_filter", "endpoint_filter_failed", ()),
    ("probes", "probes_list", "probe_list_failed", ()),
    ("probes", "probes_get", "probe_status_failed", ()),
    ("compliance", "compliance_bugs", "compliance_bugs_failed", ()),
    ("compliance", "compliance_lifecycle", "compliance_lifecycle_failed", ()),
)


class _FakeRpcError(grpc.RpcError):
    def __str__(self) -> str:
        return "7 UNAVAILABLE: GetSome of EndpointLocation is not allowed"


@contextmanager
def _channel_that_raises(*args, **kwargs):
    raise _FakeRpcError()
    yield  # pragma: no cover


@pytest.fixture
def _grpc_fails(monkeypatch):
    """Point a member module at a datadict and a channel that raises RpcError."""

    def _apply(module) -> None:
        monkeypatch.setattr(module, "env_datadict_from_os", lambda: dict(DATADICT))
        monkeypatch.setattr(module, "createConnection", lambda _env: MagicMock())
        monkeypatch.setattr(module.grpc, "secure_channel", _channel_that_raises)

    return _apply


def _assert_no_exception_text(result: dict) -> None:
    """The client sees the code only; server-side detail stays in the log."""
    blob = repr(result)
    for leak in ("UNAVAILABLE", "not allowed", "Traceback", "RpcError"):
        assert leak not in blob


@pytest.mark.parametrize(
    ("module_name", "func_name", "expected_code", "args"), _FAILURES
)
def test_transport_failure_returns_error_dict(
    _grpc_fails, module_name, func_name, expected_code, args
):
    """A transport failure yields an error dict, never a raised exception."""
    module = _MODULES[module_name]
    _grpc_fails(module)

    result = getattr(module, func_name)(*args)

    assert isinstance(result, dict)
    assert result["error"] == expected_code
    _assert_no_exception_text(result)


@pytest.mark.parametrize(("module_name", "func_name", "_code", "_args"), _FAILURES)
def test_member_return_annotation_is_dict(module_name, func_name, _code, _args):
    """Every fixed member is annotated dict, so JSON clients receive an object."""
    func = getattr(_MODULES[module_name], func_name)

    assert func.__annotations__.get("return") == "dict"


def test_probes_get_returns_object_not_json_string(monkeypatch):
    """``probes.get`` was the catalog's only non-dict member; it returns a dict now."""
    channel_context = MagicMock()
    channel_context.__enter__.return_value = MagicMock()
    monkeypatch.setattr(probes, "env_datadict_from_os", lambda: dict(DATADICT))
    monkeypatch.setattr(probes, "createConnection", lambda _env: MagicMock())
    monkeypatch.setattr(
        probes.grpc, "secure_channel", lambda _target, _creds: channel_context
    )
    probe = {"serial_number": "SN1", "host": "8.8.8.8"}
    monkeypatch.setattr(probes, "grpc_one_probe_status", lambda *_args: [probe])
    monkeypatch.setattr(
        probes,
        "grpc_devices_by_serial",
        lambda _channel, serials: {s: {"serial_number": s} for s in serials},
    )

    result = probes.probes_get(endpoint="8.8.8.8")

    assert isinstance(result, dict)
    assert result == {
        "probes": [probe],
        "devices": {"SN1": {"serial_number": "SN1"}},
    }


def test_endpoint_get_checks_credentials_like_its_siblings(monkeypatch):
    """``endpoints.get`` reached the wire with no credentials before the fix."""
    secure_channel = MagicMock(side_effect=AssertionError("must not connect"))
    monkeypatch.setattr(
        endpoints,
        "env_datadict_from_os",
        lambda: {"cvp": "", "cvtoken": "", "cert": None},
    )
    monkeypatch.setattr(endpoints, "createConnection", lambda _env: MagicMock())
    monkeypatch.setattr(endpoints.grpc, "secure_channel", secure_channel)

    result = endpoints.endpoint_get("10.0.2.2")

    assert result == {
        "error": "missing_cloudvision_credentials",
        "warnings": ["missing_CVP", "missing_CVPTOKEN"],
    }
    secure_channel.assert_not_called()


def test_fixed_member_error_dict_survives_grouped_dispatch(monkeypatch):
    """The error dicts survive ``GroupedTool.execute`` unchanged."""
    monkeypatch.setattr(probes, "env_datadict_from_os", lambda: dict(DATADICT))
    monkeypatch.setattr(probes, "createConnection", lambda _env: MagicMock())
    monkeypatch.setattr(probes.grpc, "secure_channel", _channel_that_raises)

    groups = {group.name: group for group in build_groups()}

    result = groups["probes"].execute({"action": "get"})

    assert result == {"error": "probe_status_failed"}
