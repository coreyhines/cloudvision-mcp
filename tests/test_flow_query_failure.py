"""A failed flow query must not look like a flow-free fleet.

``conn_get_flow_data`` used to swallow a transport failure and return the empty
list it started with, so ``flow.get`` answered "are there any flows?" with
``{'flows': []}`` and no signal, identically to a genuinely idle fabric. The
device-resolution path right above it already emits an error key, which is what
makes the omission an inconsistency rather than a design.
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

import grpc
import pytest

from cvp_mcp.grpc import flow as flow_mod
from cvp_mcp.members import flow as flow_member


class _Unavailable(grpc.RpcError):
    def __init__(self, detail: str = "GetSome of Clover/flows/v1/path is not allowed"):
        self._detail = detail

    def code(self):
        return grpc.StatusCode.UNAVAILABLE

    def details(self):
        return self._detail

    def __str__(self):
        return f"7 UNAVAILABLE: {self._detail}"


_ONE_FLOW = [
    {
        "srcIP": "10.0.0.1",
        "dstIP": "10.0.0.2",
        "bytes": 100,
        "nodes": [{"device": "SN-REAL"}],
    }
]


class _FakeClient:
    def __init__(self, raw, exc):
        self._raw = raw
        self._exc = exc

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def query(self, dataset, path, *args, **kwargs):
        if self._exc is not None:
            raise self._exc
        return self._raw


@contextmanager
def _connector(raw=None, exc=None):
    def fake_get(_client, dataset, path):
        if exc is not None:
            raise exc
        return raw

    with patch.object(flow_mod, "GRPCClient", lambda **kwargs: _FakeClient(raw, exc)):
        with patch.object(flow_mod, "get", fake_get):
            yield


DD = {"cvp": "cv.example.com:443", "cvtoken": "tok"}


def test_healthy_query_returns_flows_and_no_warning():
    with _connector(raw=_ONE_FLOW):
        rows, warnings = flow_mod.conn_get_flow_data(DD)
    assert len(rows) == 1
    assert rows[0]["src_ip"] == "10.0.0.1"
    assert warnings == []


def test_idle_fabric_returns_no_flows_and_no_warning():
    with _connector(raw=None):
        rows, warnings = flow_mod.conn_get_flow_data(DD)
    assert rows == []
    assert warnings == []


def test_transport_failure_is_reported_separately_from_empty():
    with _connector(exc=_Unavailable()):
        rows, warnings = flow_mod.conn_get_flow_data(DD)
    assert rows == []
    assert warnings == ["flow_query_failed"]


def test_failure_text_never_reaches_the_result():
    with _connector(exc=_Unavailable()):
        with patch.object(flow_member, "env_datadict_from_os", lambda: dict(DD)):
            out = flow_member.flow_get()
    text = repr(out)
    for leak in ("UNAVAILABLE", "Clover/flows", "is not allowed", "RpcError"):
        assert leak not in text


@pytest.mark.parametrize(
    ("exc", "expect_rows"),
    [(_Unavailable(), False), (ValueError("bad raw"), False)],
)
def test_any_query_failure_yields_the_warning_code(exc, expect_rows):
    with _connector(exc=exc):
        rows, warnings = flow_mod.conn_get_flow_data(DD)
    assert rows == []
    assert warnings == ["flow_query_failed"]


def test_flow_get_surfaces_the_warning_in_its_envelope():
    with patch.object(flow_member, "env_datadict_from_os", lambda: dict(DD)):
        with patch.object(
            flow_member,
            "conn_get_flow_data",
            lambda dd, dev=None, idx=None: ([], ["flow_query_failed"]),
        ):
            out = flow_member.flow_get()
    assert out["flows"] == []
    assert out["warnings"] == ["flow_query_failed"]


def test_flow_get_stays_silent_on_a_healthy_idle_fabric():
    with patch.object(flow_member, "env_datadict_from_os", lambda: dict(DD)):
        with patch.object(
            flow_member, "conn_get_flow_data", lambda dd, dev=None, idx=None: ([], [])
        ):
            out = flow_member.flow_get()
    assert out["flows"] == []
    assert "warnings" not in out


def test_flow_get_maps_resolve_exceptions_to_client_error():
    with patch.object(flow_member, "env_datadict_from_os", lambda: dict(DD)):
        with patch.object(
            flow_member,
            "resolve_device_to_serial",
            side_effect=RuntimeError("resolve boom secret"),
        ):
            out = flow_member.flow_get(device_id="leaf1")
    assert out == {"error": "flow_failed"}
    assert "secret" not in repr(out)
    assert "boom" not in repr(out)


def test_flow_get_maps_transport_exceptions_to_client_error():
    with patch.object(flow_member, "env_datadict_from_os", lambda: dict(DD)):
        with patch.object(
            flow_member,
            "conn_get_flow_data",
            side_effect=RuntimeError("transport boom secret"),
        ):
            out = flow_member.flow_get()
    assert out == {"error": "flow_failed"}
    assert "secret" not in repr(out)
