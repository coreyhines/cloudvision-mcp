"""Tests for the Phase 2.3 MSS Service root Inputs CAS (bucket M).

HTTP is mocked at the boundary, the same way as the 2.0 / 2.1 write tests: the
workspace GET through ``studios.get_json_with_bearer``, the studio GET through
``studio_crud.get_cvp_studio``, the Inputs/all read through
``studios_write.get_ndjson_all_values_with_bearer`` and the mutating POST
through ``urllib.request.urlopen``. Every refusal asserts no POST was made.

The fixture is the live **post-change** mainline root row captured 2026-09-02
(after the rogue-DHCP change controls). ``_pre_document`` strips those entries
back out so the worked example can be replayed against the "before" state and
proven to reproduce the fixture byte-for-byte (after canonicalisation).

``inputs_mss_service_root_operations_invented.json`` is a small invented
document, not a capture. It carries ``sourcesOperation`` /
``destinationsOperation`` on every rule.
"""

from __future__ import annotations

import copy
import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from cvp_mcp.grpc import studio_mss_inputs as mss
from cvp_mcp.grpc.inputs_digest import inputs_sha256
from cvp_mcp.write_access import WRITES_ENV

FIXTURE_PATH = (
    Path(__file__).parent / "fixtures" / "inputs_mss_service_root_2026-09-02.json"
)
FIXTURE = json.loads(FIXTURE_PATH.read_text())
POST_DOC = FIXTURE["inputs"]
POST_SHA = inputs_sha256(POST_DOC)

OPS_FIXTURE_PATH = (
    Path(__file__).parent
    / "fixtures"
    / "inputs_mss_service_root_operations_invented.json"
)
OPS_FIXTURE = json.loads(OPS_FIXTURE_PATH.read_text())
OPS_DOC = OPS_FIXTURE["inputs"]
OPS_SHA = inputs_sha256(OPS_DOC)

STUDIO_ID = "studio-mss-service"
WORKSPACE = "ws-mcp-mss-test-20260902-abcd1234"
DATADICT = {"cvtoken": "container-token", "cvp": "cvp.example.com", "cert": None}

PDU_GROUP = "pdu4-trendnet"
PDU_SERVICES = ("dhcp-server-replies", "dhcp-server-port", "dns-server-port")
PDU_RULES = ("drop-dhcp-from-pdu4", "drop-dhcp-to-pdu4", "drop-dns-to-pdu4")


@pytest.fixture(autouse=True)
def _writes_on(monkeypatch):
    monkeypatch.setenv(WRITES_ENV, "1")


# --- documents --------------------------------------------------------------


def _pre_document() -> dict:
    """The fixture with the 2026-09-02 change removed."""
    doc = copy.deepcopy(POST_DOC)
    doc["staticGroups"] = [g for g in doc["staticGroups"] if g["name"] != PDU_GROUP]
    doc["services"] = [s for s in doc["services"] if s["name"] not in PDU_SERVICES]
    doc["rules"] = [r for r in doc["rules"] if r["name"] not in PDU_RULES]
    doc["policies"][0]["policyRules"] = ["monitor"]
    return doc


PRE_DOC = _pre_document()
PRE_SHA = inputs_sha256(PRE_DOC)


def _entry(collection: str, name: str, document: dict = POST_DOC) -> dict:
    for item in document[collection]:
        if item["name"] == name:
            return copy.deepcopy(item)
    raise KeyError(f"{collection}:{name}")


def _worked_example_ops() -> list[dict]:
    """Spec §D.7, regenerated from the fixture (entries exactly as stored)."""
    ops = [
        {
            "op": "upsert",
            "collection": "staticGroups",
            "entry": _entry("staticGroups", PDU_GROUP),
        }
    ]
    ops += [
        {"op": "upsert", "collection": "services", "entry": _entry("services", n)}
        for n in PDU_SERVICES
    ]
    ops += [
        {"op": "upsert", "collection": "rules", "entry": _entry("rules", n)}
        for n in PDU_RULES
    ]
    ops.append(
        {
            "op": "set_policy_rules",
            "policy": "POL1",
            "policy_rules": [*PDU_RULES, "monitor"],
        }
    )
    return ops


def _rule(
    name="t-rule",
    action="drop",
    sources=("<any>",),
    destinations=(PDU_GROUP,),
    services=("dhcp-server-port",),
    **extra,
):
    rule = {
        "name": name,
        "action": action,
        "sources": list(sources),
        "destinations": list(destinations),
        "services": list(services),
        "packet": "any",
        "direction": True,
        "monitorName": "ztx-7230",
    }
    rule.update(extra)
    return rule


def _group(name="t-group", members=("10.0.3.9/32",)):
    return {"name": name, "membership": {"members": list(members)}}


def _service(
    name="t-svc", protocol="udp", sourceports="all", destinationports="123", **extra
):
    config = {
        "protocol": protocol,
        "sourceports": sourceports,
        "destinationports": destinationports,
    }
    config.update(extra)
    return {"name": name, "protocols": "TCP/UDP", "configurations": [config]}


# --- mocks ------------------------------------------------------------------


def _row(workspace_id: str, document: dict) -> dict:
    return {
        "key": {"studioId": STUDIO_ID, "workspaceId": workspace_id, "path": {}},
        "inputs": json.dumps(document),
    }


def _workspace_value(state="WORKSPACE_STATE_PENDING"):
    return {
        "value": {
            "key": {"workspaceId": WORKSPACE},
            "displayName": "mss test",
            "state": state,
        },
        "time": "2026-09-02T20:00:00Z",
    }


def _studio_env(*, immutable=None, from_package=None):
    return {
        "coverage": "full",
        "object": {
            "studio_id": STUDIO_ID,
            "immutable": immutable,
            "from_package": from_package,
        },
        "warnings": [],
    }


STUDIO_404 = {"coverage": "none", "object": None, "warnings": ["http_error:404"]}
STUDIO_500 = {"coverage": "none", "object": None, "warnings": ["http_error:500"]}


@contextmanager
def _mocked(*, workspace=None, studio=None, rows=None, nd_warnings=(), nd_err=None):
    """``rows`` is the Inputs/all stream (default: mainline = post-change fixture)."""
    if workspace is None:
        ws_result = (_workspace_value(), None)
    elif workspace == ("missing",):
        ws_result = (None, "http_error:404")
    elif isinstance(workspace, tuple) and workspace[0] == "error":
        ws_result = (None, workspace[1])
    else:
        ws_result = (workspace, None)

    if studio is None:
        studio_kwargs = {"return_value": _studio_env()}
    elif isinstance(studio, list):
        studio_kwargs = {"side_effect": studio}
    else:
        studio_kwargs = {"return_value": studio}

    stream = [_row("", POST_DOC)] if rows is None else list(rows)
    nd_result = (None if nd_err else stream, nd_err, list(nd_warnings))

    with (
        patch(
            "cvp_mcp.grpc.studios.get_json_with_bearer", return_value=ws_result
        ) as get_ws,
        patch("cvp_mcp.grpc.studio_crud.get_cvp_studio", **studio_kwargs) as get_studio,
        patch(
            "cvp_mcp.grpc.studios_write.get_ndjson_all_values_with_bearer",
            return_value=nd_result,
        ) as get_inputs,
        patch("urllib.request.urlopen") as urlopen,
    ):
        resp = urlopen.return_value.__enter__.return_value
        resp.read.return_value = json.dumps(
            {"value": {}, "time": "2026-09-02T20:05:00Z"}
        ).encode()
        yield {
            "workspace_get": get_ws,
            "studio_get": get_studio,
            "inputs_get": get_inputs,
            "urlopen": urlopen,
        }


def _obj(env):
    return env["object"]


def _code(env):
    return _obj(env)["error"]["code"]


def _details(env):
    return _obj(env)["error"]["details"]


def _posted_body(urlopen):
    return json.loads(urlopen.call_args[0][0].data.decode())


def _call(
    operations, *, expected=POST_SHA, confirm=False, token=None, workspace_id=WORKSPACE
):
    return mss.set_cvp_mss_policy_inputs(
        DATADICT,
        workspace_id,
        expected,
        operations,
        confirm=confirm,
        preview_token_value=token,
    )


def _refused_no_http(env, code, mocks):
    assert _obj(env)["outcome"] == "refused", env
    assert _code(env) == code, env
    assert env["coverage"] == "none"
    mocks["urlopen"].assert_not_called()


