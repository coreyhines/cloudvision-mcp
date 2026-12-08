"""The connector running-config fallback must query de-prefixed device paths.

``create_query`` already scopes ``dataset.name`` to the device serial, so a path
that repeats the serial as its first element returns zero keys on this tenant.
Commit f67f2f0 added ``get_device_path_either`` and migrated interfaces,
overlay and routing, but left ``config_connector`` calling ``get_device_path``
directly with ``[device_id, ...]`` -- guaranteed-empty device paths.

These tests pin the paths the module asks for, plus the one behavior that only
works once a device query can come back non-empty.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from cloudvision.Connector.codec import Wildcard

from cvp_mcp.grpc import config_connector as cc

_CONFIG = "hostname sw1\ninterface Ethernet1\n  switchport mode trunk\n" + ("!" * 60)

_DEVICE_CANDIDATES = [
    "device:Config/running/lines",
    "device:Config/running/lines/*",
    "device:Sysdb/config",
    "device:Sysdb/archive",
    "device:Sysdb/boot",
    "device:Sysdb/devicemgr",
    "device:Sysdb/agents",
    "device:Smash/cli",
    "device:Smash/management",
    "device:Smash/nvram",
]


class _FakeClient:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@contextmanager
def _connector(
    device_rows: dict[str, Any] | None = None,
    *,
    fail_either: bool = False,
):
    """Fake the connector, recording the paths it asks for.

    ``device_seen`` holds the paths handed to ``get_device_path_either``,
    ``analytics_seen`` the analytics-dataset queries. ``device_rows`` is what a
    device query returns; by default every device query comes back empty, the
    shape this tenant produced for a serial-prefixed path.
    """
    device_seen: list[list] = []
    analytics_seen: list[list] = []

    def fake_either(client, device_id, path_elts):
        path = list(path_elts)
        device_seen.append(path)
        if fail_either:
            raise RuntimeError("query blew up")
        return device_rows or {}

    def fake_get(client, dataset, path, dtype="device"):
        assert dataset == "analytics"
        analytics_seen.append(list(path))
        return {}

    with patch.object(cc, "GRPCClient", lambda **kwargs: _FakeClient()):
        with patch.object(cc, "get_device_path_either", side_effect=fake_either):
            with patch.object(cc, "get", fake_get):
                yield device_seen, analytics_seen


def test_every_device_candidate_goes_through_the_prefix_tolerance():
    with _connector() as (device_seen, _analytics_seen):
        cc.connector_fetch_running_config_text({"cvp": "cv:443", "cvtoken": "t"}, "SN1")
    assert len(device_seen) == len(_DEVICE_CANDIDATES), (
        "device candidates bypassed get_device_path_either, the only helper "
        f"that strips a repeated serial; saw {len(device_seen)}"
    )


def test_no_device_candidate_leads_with_the_repeated_serial():
    """``get_device_path_either`` only strips when the serial leads the path."""
    with _connector() as (device_seen, _analytics_seen):
        cc.connector_fetch_running_config_text({"cvp": "cv:443", "cvtoken": "t"}, "SN1")
    assert device_seen, "no device paths were queried"
    for path in device_seen:
        assert path[0] != "SN1", f"serial still leads a device path: {path}"


def test_every_device_candidate_is_still_attempted():
    with _connector():
        _text, tried, _warnings = cc.connector_fetch_running_config_text(
            {"cvp": "cv:443", "cvtoken": "t"}, "SN1"
        )
    assert [t for t in tried if t.startswith("device:")] == _DEVICE_CANDIDATES


def test_analytics_paths_keep_the_serial_in_their_path():
    with _connector() as (_device_seen, analytics_seen):
        cc.connector_fetch_running_config_text({"cvp": "cv:443", "cvtoken": "t"}, "SN1")
    assert len(analytics_seen) == 3
    assert all("SN1" in path for path in analytics_seen)


def test_a_failing_device_candidate_does_not_abort_the_fallback():
    with _connector(fail_either=True) as (device_seen, analytics_seen):
        _text, _tried, _warnings = cc.connector_fetch_running_config_text(
            {"cvp": "cv:443", "cvtoken": "t"}, "SN1"
        )
    assert len(device_seen) == len(_DEVICE_CANDIDATES)
    assert len(analytics_seen) == 3


def test_missing_device_id_short_circuits():
    with _connector() as (device_seen, analytics_seen):
        text, tried, warnings = cc.connector_fetch_running_config_text(
            {"cvp": "cv:443", "cvtoken": "t"}, ""
        )
    assert text is None
    assert tried == []
    assert warnings == ["missing_device_id"]
    assert device_seen == []
    assert analytics_seen == []


def test_wildcard_candidates_are_still_requested():
    with _connector() as (device_seen, _analytics_seen):
        cc.connector_fetch_running_config_text({"cvp": "cv:443", "cvtoken": "t"}, "SN1")
    wildcards = [p for p in device_seen if any(isinstance(e, Wildcard) for e in p)]
    assert wildcards
    for path in wildcards:
        assert path[0] != "SN1"


def test_a_reconstructed_config_blob_reaches_the_caller():
    lines = {
        "Config": {
            "lines": {
                "line-1": {"text": _CONFIG, "next": "line-2", "previous": None},
                "line-2": {"text": "!", "previous": "line-1"},
            }
        }
    }
    with _connector(lines) as (_device_seen, _analytics_seen):
        text, _tried, warnings = cc.connector_fetch_running_config_text(
            {"cvp": "cv:443", "cvtoken": "t"}, "SN1"
        )
    assert text and "hostname sw1" in text
    assert "connector_no_running_config_blob_found" not in warnings
