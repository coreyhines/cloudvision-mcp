"""Every studio ``/all`` read asks the server for only the workspaces it needs."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from cvp_mcp.grpc import uri_fetch
from cvp_mcp.grpc.studio_tags import get_cvp_studio_assigned_tags
from cvp_mcp.grpc.studios import (
    get_cvp_studio_inputs,
    get_cvp_studios,
    search_cvp_studio_templates,
)
from cvp_mcp.grpc.studios_write import _load_root_inputs

_DATADICT = {"cvp": "cvp.example.com:443", "cvtoken": "token", "cert": None}
_MAINLINE = {"key": {"workspaceId": ""}}
_DRAFT = {"key": {"workspaceId": "ws-1"}}


def _row(studio_id: str, workspace_id: str) -> dict:
    return {
        "key": {"studioId": studio_id, "workspaceId": workspace_id},
        "displayName": "needle",
        "inputs": "{}",
        "query": "*",
    }


def _run(call, rows):
    body = "\n".join(json.dumps({"result": {"value": row}}) for row in rows)
    with patch.object(uri_fetch, "_build_opener") as build:
        opened = build.return_value.open
        opened.return_value.__enter__.return_value.read.return_value = body.encode()
        out = call()
    opened.assert_called_once()
    return out, opened.call_args[0][0]


@pytest.mark.parametrize(
    ("resource", "call"),
    [
        ("Studio", lambda ws: get_cvp_studios(_DATADICT, ws)),
        (
            "Studio",
            lambda ws: search_cvp_studio_templates(
                _DATADICT, "needle", workspace_id=ws
            ),
        ),
        ("Inputs", lambda ws: get_cvp_studio_inputs(_DATADICT, "s1", ws)),
        ("Inputs", lambda ws: _load_root_inputs(_DATADICT, ws or "", "s1")),
        ("AssignedTags", lambda ws: get_cvp_studio_assigned_tags(_DATADICT, "s1", ws)),
    ],
    ids=["list", "search", "inputs", "root_inputs", "tags"],
)
@pytest.mark.parametrize(
    ("workspace_id", "expected"),
    [(None, [_MAINLINE]), ("", [_MAINLINE]), ("ws-1", [_MAINLINE, _DRAFT])],
)
def test_all_reads_post_a_workspace_filter(
    resource, call, workspace_id, expected
) -> None:
    rows = [_row("s1", ""), _row("s1", "ws-1")]
    _, request = _run(lambda: call(workspace_id), rows)
    assert request.full_url.endswith(f"/api/resources/studio/v1/{resource}/all")
    # A GET query-string filter is ignored by the server.
    assert request.get_method() == "POST"
    assert request.get_header("Content-type") == "application/json"
    if resource == "Inputs":
        expected = [{"key": {**e["key"], "studioId": "s1"}} for e in expected]
    assert json.loads(request.data) == {"partialEqFilter": expected}


_ALL = "https://cvp.example.com/api/resources/studio/v1/Studio/all"


@pytest.mark.parametrize(
    "bad_filter",
    [
        None,
        [],
        [{}],
        [{"key": {}}],
        [{"key": {"workspaceId": None}}],
        [{"key": {"workspaceID": "ws-1"}}],
        [{"workspaceId": "ws-1"}],
        [{"state": "PENDING"}],
        [{"state": "WORKSPACE_STATE_UNSPECIFIED"}],
        [_MAINLINE, {}],
        [_MAINLINE, {"noSuchField": "x"}],
    ],
)
@pytest.mark.parametrize(
    "uri",
    [_ALL, f"{_ALL}/", f"{_ALL}?partialEqFilter=x", _ALL.replace("/all", "/al%6C")],
)
def test_unfiltered_bulk_read_is_refused_before_it_is_sent(uri, bad_filter) -> None:
    with patch.object(uri_fetch, "_build_opener") as build:
        out = uri_fetch.get_ndjson_all_values_with_bearer(
            uri, "token", cvp_endpoint="cvp.example.com", partial_eq_filter=bad_filter
        )
        single = uri_fetch.get_json_with_bearer(
            uri, "token", cvp_endpoint="cvp.example.com"
        )
    build.assert_not_called()
    assert out == (None, "unfiltered_bulk_read_refused", [])
    assert single == (None, "unfiltered_bulk_read_refused")


def test_bulk_read_filter_cannot_be_left_out() -> None:
    with pytest.raises(TypeError):
        uri_fetch.get_ndjson_all_values_with_bearer(_ALL, "token")


def test_no_new_bulk_read_without_review() -> None:
    """A new ``/all`` URL or studio gRPC client has to be added here on purpose.

    ``Device/all`` does not go through the guarded helper: it is the last
    fallback of a config lookup and the device list is short.
    """
    source = "\n".join(
        p.read_text() for p in (Path(__file__).parents[1] / "cvp_mcp").rglob("*.py")
    )
    assert set(re.findall(r"/api/resources/(\S+?/all)\b", source)) == {
        "inventory/v1/Device/all",
        "studio/v1/AssignedTags/all",
        "studio/v1/Inputs/all",
        "studio/v1/Studio/all",
        "workspace/v1/Workspace/all",
        "workspace/v1/WorkspaceBuildDetails/all",
    }
    assert not re.findall(r"(?:Studio|Inputs|AssignedTags|Workspace)\w*Stub", source)


def test_no_inputs_for_a_studio_is_reported() -> None:
    out, _ = _run(lambda: get_cvp_studio_inputs(_DATADICT, "s1"), [])
    assert (out["coverage"], out["items"]) == ("none", [])
    assert out["warnings"] == ["no_studio_inputs"]


def test_list_and_search_drop_rows_from_other_workspaces() -> None:
    """If the server ignores the filter, other workspaces still stay out."""
    rows = [_row("s1", ""), _row("s1", "ws-1"), _row("s1", "ws-2")]
    for ws, expected in ((None, [""]), ("ws-1", ["", "ws-1"])):
        listed, _ = _run(lambda ws=ws: get_cvp_studios(_DATADICT, ws), rows)
        assert [i["workspace_id"] for i in listed["items"]] == expected
        found, _ = _run(
            lambda ws=ws: search_cvp_studio_templates(
                _DATADICT, "needle", workspace_id=ws
            ),
            rows,
        )
        assert sorted({i["workspace_id"] for i in found["items"]}) == expected


def test_tags_from_other_workspaces_are_not_proof_of_unassigned() -> None:
    out, _ = _run(
        lambda: get_cvp_studio_assigned_tags(_DATADICT, "s1", "ws-1"),
        [_row("s1", "ws-2")],
    )
    assert out["coverage"] == "none"
    assert "assigned_tags_read_failed" in out["warnings"]