# --- the worked example round-trips the live change --------------------------


def test_worked_example_reproduces_post_change_fixture():
    with _mocked(rows=[_row("", PRE_DOC)]) as mocks:
        env = _call(_worked_example_ops(), expected=PRE_SHA)
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    assert obj["dry_run"] is True
    assert obj["before_sha256"] == PRE_SHA
    assert obj["after_sha256"] == POST_SHA, "ops must reproduce what the UI wrote"
    assert obj["operations_applied"] == 8
    assert obj["changed_leaves"] == 4
    assert obj["changed_leaf_paths"] == [
        "$.policies[0].policyRules",
        "$.rules",
        "$.services",
        "$.staticGroups",
    ]
    assert len(obj["entries_added"]) == 7
    assert obj["entries_replaced"] == ["policies:POL1"]
    assert obj["entries_removed"] == []
    assert env["warnings"] == []
    assert obj["posted_at_root"] is True
    assert obj["disruptive"] is False
    assert obj["request_body"]["key"] == {
        "studioId": STUDIO_ID,
        "workspaceId": WORKSPACE,
        "path": {"values": []},
    }
    assert json.loads(obj["request_body"]["inputs"]) == POST_DOC
    assert obj["preview_token"]
    mocks["urlopen"].assert_not_called()


def test_fixture_hidden_mappers_do_not_reference_the_change():
    """Spec §D.0 stop condition, pinned so a re-capture cannot silently flip it."""
    hidden = {k: v for k, v in POST_DOC.items() if k.startswith("hidden")}
    text = json.dumps(hidden)
    assert PDU_GROUP not in text
    assert not any(name in text for name in PDU_RULES + PDU_SERVICES)


# --- gates before HTTP --------------------------------------------------------


def test_writes_disabled_refuses_before_any_get(monkeypatch):
    monkeypatch.delenv(WRITES_ENV, raising=False)
    with _mocked() as mocks:
        env = _call(_worked_example_ops())
    _refused_no_http(env, "writes_disabled", mocks)
    mocks["workspace_get"].assert_not_called()
    mocks["inputs_get"].assert_not_called()


@pytest.mark.parametrize(
    ("workspace_id", "code"),
    [
        ("", "workspace_id_required"),
        ("builtin-x", "builtin_workspace_forbidden"),
        ("ws-other", "invalid_workspace_id"),
    ],
)
def test_workspace_id_rules(workspace_id, code):
    with _mocked() as mocks:
        env = _call(_worked_example_ops(), workspace_id=workspace_id)
    _refused_no_http(env, code, mocks)
    mocks["workspace_get"].assert_not_called()


@pytest.mark.parametrize(
    "expected", [None, "", "abc", "A" * 64, POST_SHA[:63], POST_SHA.upper()]
)
def test_malformed_digest_refuses_before_http(expected):
    with _mocked() as mocks:
        env = _call(_worked_example_ops(), expected=expected)
    _refused_no_http(env, "expected_inputs_sha256_required", mocks)
    mocks["workspace_get"].assert_not_called()


@pytest.mark.parametrize("operations", [None, [], "upsert", {}])
def test_empty_operations_required(operations):
    with _mocked() as mocks:
        env = _call(operations)
    _refused_no_http(env, "mss_operations_required", mocks)
    mocks["workspace_get"].assert_not_called()


def test_too_many_operations():
    ops = [
        {"op": "upsert", "collection": "staticGroups", "entry": _group(f"g{i}")}
        for i in range(21)
    ]
    with _mocked() as mocks:
        env = _call(ops)
    _refused_no_http(env, "mss_operations_too_many", mocks)
    assert _details(env)["count"] == 21


def test_collection_not_allowed():
    ops = [{"op": "upsert", "collection": "securityDomains", "entry": {"name": "x"}}]
    with _mocked() as mocks:
        env = _call(ops)
    _refused_no_http(env, "mss_collection_not_allowed", mocks)
    mocks["workspace_get"].assert_not_called()


def test_unknown_op_and_missing_fields_are_invalid_with_path():
    with _mocked() as mocks:
        env = _call([{"op": "replace", "collection": "rules", "entry": _rule()}])
    _refused_no_http(env, "mss_operation_invalid", mocks)
    assert _details(env)["path"] == "operations[0].op"

    with _mocked() as mocks:
        env = _call([{"op": "upsert", "collection": "rules"}])
    _refused_no_http(env, "mss_operation_invalid", mocks)
    assert _details(env)["path"] == "operations[0].entry"


def test_lint_runs_on_operations_before_http():
    ops = [
        {
            "op": "upsert",
            "collection": "policies",
            "entry": {
                "name": "POL1",
                "description": "please shutdown it",
                "policyRules": ["monitor"],
            },
        }
    ]
    with _mocked() as mocks:
        env = _call(ops)
    _refused_no_http(env, "disruptive_content_forbidden", mocks)
    assert "shutdown" in _details(env)["matched"]
    mocks["workspace_get"].assert_not_called()


def test_lint_ignores_pre_existing_text_in_untouched_leaves():
    doctored = copy.deepcopy(POST_DOC)
    doctored["acceptedGroups"][0]["name"] = "AGNI-CH-shutdown-lab"
    benign = [{"op": "upsert", "collection": "staticGroups", "entry": _group()}]
    with _mocked(rows=[_row("", doctored)]) as mocks:
        env = _call(benign, expected=inputs_sha256(doctored))
    assert _obj(env)["outcome"] == "preview", env
    mocks["urlopen"].assert_not_called()


# --- entry schema -------------------------------------------------------------


@pytest.mark.parametrize(
    ("collection", "entry", "path_suffix"),
    [
        (
            "staticGroups",
            {**_group(), "staticExceptionList": []},
            ".entry.staticExceptionList",
        ),
        (
            "staticGroups",
            _group(members=("10.0.3.9/33",)),
            ".entry.membership.members[0]",
        ),
        (
            "staticGroups",
            _group(members=("0.0.0.0/0",)),
            ".entry.membership.members[0]",
        ),
        ("staticGroups", _group(members=("::/0",)), ".entry.membership.members[0]"),
        ("staticGroups", _group(members=()), ".entry.membership.members"),
        ("staticGroups", _group(name="<any>"), ".entry.name"),
        ("staticGroups", _group(name=" spaced"), ".entry.name"),
        (
            "services",
            _service(destinationports="70000"),
            ".entry.configurations[0].destinationports",
        ),
        (
            "services",
            _service(sourceports="9-3"),
            ".entry.configurations[0].sourceports",
        ),
        ("services", _service(protocol="gre"), ".entry.configurations[0].protocol"),
        ("services", _service(icmpTypes="300"), ".entry.configurations[0].icmpTypes"),
        ("services", {**_service(), "protocols": "GRE"}, ".entry.protocols"),
        ("services", {**_service(), "extra": 1}, ".entry.extra"),
        ("rules", _rule(action="deny"), ".entry.action"),
        ("rules", _rule(direction="both"), ".entry.direction"),
        ("rules", _rule(packet="ip"), ".entry.packet"),
        ("rules", _rule(sources=()), ".entry.sources"),
        ("rules", {**_rule(), "description": "x"}, ".entry.description"),
        (
            "rules",
            {**_rule(), "sourcesOperation": "both"},
            ".entry.sourcesOperation",
        ),
        (
            "rules",
            {**_rule(), "destinationsOperation": "BOTH"},
            ".entry.destinationsOperation",
        ),
        (
            "rules",
            {**_rule(), "sourcesOperation": ["intersection"]},
            ".entry.sourcesOperation",
        ),
        (
            "rules",
            {**_rule(), "destinationsOperation": 1},
            ".entry.destinationsOperation",
        ),
        (
            "policies",
            {"name": "POL1", "policyRules": ["monitor"], "vrf": "x"},
            ".entry.vrf",
        ),
        (
            "policies",
            {"name": "POL1", "policyRules": ["monitor", "monitor"]},
            ".entry.policyRules[1]",
        ),
        ("policies", {"name": "POL1", "policyRules": []}, ".entry.policyRules"),
    ],
)
def test_entry_schema_violations_refuse_with_path(collection, entry, path_suffix):
    with _mocked() as mocks:
        env = _call([{"op": "upsert", "collection": collection, "entry": entry}])
    _refused_no_http(env, "mss_operation_invalid", mocks)
    assert _details(env)["path"] == f"operations[0]{path_suffix}", _details(env)
    mocks["workspace_get"].assert_not_called()


