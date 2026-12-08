"""An unparsable event time filter must be reported, never silently dropped.

The schema advertises "ISO start timestamp.", so natural-language input from an
LLM caller is the realistic case. Dropping the bound behind a server-side log
returned the whole retained event history with no user-visible signal.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from arista.time import models as tm

from cvp_mcp.grpc import events


class _Event:
    """Minimal stand-in for a serialized CVP event row."""

    def __init__(self, title: str) -> None:
        self._serialized = {
            "key": {"key": "E1"},
            "timestamp": "2026-12-07T00:00:00Z",
            "severity": "EVENT_SEVERITY_INFO",
            "title": title,
            "description": "",
            "event_type": "",
            "components": None,
            "ack": {},
            "last_updated_time": None,
            "rule_id": "",
        }

    def HasField(self, name: str) -> bool:  # noqa: N802 - proto naming
        return name == "value"

    @property
    def value(self) -> dict[str, Any]:
        return self._serialized


class _FakeStub:
    """Records the request the real ``_stream_events`` builds."""

    def __init__(self, channel: Any, seen: list) -> None:
        self._seen = seen

    def GetAll(self, req, timeout=None):  # noqa: N802 - proto naming
        self._seen.append(req)
        return iter([_Event("link down")])


def _run(**kwargs):
    seen: list = []
    channel = MagicMock()
    with patch.object(events.es, "EventServiceStub", lambda ch: _FakeStub(ch, seen)):
        out = events.grpc_get_cvp_events(channel, **kwargs)
    return out, seen[0] if seen else None


def test_good_iso_bounds_reach_the_request_with_no_warning():
    out, req = _run(start_time="2026-12-06T00:00:00Z", end_time="2026-12-07T00:00:00Z")
    assert req.HasField("time")
    assert req.time.start.ToDatetime().year == 2026
    assert out["warnings"] == []


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"start_time": "last 24 hours"}, ["unrecognized_start_time"]),
        ({"start_time": "2026-13-07T00:00:00Z"}, ["unrecognized_start_time"]),
        ({"end_time": "yesterday"}, ["unrecognized_end_time"]),
        (
            {"start_time": "2026-12-06T00:00:00Z", "end_time": "yesterday"},
            ["unrecognized_end_time"],
        ),
        (
            {"start_time": "last 24 hours", "end_time": "yesterday"},
            ["unrecognized_start_time", "unrecognized_end_time"],
        ),
    ],
)
def test_unparsable_bound_is_reported_and_not_sent(kwargs, expected):
    out, req = _run(**kwargs)
    assert out["warnings"] == expected
    supplied_failed = all(
        f"unrecognized_{side}_time" in expected
        for side, arg in (("start", "start_time"), ("end", "end_time"))
        if kwargs.get(arg)
    )
    if supplied_failed:
        # Every requested side failed: refuse the unbounded stream.
        assert req is None
        assert out["coverage"] == "none"
        return
    assert req is not None
    for side, arg in (("start", "start_time"), ("end", "end_time")):
        if not kwargs.get(arg):
            continue
        sent = f"unrecognized_{side}_time" not in expected
        assert req.time.HasField(side) is sent


def test_one_garbage_bound_does_not_drop_the_good_one():
    """A good start must survive an unparsable end, marked partial."""
    out, req = _run(start_time="2026-12-06T00:00:00Z", end_time="yesterday")
    assert out["warnings"] == ["unrecognized_end_time"]
    assert out["coverage"] == "partial"
    assert req.HasField("time")
    assert req.time.HasField("start")
    assert not req.time.HasField("end")


@pytest.mark.parametrize("value", ["2026-12-07 00:00:00", "2026-12-07T00:00:00+00:00"])
def test_iso_forms_python_accepts_are_not_flagged(value):
    """fromisoformat is permissive on 3.11+; do not warn on input it parses."""
    out, req = _run(start_time=value)
    assert out["warnings"] == []
    assert req.HasField("time")


def test_no_time_filter_at_all_stays_silent():
    out, req = _run()
    assert out["warnings"] == []
    assert not req.HasField("time")


def test_empty_strings_count_as_no_filter():
    out, req = _run(start_time="", end_time="")
    assert out["warnings"] == []
    assert not req.HasField("time")


def test_search_reports_the_same_bound_warnings():
    seen: list = []
    channel = MagicMock()
    with patch.object(events.es, "EventServiceStub", lambda ch: _FakeStub(ch, seen)):
        out = events.grpc_search_cvp_events(channel, "link", start_time="recently")
    assert out["warnings"] == ["unrecognized_start_time"]
    assert out["coverage"] == "none"
    assert seen == []


def test_time_bounds_helper_returns_bounds_plus_warnings():
    bounds, warnings = events._time_bounds("2026-12-06T00:00:00Z", "garbage")
    assert isinstance(bounds, tm.TimeBounds)
    assert bounds.HasField("start")
    assert not bounds.HasField("end")
    assert warnings == ["unrecognized_end_time"]

    bounds, warnings = events._time_bounds(None, None)
    assert bounds is None
    assert warnings == []


def test_unparsable_bound_does_not_leak_exception_text():
    out, _ = _run(start_time="not a timestamp at all")
    for leak in ("ISO 8601", "Traceback", "DatetimeInputError", "ValueError"):
        assert leak not in repr(out)