def test_port_grammar_accepts_ranges_and_lists():
    ops = [
        {
            "op": "upsert",
            "collection": "services",
            "entry": _service(destinationports="53,5353,6000-6010"),
        }
    ]
    with _mocked() as mocks:
        env = _call(ops)
    assert _obj(env)["outcome"] == "preview", env
    mocks["urlopen"].assert_not_called()


# --- preflight ------------------------------------------------------------------


def test_workspace_missing_and_errors():
    with _mocked(workspace=("missing",)) as mocks:
        env = _call(_worked_example_ops())
    _refused_no_http(env, "workspace_not_found", mocks)
    mocks["inputs_get"].assert_not_called()

    with _mocked(workspace=("error", "http_error:503")) as mocks:
        env = _call(_worked_example_ops())
    _refused_no_http(env, "workspace_read_failed", mocks)

    with _mocked(
        workspace=_workspace_value(state="WORKSPACE_STATE_SUBMITTED")
    ) as mocks:
        env = _call(_worked_example_ops())
    _refused_no_http(env, "workspace_not_pending", mocks)

    with _mocked(workspace=_workspace_value(state="")) as mocks:
        env = _call(_worked_example_ops())
    _refused_no_http(env, "workspace_state_unknown", mocks)


def test_studio_overlay_then_mainline_404_only():
    with _mocked(studio=[STUDIO_404, _studio_env()]) as mocks:
        env = _call([{"op": "upsert", "collection": "staticGroups", "entry": _group()}])
    assert _obj(env)["outcome"] == "preview", env
    assert mocks["studio_get"].call_count == 2

    with _mocked(studio=[STUDIO_500, _studio_env()]) as mocks:
        env = _call([{"op": "upsert", "collection": "staticGroups", "entry": _group()}])
    _refused_no_http(env, "preflight_failed", mocks)
    assert mocks["studio_get"].call_count == 1, "non-404 must not fall through"
    mocks["inputs_get"].assert_not_called()

    with _mocked(studio=[STUDIO_404, STUDIO_404]) as mocks:
        env = _call([{"op": "upsert", "collection": "staticGroups", "entry": _group()}])
    _refused_no_http(env, "preflight_failed", mocks)


@pytest.mark.parametrize(
    ("flag", "code"),
    [("immutable", "studio_immutable"), ("from_package", "studio_from_package")],
)
def test_studio_flags_refuse(flag, code):
    with _mocked(studio=_studio_env(**{flag: True})) as mocks:
        env = _call(_worked_example_ops())
    _refused_no_http(env, code, mocks)
    mocks["inputs_get"].assert_not_called()


@pytest.mark.parametrize(
    "warning", ["truncated_to_96000000", "ndjson_skip_invalid_line:3"]
)
def test_incomplete_inputs_stream_fails_closed(warning):
    with _mocked(nd_warnings=[warning]) as mocks:
        env = _call(_worked_example_ops())
    _refused_no_http(env, "preflight_failed", mocks)
    mocks["inputs_get"].assert_called_once()
    assert "root Inputs document" in _obj(env)["error"]["message"]


def test_inputs_read_error_fails_closed():
    with _mocked(nd_err="http_error:502") as mocks:
        env = _call(_worked_example_ops())
    _refused_no_http(env, "preflight_failed", mocks)


def test_missing_root_row_is_unresolved():
    with _mocked(rows=[]) as mocks:
        env = _call(_worked_example_ops())
    _refused_no_http(env, "inputs_path_unresolved", mocks)


# --- digest CAS ---------------------------------------------------------------


def test_digest_mismatch_reports_current_and_source():
    with _mocked(rows=[_row("", POST_DOC)]) as mocks:
        env = _call(_worked_example_ops(), expected=PRE_SHA)
    _refused_no_http(env, "inputs_digest_mismatch", mocks)
    assert _details(env)["current_inputs_sha256"] == POST_SHA
    assert _details(env)["inputs_source_workspace_id"] == ""


def test_overlay_row_preferred_over_mainline():
    with _mocked(rows=[_row("", POST_DOC), _row(WORKSPACE, PRE_DOC)]) as mocks:
        env = _call(_worked_example_ops(), expected=PRE_SHA)
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    assert obj["inputs_source_workspace_id"] == WORKSPACE
    assert obj["before_sha256"] == PRE_SHA
    mocks["urlopen"].assert_not_called()


def test_other_draft_overlay_is_ignored():
    with _mocked(
        rows=[_row("", POST_DOC), _row("ws-mcp-someone-else", PRE_DOC)]
    ) as mocks:
        env = _call(_worked_example_ops(), expected=PRE_SHA)
    _refused_no_http(env, "inputs_digest_mismatch", mocks)


# --- apply / result --------------------------------------------------------------


def test_upsert_replace_yields_nested_paths():
    ops = [
        {
            "op": "upsert",
            "collection": "staticGroups",
            "entry": _group("trogdor", ("10.0.8.81/32",)),
        }
    ]
    with _mocked() as mocks:
        env = _call(ops)
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    assert obj["entries_replaced"] == ["staticGroups:trogdor"]
    assert obj["changed_leaf_paths"] == ["$.staticGroups[0].membership.members[0]"]
    mocks["urlopen"].assert_not_called()


def test_remove_unreferenced_group_and_service():
    ops = [
        {"op": "remove", "collection": "staticGroups", "name": "laptops"},
        {"op": "remove", "collection": "services", "name": "rtsp-554"},
    ]
    with _mocked() as mocks:
        env = _call(ops)
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    assert obj["entries_removed"] == ["staticGroups:laptops", "services:rtsp-554"]
    assert sorted(obj["changed_leaf_paths"]) == ["$.services", "$.staticGroups"]
    mocks["urlopen"].assert_not_called()


def test_remove_missing_entry():
    with _mocked() as mocks:
        env = _call([{"op": "remove", "collection": "rules", "name": "nope"}])
    _refused_no_http(env, "mss_entry_not_found", mocks)


def test_remove_referenced_group_names_the_rule():
    with _mocked() as mocks:
        env = _call([{"op": "remove", "collection": "staticGroups", "name": PDU_GROUP}])
    _refused_no_http(env, "mss_reference_unresolved", mocks)
    referrers = {u["referrer"] for u in _details(env)["unresolved"]}
    assert "rules:drop-dhcp-from-pdu4" in referrers


def test_remove_rule_still_in_policy_names_the_policy():
    with _mocked() as mocks:
        env = _call(
            [{"op": "remove", "collection": "rules", "name": "drop-dns-to-pdu4"}]
        )
    _refused_no_http(env, "mss_reference_unresolved", mocks)
    assert _details(env)["unresolved"][0]["referrer"] == "policies:POL1"


def test_rule_referencing_unknown_service():
    with _mocked() as mocks:
        env = _call(
            [
                {
                    "op": "upsert",
                    "collection": "rules",
                    "entry": _rule(services=("nope",)),
                }
            ]
        )
    _refused_no_http(env, "mss_reference_unresolved", mocks)
    assert _details(env)["unresolved"][0] == {
        "referrer": "rules:t-rule",
        "field": "services",
        "missing": "nope",
    }


def test_rule_may_reference_agni_group():
    ops = [
        {
            "op": "upsert",
            "collection": "rules",
            "entry": _rule(sources=("AGNI-CH-printers",)),
        }
    ]
    with _mocked() as mocks:
        env = _call(ops)
    assert _obj(env)["outcome"] == "preview", env
    mocks["urlopen"].assert_not_called()


def test_static_group_may_not_collide_with_agni_group():
    ops = [
        {
            "op": "upsert",
            "collection": "staticGroups",
            "entry": _group("AGNI-CH-printers"),
        }
    ]
    with _mocked() as mocks:
        env = _call(ops)
    _refused_no_http(env, "mss_operation_invalid", mocks)
    assert _details(env)["path"] == "operations[0].entry.name"
    assert _details(env)["reason"] == "collides with acceptedGroups"
    mocks["workspace_get"].assert_called_once()


def test_unknown_monitor_name_is_invalid():
    with _mocked() as mocks:
        env = _call(
            [
                {
                    "op": "upsert",
                    "collection": "rules",
                    "entry": _rule(monitorName="ghost"),
                }
            ]
        )
    _refused_no_http(env, "mss_operation_invalid", mocks)
    assert _details(env)["monitorName"] == "ghost"
    assert _details(env)["path"] == "operations[0].entry.monitorName"


def test_policies_upsert_existing_ok_new_refused_remove_refused():
    with _mocked() as mocks:
        env = _call(
            [
                {
                    "op": "upsert",
                    "collection": "policies",
                    "entry": {
                        "name": "POL1",
                        "description": "dhcp guard",
                        "policyRules": ["monitor"],
                    },
                }
            ]
        )
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    assert obj["entries_replaced"] == ["policies:POL1"]
    mocks["urlopen"].assert_not_called()

    with _mocked() as mocks:
        env = _call(
            [
                {
                    "op": "upsert",
                    "collection": "policies",
                    "entry": {"name": "POL2", "policyRules": ["monitor"]},
                }
            ]
        )
    _refused_no_http(env, "mss_entry_not_found", mocks)

    with _mocked() as mocks:
        env = _call([{"op": "remove", "collection": "policies", "name": "POL1"}])
    _refused_no_http(env, "mss_operation_invalid", mocks)
    mocks["workspace_get"].assert_not_called()


def test_set_policy_rules_errors():
    with _mocked() as mocks:
        env = _call(
            [
                {
                    "op": "set_policy_rules",
                    "policy": "POL1",
                    "policy_rules": ["monitor", "ghost"],
                }
            ]
        )
    _refused_no_http(env, "mss_reference_unresolved", mocks)

    with _mocked() as mocks:
        env = _call(
            [
                {
                    "op": "set_policy_rules",
                    "policy": "POL1",
                    "policy_rules": ["monitor", "monitor"],
                }
            ]
        )
    _refused_no_http(env, "mss_operation_invalid", mocks)

    with _mocked() as mocks:
        env = _call([{"op": "set_policy_rules", "policy": "POL1", "policy_rules": []}])
    _refused_no_http(env, "mss_operation_invalid", mocks)

    with _mocked() as mocks:
        env = _call(
            [{"op": "set_policy_rules", "policy": "POL9", "policy_rules": ["monitor"]}]
        )
    _refused_no_http(env, "mss_entry_not_found", mocks)


def test_drop_all_any_is_too_broad():
    with _mocked() as mocks:
        env = _call(
            [
                {
                    "op": "upsert",
                    "collection": "rules",
                    "entry": _rule(destinations=("<any>",), services=("<any>",)),
                }
            ]
        )
    _refused_no_http(env, "mss_rule_too_broad", mocks)
    assert _details(env)["rule"] == "t-rule"

    monitor_as_drop = _entry("rules", "monitor")
    monitor_as_drop["action"] = "drop"
    with _mocked() as mocks:
        env = _call([{"op": "upsert", "collection": "rules", "entry": monitor_as_drop}])
    _refused_no_http(env, "mss_rule_too_broad", mocks)


def test_drop_with_any_endpoints_warns_only_for_touched_rule():
    ops = [
        {
            "op": "upsert",
            "collection": "rules",
            "entry": _rule(
                "drop-dns-everywhere",
                destinations=("<any>",),
                services=("dns-server-port",),
            ),
        }
    ]
    with _mocked() as mocks:
        env = _call(ops)
    assert _obj(env)["outcome"] == "preview", env
    assert env["warnings"] == ["mss_rule_broad:drop-dns-everywhere"]
    mocks["urlopen"].assert_not_called()

    # The broad rule now exists on "mainline"; an unrelated edit must not nag.
    doc = copy.deepcopy(POST_DOC)
    doc["rules"].append(
        _rule(
            "drop-dns-everywhere",
            destinations=("<any>",),
            services=("dns-server-port",),
        )
    )
    with _mocked(rows=[_row("", doc)]) as mocks:
        env = _call(
            [{"op": "upsert", "collection": "staticGroups", "entry": _group()}],
            expected=inputs_sha256(doc),
        )
    assert env["warnings"] == []


def test_forward_all_before_drop_warns_shadowed():
    ops = [
        {
            "op": "set_policy_rules",
            "policy": "POL1",
            "policy_rules": ["monitor", *PDU_RULES],
        }
    ]
    with _mocked() as mocks:
        env = _call(ops)
    assert _obj(env)["outcome"] == "preview", env
    assert env["warnings"] == ["mss_rule_shadowed:POL1:monitor"]
    mocks["urlopen"].assert_not_called()


def test_noop_ops_warn_unchanged():
    ops = [
        {
            "op": "upsert",
            "collection": "staticGroups",
            "entry": _entry("staticGroups", "trogdor"),
        }
    ]
    with _mocked() as mocks:
        env = _call(ops)
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    assert obj["changed_leaves"] == 0
    assert obj["before_sha256"] == obj["after_sha256"] == POST_SHA
    assert "inputs_unchanged" in env["warnings"]
    mocks["urlopen"].assert_not_called()


def test_applier_touching_out_of_scope_key_is_caught(monkeypatch):
    real = mss._apply_operations

    def leaky(document, operations):
        after, summary, error = real(document, operations)
        after["securityDomains"] = []
        return after, summary, error

    monkeypatch.setattr(mss, "_apply_operations", leaky)
    with _mocked() as mocks:
        env = _call([{"op": "upsert", "collection": "staticGroups", "entry": _group()}])
    _refused_no_http(env, "tree_diff_outside_mss_scope", mocks)
    assert _details(env)["outside"] == ["$.securityDomains"]


# --- preview token and confirm -----------------------------------------------------


def test_confirm_requires_matching_token_and_posts_once():
    ops = _worked_example_ops()
    with _mocked(rows=[_row("", PRE_DOC)]) as mocks:
        preview = _call(ops, expected=PRE_SHA)
    token = _obj(preview)["preview_token"]

    with _mocked(rows=[_row("", PRE_DOC)]) as mocks:
        env = _call(ops, expected=PRE_SHA, confirm=True)
    _refused_no_http(env, "preview_required", mocks)

    with _mocked(rows=[_row("", PRE_DOC)]) as mocks:
        env = _call(ops, expected=PRE_SHA, confirm=True, token="deadbeef")
    _refused_no_http(env, "preview_required", mocks)

    with _mocked(rows=[_row("", PRE_DOC)]) as mocks:
        env = _call(ops, expected=PRE_SHA, confirm=True, token=token)
    obj = _obj(env)
    assert obj["outcome"] == "accepted", env
    assert obj["dry_run"] is False
    assert obj["resource_time"] == "2026-09-02T20:05:00Z"
    assert obj["next_action"].startswith("build_cvp_workspace")
    assert mocks["urlopen"].call_count == 1
    body = _posted_body(mocks["urlopen"])
    assert body["key"] == {
        "studioId": STUDIO_ID,
        "workspaceId": WORKSPACE,
        "path": {"values": []},
    }
    assert isinstance(body["inputs"], str)
    posted = json.loads(body["inputs"])
    assert posted == POST_DOC
    assert list(posted.keys()) == list(PRE_DOC.keys()), "wire key order preserved"
    assert (
        mocks["urlopen"]
        .call_args[0][0]
        .full_url.endswith("/api/resources/studio/v1/InputsConfig")
    )


def test_token_replay_with_altered_operations_refused():
    with _mocked(rows=[_row("", PRE_DOC)]):
        preview = _call(_worked_example_ops(), expected=PRE_SHA)
    token = _obj(preview)["preview_token"]
    altered = _worked_example_ops()
    altered[0]["entry"]["membership"]["members"] = ["10.0.3.0/24"]
    with _mocked(rows=[_row("", PRE_DOC)]) as mocks:
        env = _call(altered, expected=PRE_SHA, confirm=True, token=token)
    _refused_no_http(env, "preview_required", mocks)


def test_mainline_changed_between_preview_and_confirm():
    ops = [{"op": "upsert", "collection": "staticGroups", "entry": _group()}]
    with _mocked(rows=[_row("", PRE_DOC)]):
        preview = _call(ops, expected=PRE_SHA)
    token = _obj(preview)["preview_token"]
    with _mocked(rows=[_row("", POST_DOC)]) as mocks:
        env = _call(ops, expected=PRE_SHA, confirm=True, token=token)
    _refused_no_http(env, "inputs_digest_mismatch", mocks)


def test_post_failure_is_resource_write_failed():
    ops = [{"op": "upsert", "collection": "staticGroups", "entry": _group()}]
    with _mocked():
        token = _obj(_call(ops))["preview_token"]
    with (
        _mocked() as mocks,
        patch(
            "cvp_mcp.grpc.studio_root_cas.post_resource_config",
            return_value=(None, "http_error:500"),
        ),
    ):
        env = _call(ops, confirm=True, token=token)
    assert _code(env) == "resource_write_failed"
    mocks["urlopen"].assert_not_called()


# --- document shape (silent-failure review) ---------------------------------


def _doc_with(**overrides):
    doc = copy.deepcopy(POST_DOC)
    doc.update(overrides)
    return doc


@pytest.mark.parametrize(
    ("overrides", "path"),
    [
        ({"services": {"legacy": "map"}}, "$.services"),
        ({"rules": "x"}, "$.rules"),
        ({"rules": [*POST_DOC["rules"], "garbage"]}, "$.rules[4].name"),
        (
            {"rules": [*POST_DOC["rules"], {**_rule("r9"), "name": {"value": "r9"}}]},
            "$.rules[4].name",
        ),
        (
            {"rules": [*POST_DOC["rules"], {**_rule("r9"), "sources": "<any>"}]},
            "$.rules[4].sources",
        ),
        (
            {"rules": [*POST_DOC["rules"], {**_rule("r9"), "monitorName": ["m"]}]},
            "$.rules[4].monitorName",
        ),
        ({"rules": [*POST_DOC["rules"], _rule("monitor")]}, "$.rules[4].name"),
        (
            {"policies": [{"name": "POL1", "policyRules": "monitor"}]},
            "$.policies[0].policyRules",
        ),
        ({"acceptedGroups": [{"name": 3}]}, "$.acceptedGroups[0].name"),
        ({"monitorObjects": "ztx"}, "$.monitorObjects"),
    ],
)
def test_malformed_wire_document_is_refused_not_rewritten(overrides, path):
    doc = _doc_with(**overrides)
    if "staticGroups" in doc:
        doc.pop("__never__", None)
    with _mocked(rows=[_row("", doc)]) as mocks:
        env = _call(
            [{"op": "upsert", "collection": "staticGroups", "entry": _group()}],
            expected=inputs_sha256(doc),
        )
    _refused_no_http(env, "mss_document_malformed", mocks)
    assert _details(env)["path"] == path, _details(env)
    assert _details(env)["inputs_source_workspace_id"] == ""


def test_missing_writable_collection_is_refused():
    doc = _doc_with()
    del doc["policies"]
    with _mocked(rows=[_row("", doc)]) as mocks:
        env = _call(
            [{"op": "upsert", "collection": "staticGroups", "entry": _group()}],
            expected=inputs_sha256(doc),
        )
    _refused_no_http(env, "mss_document_malformed", mocks)
    assert _details(env)["path"] == "$.policies"


def test_duplicate_rule_names_cannot_hide_a_fabric_drop():
    """Two rules named ``r``: dict-by-name would keep the harmless one."""
    doc = _doc_with(
        rules=[
            *POST_DOC["rules"],
            _rule("r", destinations=("<any>",), services=("<any>",)),
            _rule("r", action="forward"),
        ]
    )
    with _mocked(rows=[_row("", doc)]) as mocks:
        env = _call(
            [{"op": "upsert", "collection": "staticGroups", "entry": _group()}],
            expected=inputs_sha256(doc),
        )
    _refused_no_http(env, "mss_document_malformed", mocks)
    assert "duplicate" in _details(env)["reason"]


def test_pre_existing_empty_policy_blocks_only_edits_that_touch_it():
    doc = _doc_with(
        policies=[*POST_DOC["policies"], {"name": "POL2", "policyRules": []}]
    )
    sha = inputs_sha256(doc)
    with _mocked(rows=[_row("", doc)]) as mocks:
        env = _call(
            [{"op": "upsert", "collection": "staticGroups", "entry": _group()}],
            expected=sha,
        )
    assert _obj(env)["outcome"] == "preview", env
    mocks["urlopen"].assert_not_called()

    with _mocked(rows=[_row("", doc)]) as mocks:
        env = _call(
            [
                {
                    "op": "upsert",
                    "collection": "policies",
                    "entry": {"name": "POL2", "description": "x", "policyRules": []},
                }
            ],
            expected=sha,
        )
    _refused_no_http(env, "mss_operation_invalid", mocks)


@pytest.mark.parametrize(
    "operations",
    [
        [{"op": ["upsert"], "collection": "rules", "entry": _rule()}],
        [{"op": "upsert", "collection": ["rules"], "entry": _rule()}],
        [{"op": "upsert", "collection": "rules", "entry": _rule(action=["drop"])}],
        [
            {
                "op": "upsert",
                "collection": "services",
                "entry": {**_service(), "protocols": {"a": 1}},
            }
        ],
        [
            {
                "op": "upsert",
                "collection": "services",
                "entry": _service(protocol={"x": 1}),
            }
        ],
        ["upsert"],
    ],
)
def test_unhashable_or_wrong_typed_values_refuse_not_crash(operations):
    with _mocked() as mocks:
        env = _call(operations)
    assert _code(env) in ("mss_operation_invalid", "mss_collection_not_allowed"), env
    assert env["coverage"] == "none"
    mocks["workspace_get"].assert_not_called()
    mocks["urlopen"].assert_not_called()


@pytest.mark.parametrize(
    ("collection", "entry", "path_suffix"),
    [
        ("rules", _rule(sources=(" <ANY> ",)), ".entry.sources[0]"),
        ("rules", _rule(sources=("<ANY>",)), ".entry.sources[0]"),
        ("staticGroups", _group(name="<ANY>"), ".entry.name"),
        ("staticGroups", _group(name=""), ".entry.name"),
        (
            "staticGroups",
            {"name": "x", "membership": "10.0.0.1/32"},
            ".entry.membership",
        ),
        (
            "services",
            _service(destinationports=" 80 , 443 "),
            ".entry.configurations[0].destinationports",
        ),
        (
            "services",
            _service(destinationports=67),
            ".entry.configurations[0].destinationports",
        ),
        (
            "services",
            _service(destinationports="67-"),
            ".entry.configurations[0].destinationports",
        ),
        ("services", {**_service(), "configurations": []}, ".entry.configurations"),
        ("rules", _rule(monitorName=""), ".entry.monitorName"),
        (
            "policies",
            {"name": "POL1", "policyRules": ["<any>"]},
            ".entry.policyRules[0]",
        ),
        (
            "policies",
            {"name": "POL1", "description": 3, "policyRules": ["monitor"]},
            ".entry.description",
        ),
    ],
)
def test_more_schema_edges_refuse_with_path(collection, entry, path_suffix):
    with _mocked() as mocks:
        env = _call([{"op": "upsert", "collection": collection, "entry": entry}])
    _refused_no_http(env, "mss_operation_invalid", mocks)
    assert _details(env)["path"] == f"operations[0]{path_suffix}", _details(env)
    mocks["workspace_get"].assert_not_called()


def test_icmp_all_and_exact_any_are_accepted():
    ops = [
        {
            "op": "upsert",
            "collection": "services",
            "entry": _service(protocol="icmp", icmpTypes="all"),
        },
        {
            "op": "upsert",
            "collection": "rules",
            "entry": _rule(
                "r-any",
                sources=("<any>",),
                destinations=("trogdor",),
                services=("<any>",),
            ),
        },
    ]
    with _mocked() as mocks:
        env = _call(ops)
    assert _obj(env)["outcome"] == "preview", env
    mocks["urlopen"].assert_not_called()


# --- test-analyst pins ---------------------------------------------------------


def test_digest_from_mainline_refused_when_overlay_exists():
    """§D.9 step 4: the operator must re-read with the draft id once an overlay exists."""
    with _mocked(rows=[_row("", POST_DOC), _row(WORKSPACE, PRE_DOC)]) as mocks:
        env = _call(_worked_example_ops(), expected=POST_SHA)
    _refused_no_http(env, "inputs_digest_mismatch", mocks)
    assert _details(env)["inputs_source_workspace_id"] == WORKSPACE
    assert _details(env)["current_inputs_sha256"] == PRE_SHA


def test_lint_refuses_ops_even_when_document_already_contains_the_word():
    doctored = _doc_with()
    doctored["acceptedGroups"][0]["name"] = "AGNI-CH-shutdown-lab"
    ops = [
        {
            "op": "upsert",
            "collection": "policies",
            "entry": {
                "name": "POL1",
                "description": "shutdown",
                "policyRules": ["monitor"],
            },
        }
    ]
    with _mocked(rows=[_row("", doctored)]) as mocks:
        env = _call(ops, expected=inputs_sha256(doctored))
    _refused_no_http(env, "disruptive_content_forbidden", mocks)
    mocks["workspace_get"].assert_not_called()


def test_preview_token_binds_after_digest_and_normalized_operations():
    from cvp_mcp.write_access import preview_token

    ops = _worked_example_ops()
    with _mocked(rows=[_row("", PRE_DOC)]):
        env = _call(ops, expected=PRE_SHA)
    expected_token = preview_token(
        mss.TOOL_NAME,
        {
            "studio_id": STUDIO_ID,
            "workspace_id": WORKSPACE,
            "expected_inputs_sha256": PRE_SHA,
            "operations": mss._normalize_operations(ops)[0],
            "after_sha256": POST_SHA,
        },
    )
    assert _obj(env)["preview_token"] == expected_token


def test_token_is_bound_to_workspace_id():
    ops = [{"op": "upsert", "collection": "staticGroups", "entry": _group()}]
    with _mocked():
        token = _obj(_call(ops))["preview_token"]
    other = "ws-mcp-other-20260902-ffffffff"
    other_ws = _workspace_value()
    other_ws["value"]["key"]["workspaceId"] = other
    with _mocked(workspace=other_ws) as mocks:
        env = _call(ops, confirm=True, token=token, workspace_id=other)
    _refused_no_http(env, "preview_required", mocks)


@pytest.mark.parametrize(
    "raw_inputs", [json.dumps([1, 2]), "{not json", json.dumps("str")]
)
def test_root_row_not_an_object_is_unresolved(raw_inputs):
    row = {
        "key": {"studioId": STUDIO_ID, "workspaceId": "", "path": {}},
        "inputs": raw_inputs,
    }
    with _mocked(rows=[row]) as mocks:
        env = _call(_worked_example_ops())
    _refused_no_http(env, "inputs_path_unresolved", mocks)
    assert "inputs_source_workspace_id" in _details(env)


def test_accepted_envelope_shape_and_warnings_carried():
    ops = [
        {
            "op": "upsert",
            "collection": "rules",
            "entry": _rule(
                "drop-dns-everywhere",
                destinations=("<any>",),
                services=("dns-server-port",),
            ),
        }
    ]
    with _mocked():
        token = _obj(_call(ops))["preview_token"]
    with _mocked() as mocks:
        env = _call(ops, confirm=True, token=token)
    obj = _obj(env)
    assert obj["outcome"] == "accepted", env
    assert "preview_token" not in obj
    body = _posted_body(mocks["urlopen"])
    assert set(body) == {"key", "inputs"}
    assert obj["request_body"] == body
    assert env["warnings"] == ["mss_rule_broad:drop-dns-everywhere"]


def test_same_name_twice_in_one_call_last_wins_and_is_listed_once():
    ops = [
        {
            "op": "upsert",
            "collection": "staticGroups",
            "entry": _group(members=("10.0.3.9/32",)),
        },
        {
            "op": "upsert",
            "collection": "staticGroups",
            "entry": _group(members=("10.0.3.10/32",)),
        },
    ]
    with _mocked() as mocks:
        env = _call(ops)
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    posted = json.loads(obj["request_body"]["inputs"])
    matches = [g for g in posted["staticGroups"] if g["name"] == "t-group"]
    assert matches == [_group(members=("10.0.3.10/32",))]
    assert obj["entries_added"] == ["staticGroups:t-group"]
    assert obj["entries_replaced"] == []
    mocks["urlopen"].assert_not_called()


def test_missing_credentials_refuse_before_any_get():
    with _mocked() as mocks:
        env = mss.set_cvp_mss_policy_inputs(
            {"cvtoken": "", "cvp": "cvp.example.com", "cert": None},
            WORKSPACE,
            POST_SHA,
            [{"op": "upsert", "collection": "staticGroups", "entry": _group()}],
        )
    _refused_no_http(env, "preflight_failed", mocks)
    mocks["workspace_get"].assert_not_called()


def test_reorder_policy_then_remove_rule_in_one_call():
    ops = [
        {
            "op": "set_policy_rules",
            "policy": "POL1",
            "policy_rules": ["drop-dhcp-from-pdu4", "drop-dhcp-to-pdu4", "monitor"],
        },
        {"op": "remove", "collection": "rules", "name": "drop-dns-to-pdu4"},
    ]
    for order in (ops, list(reversed(ops))):
        with _mocked() as mocks:
            env = _call(order)
        obj = _obj(env)
        assert obj["outcome"] == "preview", env
        assert obj["entries_removed"] == ["rules:drop-dns-to-pdu4"]
        assert obj["entries_replaced"] == ["policies:POL1"]
        assert obj["changed_leaf_paths"] == ["$.policies[0].policyRules", "$.rules"]
        mocks["urlopen"].assert_not_called()


def test_services_and_rules_upsert_replace_yield_nested_paths():
    rtsp = _entry("services", "rtsp-554")
    rtsp["configurations"][0]["destinationports"] = "554,8554"
    drop_dns = _entry("rules", "drop-dns-to-pdu4")
    drop_dns["direction"] = False
    ops = [
        {"op": "upsert", "collection": "services", "entry": rtsp},
        {"op": "upsert", "collection": "rules", "entry": drop_dns},
    ]
    with _mocked() as mocks:
        env = _call(ops)
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    assert obj["entries_replaced"] == ["services:rtsp-554", "rules:drop-dns-to-pdu4"]
    assert obj["changed_leaf_paths"] == [
        "$.rules[3].direction",
        "$.services[4].configurations[0].destinationports",
    ]
    mocks["urlopen"].assert_not_called()


def test_studio_and_workspace_warnings_reach_the_preview_envelope():
    with _mocked(studio=[STUDIO_404, _studio_env()]) as mocks:
        env = _call([{"op": "upsert", "collection": "staticGroups", "entry": _group()}])
    assert _obj(env)["outcome"] == "preview", env
    assert "http_error:404" in env["warnings"]
    mocks["urlopen"].assert_not_called()


def test_post_transport_failure_through_real_helper():
    ops = [{"op": "upsert", "collection": "staticGroups", "entry": _group()}]
    with _mocked():
        token = _obj(_call(ops))["preview_token"]
    with _mocked() as mocks:
        mocks["urlopen"].side_effect = OSError("boom")
        env = _call(ops, confirm=True, token=token)
    assert _obj(env)["outcome"] == "refused"
    assert _code(env) == "resource_write_failed"
    assert _details(env)["reason"]
    assert mocks["urlopen"].call_count == 1


# --- hostile-review bypasses ------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "path_suffix"),
    [
        (_rule(sources=("<any>", "trogdor")), ".entry.sources"),
        (_rule(sources=("<any>", "<any>")), ".entry.sources[1]"),
        (_rule(sources=("trogdor", "trogdor")), ".entry.sources[1]"),
        (_rule(services=("<any>", "http")), ".entry.services"),
    ],
)
def test_any_must_stand_alone_and_references_are_distinct(entry, path_suffix):
    with _mocked() as mocks:
        env = _call([{"op": "upsert", "collection": "rules", "entry": entry}])
    _refused_no_http(env, "mss_operation_invalid", mocks)
    assert _details(env)["path"] == f"operations[0]{path_suffix}", _details(env)
    mocks["workspace_get"].assert_not_called()


def test_monitor_rewritten_as_drop_with_padded_any_is_too_broad():
    """The hostile-review repro: ``["<any>", "trogdor"]`` is still any."""
    doc = _doc_with(
        rules=[
            *POST_DOC["rules"],
            _rule("wide", destinations=("<any>",), services=("<any>",)),
        ]
    )
    doc["rules"][-1]["sources"] = ["<any>", "trogdor"]  # bypass the op validator
    sha = inputs_sha256(doc)
    # Untouched pre-existing: surfaced, not blocking.
    with _mocked(rows=[_row("", doc)]) as mocks:
        env = _call(
            [{"op": "upsert", "collection": "staticGroups", "entry": _group()}],
            expected=sha,
        )
    assert _obj(env)["outcome"] == "preview", env
    assert env["warnings"] == ["mss_rule_too_broad_existing:wide"]
    mocks["urlopen"].assert_not_called()
    # Touched: refused.
    with _mocked(rows=[_row("", doc)]) as mocks:
        env = _call(
            [
                {
                    "op": "upsert",
                    "collection": "rules",
                    "entry": _rule(
                        "wide", destinations=("<any>",), services=("<any>",)
                    ),
                }
            ],
            expected=sha,
        )
    _refused_no_http(env, "mss_rule_too_broad", mocks)


@pytest.mark.parametrize(
    ("members", "path_suffix"),
    [
        (("0.0.0.0/1", "128.0.0.0/1"), ".entry.membership.members"),
        (("::/1", "8000::/1"), ".entry.membership.members"),
        (("0.0.0.0/2", "64.0.0.0/2", "128.0.0.0/1"), ".entry.membership.members"),
        (("10.0.3.4/8",), ".entry.membership.members[0]"),
        ((" 10.0.3.4/32",), ".entry.membership.members[0]"),
    ],
)
def test_group_cannot_cover_the_address_space_or_carry_host_bits(members, path_suffix):
    with _mocked() as mocks:
        env = _call(
            [
                {
                    "op": "upsert",
                    "collection": "staticGroups",
                    "entry": _group(members=members),
                }
            ]
        )
    _refused_no_http(env, "mss_operation_invalid", mocks)
    assert _details(env)["path"] == f"operations[0]{path_suffix}", _details(env)


def test_wide_group_warns_but_is_allowed():
    with _mocked() as mocks:
        env = _call(
            [
                {
                    "op": "upsert",
                    "collection": "staticGroups",
                    "entry": _group(members=("10.0.0.0/16",)),
                }
            ]
        )
    assert _obj(env)["outcome"] == "preview", env
    assert env["warnings"] == ["mss_group_broad:t-group:10.0.0.0/16"]
    mocks["urlopen"].assert_not_called()

    with _mocked() as mocks:
        env = _call(
            [
                {
                    "op": "upsert",
                    "collection": "staticGroups",
                    "entry": _group(members=("10.0.3.0/24", "2001:db8::/64")),
                }
            ]
        )
    assert env["warnings"] == []


def test_upsert_merges_and_preserves_keys_the_op_does_not_name():
    # POL1 has ``description: null`` on the wire; an upsert without it keeps it.
    ops = [
        {
            "op": "upsert",
            "collection": "policies",
            "entry": {
                "name": "POL1",
                "policyRules": POST_DOC["policies"][0]["policyRules"],
            },
        }
    ]
    with _mocked() as mocks:
        env = _call(ops)
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    assert obj["changed_leaves"] == 0
    assert "inputs_unchanged" in env["warnings"]
    posted = json.loads(obj["request_body"]["inputs"])
    assert "description" in posted["policies"][0]

    # Forward-compat: a key CVP adds later survives an upsert of that entry.
    doc = _doc_with()
    doc["rules"][0]["sequence"] = 7
    monitor = _entry("rules", "monitor")
    monitor["direction"] = False
    with _mocked(rows=[_row("", doc)]) as mocks:
        env = _call(
            [{"op": "upsert", "collection": "rules", "entry": monitor}],
            expected=inputs_sha256(doc),
        )
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    assert obj["changed_leaf_paths"] == ["$.rules[0].direction"]
    assert json.loads(obj["request_body"]["inputs"])["rules"][0]["sequence"] == 7
    mocks["urlopen"].assert_not_called()


def test_fixture_entries_use_only_allowlisted_keys():
    """Fails the day a live re-capture grows a key §D.4 does not know."""
    allowed = {
        "staticGroups": mss._GROUP_KEYS,
        "services": mss._SERVICE_KEYS,
        "rules": mss._RULE_KEYS,
        "policies": mss._POLICY_KEYS,
    }
    for collection, keys in allowed.items():
        for entry in POST_DOC[collection]:
            assert set(entry) <= keys, (collection, entry["name"], set(entry) - keys)
    for service in POST_DOC["services"]:
        for config in service["configurations"]:
            assert set(config) <= mss._SERVICE_CONFIG_KEYS


def _ops_rule(
    name="t-rule",
    action="forward",
    sources=("app-servers",),
    destinations=("db-clients",),
    services=("https",),
    **extra,
):
    rule = {
        "name": name,
        "action": action,
        "sources": list(sources),
        "destinations": list(destinations),
        "services": list(services),
        "packet": "any",
        "direction": True,
    }
    rule.update(extra)
    return rule


def _call_ops(operations, *, document=None, confirm=False, token=None):
    doc = OPS_DOC if document is None else document
    return mss.set_cvp_mss_policy_inputs(
        DATADICT,
        WORKSPACE,
        inputs_sha256(doc),
        operations,
        confirm=confirm,
        preview_token_value=token,
    )


def test_invented_operations_fixture_is_not_claimed_as_a_capture():
    assert "Invented" in OPS_FIXTURE["note"]
    assert "capture" in OPS_FIXTURE["note"]
    for rule in OPS_DOC["rules"]:
        assert rule["sourcesOperation"] == "intersection"
        assert rule["destinationsOperation"] == "intersection"


def test_rule_operations_union_and_intersection_are_accepted():
    ops = [
        {
            "op": "upsert",
            "collection": "rules",
            "entry": _rule(
                sourcesOperation="union", destinationsOperation="intersection"
            ),
        }
    ]
    with _mocked() as mocks:
        env = _call(ops)
    assert _obj(env)["outcome"] == "preview", env
    posted = json.loads(_obj(env)["request_body"]["inputs"])
    written = next(r for r in posted["rules"] if r["name"] == "t-rule")
    assert written["sourcesOperation"] == "union"
    assert written["destinationsOperation"] == "intersection"
    mocks["urlopen"].assert_not_called()


@pytest.mark.parametrize("field", ["sourcesOperation", "destinationsOperation"])
def test_rule_operation_wrong_value_names_path_and_allowed_values(field):
    with _mocked() as mocks:
        env = _call(
            [
                {
                    "op": "upsert",
                    "collection": "rules",
                    "entry": {**_rule(), field: "both"},
                }
            ]
        )
    _refused_no_http(env, "mss_operation_invalid", mocks)
    assert _details(env)["path"] == f"operations[0].entry.{field}"
    assert "union" in _details(env)["reason"]
    assert "intersection" in _details(env)["reason"]
    mocks["workspace_get"].assert_not_called()


def test_replace_rule_keeps_stored_operations_when_omitted():
    document = copy.deepcopy(OPS_DOC)
    document["rules"][0]["sourcesOperation"] = "union"
    entry = copy.deepcopy(document["rules"][0])
    entry["direction"] = False
    del entry["sourcesOperation"]
    del entry["destinationsOperation"]
    with _mocked(rows=[_row("", document)]) as mocks:
        env = _call_ops(
            [{"op": "upsert", "collection": "rules", "entry": entry}], document=document
        )
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    posted = json.loads(obj["request_body"]["inputs"])
    written = next(r for r in posted["rules"] if r["name"] == "allow-app-db")
    assert written["sourcesOperation"] == "union"
    assert written["destinationsOperation"] == "intersection"
    assert written["direction"] is False
    mocks["urlopen"].assert_not_called()


def test_stored_null_operation_with_several_groups_is_refused():
    document = copy.deepcopy(OPS_DOC)
    document["rules"][0]["sourcesOperation"] = None
    entry = copy.deepcopy(document["rules"][0])
    del entry["sourcesOperation"]
    with _mocked(rows=[_row("", document)]):
        env = _call_ops(
            [{"op": "upsert", "collection": "rules", "entry": entry}],
            document=document,
        )
    assert _details(env)["path"] == "operations[0].entry.sourcesOperation"


def test_rule_without_operations_gets_no_mapper_warning():
    document = copy.deepcopy(OPS_DOC)
    for rule in document["rules"]:
        del rule["sourcesOperation"]
        del rule["destinationsOperation"]
    entry = _ops_rule(sources=("app-servers", "dns-clients"))
    with _mocked(rows=[_row("", document)]):
        env = _call_ops(
            [{"op": "upsert", "collection": "rules", "entry": entry}],
            document=document,
        )
    assert _obj(env)["outcome"] == "preview", env
    assert not any("mapper_missing" in w for w in env["warnings"])


def test_operation_from_an_earlier_step_counts_for_the_next_one():
    document = copy.deepcopy(OPS_DOC)
    for rule in document["rules"]:
        del rule["sourcesOperation"]
        del rule["destinationsOperation"]
    ops = [
        {"op": "upsert", "collection": "rules", "entry": entry}
        for entry in (
            _ops_rule("first", sourcesOperation="union"),
            _ops_rule("second"),
        )
    ]
    with _mocked(rows=[_row("", document)]):
        env = _call_ops(ops, document=document)
    posted = json.loads(_obj(env)["request_body"]["inputs"])
    second = next(r for r in posted["rules"] if r["name"] == "second")
    assert second["sourcesOperation"] == "intersection"


def test_replace_rule_overwrites_operation_when_caller_gives_one():
    entry = copy.deepcopy(OPS_DOC["rules"][0])
    entry["sourcesOperation"] = "union"
    with _mocked(rows=[_row("", OPS_DOC)]) as mocks:
        env = _call_ops([{"op": "upsert", "collection": "rules", "entry": entry}])
    posted = json.loads(_obj(env)["request_body"]["inputs"])
    written = next(r for r in posted["rules"] if r["name"] == "allow-app-db")
    assert written["sourcesOperation"] == "union"
    assert written["destinationsOperation"] == "intersection"
    mocks["urlopen"].assert_not_called()


def test_new_rule_fills_intersection_when_each_side_has_at_most_one_group():
    ops = [{"op": "upsert", "collection": "rules", "entry": _ops_rule()}]
    with _mocked(rows=[_row("", OPS_DOC)]) as mocks:
        env = _call_ops(ops)
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    posted = json.loads(obj["request_body"]["inputs"])
    written = next(r for r in posted["rules"] if r["name"] == "t-rule")
    assert written["sourcesOperation"] == "intersection"
    assert written["destinationsOperation"] == "intersection"
    assert (
        "mss_rule_operation_filled:t-rule:sourcesOperation:intersection"
        in env["warnings"]
    )
    assert (
        "mss_rule_operation_filled:t-rule:destinationsOperation:intersection"
        in env["warnings"]
    )
    mocks["urlopen"].assert_not_called()


def test_first_rule_of_an_empty_document_gets_the_operations():
    document = copy.deepcopy(OPS_DOC)
    document["rules"] = []
    document["policies"] = []
    ops = [{"op": "upsert", "collection": "rules", "entry": _ops_rule()}]
    with _mocked(rows=[_row("", document)]):
        env = _call_ops(ops, document=document)
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    written = json.loads(obj["request_body"]["inputs"])["rules"][0]
    assert written["sourcesOperation"] == "intersection"
    assert written["destinationsOperation"] == "intersection"


def test_new_rule_with_several_groups_and_no_operation_is_refused():
    ops = [
        {
            "op": "upsert",
            "collection": "rules",
            "entry": _ops_rule(sources=("app-servers", "dns-clients")),
        }
    ]
    with _mocked(rows=[_row("", OPS_DOC)]) as mocks:
        env = _call_ops(ops)
    _refused_no_http(env, "mss_operation_invalid", mocks)
    assert _details(env)["path"] == "operations[0].entry.sourcesOperation"
    assert "union" in _details(env)["reason"]
    assert "intersection" in _details(env)["reason"]


def test_intersection_with_several_groups_warns_without_mapper_entry():
    ops = [
        {
            "op": "upsert",
            "collection": "rules",
            "entry": _ops_rule(
                sources=("app-servers", "dns-clients"),
                sourcesOperation="intersection",
                destinationsOperation="intersection",
            ),
        }
    ]
    with _mocked(rows=[_row("", OPS_DOC)]) as mocks:
        env = _call_ops(ops)
    assert _obj(env)["outcome"] == "preview", env
    assert (
        "mss_rule_intersection_mapper_missing:t-rule:sourcesOperation"
        in env["warnings"]
    )
    mocks["urlopen"].assert_not_called()


@pytest.mark.parametrize(
    "sources", [("app-servers", "db-clients"), ("db-clients", "app-servers")]
)
def test_intersection_with_matching_mapper_entry_does_not_warn(sources):
    ops = [
        {
            "op": "upsert",
            "collection": "rules",
            "entry": _ops_rule(
                "allow-app-db",
                sources=sources,
                destinations=("app-servers",),
                sourcesOperation="intersection",
                destinationsOperation="intersection",
            ),
        }
    ]
    with _mocked(rows=[_row("", OPS_DOC)]) as mocks:
        env = _call_ops(ops)
    assert _obj(env)["outcome"] == "preview", env
    assert not any(
        w.startswith("mss_rule_intersection_mapper_missing:") for w in env["warnings"]
    )
    mocks["urlopen"].assert_not_called()


def test_union_with_several_groups_does_not_need_mapper():
    ops = [
        {
            "op": "upsert",
            "collection": "rules",
            "entry": _ops_rule(
                sources=("app-servers", "dns-clients"),
                sourcesOperation="union",
                destinationsOperation="intersection",
            ),
        }
    ]
    with _mocked(rows=[_row("", OPS_DOC)]) as mocks:
        env = _call_ops(ops)
    assert _obj(env)["outcome"] == "preview", env
    assert not any(
        w.startswith("mss_rule_intersection_mapper_missing:") for w in env["warnings"]
    )
    mocks["urlopen"].assert_not_called()


def test_operations_document_preview_digest_and_cross_refs_work():
    with _mocked(rows=[_row("", OPS_DOC)]) as mocks:
        env = _call_ops(
            [
                {
                    "op": "upsert",
                    "collection": "staticGroups",
                    "entry": {
                        "name": "app-servers",
                        "membership": {"members": ["192.0.2.10/32"]},
                    },
                }
            ]
        )
    obj = _obj(env)
    assert obj["outcome"] == "preview", env
    assert obj["before_sha256"] == OPS_SHA
    mocks["urlopen"].assert_not_called()

    with _mocked(rows=[_row("", OPS_DOC)]) as mocks:
        env = _call_ops(
            [{"op": "remove", "collection": "staticGroups", "name": "app-servers"}]
        )
    _refused_no_http(env, "mss_reference_unresolved", mocks)


def test_stored_rule_operation_wrong_type_is_malformed():
    doc = copy.deepcopy(OPS_DOC)
    doc["rules"][0]["sourcesOperation"] = ["intersection"]
    with _mocked(rows=[_row("", doc)]) as mocks:
        env = _call_ops(
            [
                {
                    "op": "upsert",
                    "collection": "staticGroups",
                    "entry": {
                        "name": "extra-hosts",
                        "membership": {"members": ["192.0.2.30/32"]},
                    },
                }
            ],
            document=doc,
        )
    _refused_no_http(env, "mss_document_malformed", mocks)
    assert _details(env)["path"] == "$.rules[0].sourcesOperation"


def test_old_capture_rules_without_operations_still_preview():
    ops = [
        {
            "op": "upsert",
            "collection": "rules",
            "entry": _entry("rules", "drop-dns-to-pdu4"),
        }
    ]
    with _mocked() as mocks:
        env = _call(ops)
    assert _obj(env)["outcome"] == "preview", env
    posted = json.loads(_obj(env)["request_body"]["inputs"])
    written = next(r for r in posted["rules"] if r["name"] == "drop-dns-to-pdu4")
    assert "sourcesOperation" not in written
    assert "destinationsOperation" not in written
    mocks["urlopen"].assert_not_called()


def test_invented_fixture_entries_use_only_allowlisted_keys():
    allowed = {
        "staticGroups": mss._GROUP_KEYS,
        "services": mss._SERVICE_KEYS,
        "rules": mss._RULE_KEYS,
        "policies": mss._POLICY_KEYS,
    }
    for collection, keys in allowed.items():
        for entry in OPS_DOC[collection]:
            assert set(entry) <= keys, (collection, entry["name"], set(entry) - keys)
