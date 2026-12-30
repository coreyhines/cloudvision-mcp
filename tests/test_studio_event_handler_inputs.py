"""Tests for the EOS Event Handler root Inputs compare-and-set."""

from __future__ import annotations

import copy
import json
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from cvp_mcp.grpc import studio_event_handler_inputs as evh
from cvp_mcp.grpc.inputs_digest import inputs_sha256
from cvp_mcp.write_access import WRITES_ENV

STUDIO_ID = "studio-eos-event-handler-pkg"
WORKSPACE = "ws-mcp-event-handler-test"
DATADICT = {"cvtoken": "container-token", "cvp": "cvp.example.com", "cert": None}
QUERY = "device:SERIAL0001 OR device:SERIAL0002"
SCRIPT = "sudo bash /mnt/flash/guard.sh"


def _ui_handler(name, command, trigger="on-startup-config"):
    """A handler as the CVP UI stores it, with shell text this tool refuses."""
    return {
        "actionCommand": command,
        "advancedConfig": {},
        "delay": 0,
        "handlerName": name,
        "onCountersConfig": {},
        "onCustomConditionConfig": {},
        "onIntfConfig": {},
        "onLoggingConfig": {},
        "triggerOnConfigDisabled": False,
        "triggerType": trigger,
    }


def _set(query, *handlers):
    return {
        "inputs": {"config": {"eventHandlers": list(handlers)}},
        "tags": {"query": query},
    }


PRE_DOC = {
    "deviceSets": [
        _set("device:*", _ui_handler("config-versioning", "FN=/x; cp $FN $FN.bak")),
        _set("device:SERIAL0001", _ui_handler("by-hand", "python3 /mnt/flash/a.py")),
    ]
}
PRE_SHA = inputs_sha256(PRE_DOC)

ON_LOGGING = {
    "handlerName": "fragGuard",
    "triggerType": "on-logging",
    "actionCommand": SCRIPT,
    "loggingRegex": "Ira: %VRF-6-CREATED:",
    "loggingPollInterval": 10,
    "timeout": 60,
    "timeoutTerminate": True,
    "asynchronous": True,
}
ON_BOOT = {
    "handlerName": "fragGuard",
    "triggerType": "on-boot",
    "actionCommand": SCRIPT,
    "delay": 60,
}


def _upsert(query=QUERY, handler=ON_LOGGING, **changes):
    merged = {**handler, **changes}
    return {
        "op": "upsert_event_handler",
        "query": query,
        "handler": {k: v for k, v in merged.items() if v is not ...},
    }


def _remove(query, name):
    return {"op": "remove_event_handler", "query": query, "handlerName": name}


def _apply(raw_ops, doc=None):
    ops, err = evh.normalize_operations(raw_ops)
    assert err is None, err
    return evh.apply_operations(copy.deepcopy(PRE_DOC if doc is None else doc), ops)


# --- operation validation ---------------------------------------------------


@pytest.mark.parametrize("raw", [None, [], "x", {}])
def test_operations_required(raw):
    _, err = evh.normalize_operations(raw)
    assert err["code"] == "event_handler_operations_required"


def test_operations_too_many():
    _, err = evh.normalize_operations([_upsert()] * 21)
    assert err["code"] == "event_handler_operations_too_many"


@pytest.mark.parametrize(
    "command",
    [
        "",
        None,
        "reboot",
        "bash /tmp/x.sh",
        "bash /mnt/flash/../tmp/x.sh",
        "bash /mnt/flash/dir/x.sh",
        "bash /mnt/flash/.hidden",
        "bash /mnt/flash/x.sh arg",
        "bash /mnt/flash/x.sh; id",
        "bash /mnt/flash/x.sh\nid",
        "bash /mnt/flash/x.sh\n",
        "bash /mnt/flash/$(id)",
        "bash /mnt/flash/`id`",
        "bash -c id",
        "sudo sudo bash /mnt/flash/x.sh",
        "FastCli -p 15 -c 'show version'",
    ],
)
def test_action_may_only_run_one_script_on_flash(command):
    _, err = evh.normalize_operations([_upsert(actionCommand=command)])
    assert err["code"] == "event_handler_operation_invalid"
    assert err["details"]["path"] == "operations[0].handler.actionCommand"


@pytest.mark.parametrize(
    "command", ["bash /mnt/flash/x.sh", SCRIPT, "python3 /mnt/flash/a_b-1.py"]
)
def test_action_accepts_a_script_on_flash(command):
    ops, err = evh.normalize_operations([_upsert(actionCommand=command)])
    assert err is None
    assert ops[0]["handler"]["actionCommand"] == command


@pytest.mark.parametrize(
    "query",
    [
        None,
        "",
        "device:*",
        "*",
        "Campus:one",
        "device:SERIAL0001 OR device:*",
        "device:SERIAL0001 OR Campus:one",
        "device:SERIAL0001 AND device:SERIAL0002",
        "NOT device:SERIAL0001",
        "device:SERIAL0001 ",
        "device:SERIAL0001\n",
    ],
)
@pytest.mark.parametrize("kind", ["upsert", "remove"])
def test_query_must_name_devices(kind, query):
    op = _upsert(query) if kind == "upsert" else _remove(query, "fragGuard")
    _, err = evh.normalize_operations([op])
    assert err["details"]["path"] == "operations[0].query"


@pytest.mark.parametrize(
    "op, path",
    [
        ("x", "operations[0]"),
        ({"op": "nope"}, "operations[0].op"),
        ({"op": ["upsert_event_handler"]}, "operations[0].op"),
        ({**_upsert(), "extra": 1}, "operations[0].extra"),
        ({**_upsert(), "handler": None}, "operations[0].handler"),
        (_upsert(handlerName=...), "operations[0].handler.handlerName"),
        (_upsert(handlerName="a b"), "operations[0].handler.handlerName"),
        (_upsert(handlerName="a\n"), "operations[0].handler.handlerName"),
        (_upsert(triggerType="on-counters"), "operations[0].handler.triggerType"),
        (_upsert(triggerType=["on-boot"]), "operations[0].handler.triggerType"),
        (_upsert(loggingRegex=...), "operations[0].handler.loggingRegex"),
        (_upsert(loggingRegex="a\nreload"), "operations[0].handler.loggingRegex"),
        (_upsert(loggingRegex="a "), "operations[0].handler.loggingRegex"),
        (_upsert(loggingRegex="a" * 201), "operations[0].handler.loggingRegex"),
        (_upsert(loggingPollInterval=0), "operations[0].handler.loggingPollInterval"),
        (
            _upsert(handler=ON_BOOT, loggingRegex="x"),
            "operations[0].handler.loggingRegex",
        ),
        (_upsert(delay=-1), "operations[0].handler.delay"),
        (_upsert(delay=True), "operations[0].handler.delay"),
        (_upsert(timeout="60"), "operations[0].handler.timeout"),
        (_upsert(timeout=3601), "operations[0].handler.timeout"),
        (_upsert(timeout=9), "operations[0].handler.timeout"),
        (_upsert(timeout=...), "operations[0].handler.timeoutTerminate"),
        (_upsert(asynchronous="yes"), "operations[0].handler.asynchronous"),
        (_upsert(repeatInterval=5), "operations[0].handler.repeatInterval"),
        (_remove("device:SERIAL0001", ""), "operations[0].handlerName"),
    ],
)
def test_invalid_operation_reports_its_path(op, path):
    _, err = evh.normalize_operations([op])
    assert err["code"] == "event_handler_operation_invalid"
    assert err["details"]["path"] == path


# --- apply ------------------------------------------------------------------


def test_upsert_creates_device_sets_and_leaves_others_alone():
    boot_query = "device:SERIAL0003"
    after, summary, err = _apply([_upsert(), _upsert(boot_query, ON_BOOT)])
    assert err is None
    assert after["deviceSets"][:2] == PRE_DOC["deviceSets"]
    assert after["deviceSets"][2:] == [
        _set(
            QUERY,
            {
                "handlerName": "fragGuard",
                "triggerType": "on-logging",
                "actionCommand": SCRIPT,
                "advancedConfig": {
                    "timeout": 60,
                    "timeoutTerminate": True,
                    "asynchronous": True,
                },
                "onCountersConfig": {},
                "onCustomConditionConfig": {},
                "onIntfConfig": {},
                "onLoggingConfig": {
                    "loggingRegex": "Ira: %VRF-6-CREATED:",
                    "loggingPollInterval": 10,
                },
                "triggerOnConfigDisabled": False,
            },
        ),
        _set(
            boot_query,
            {**_ui_handler("fragGuard", SCRIPT, "on-boot"), "delay": 60},
        ),
    ]
    assert summary["added"] == [f"{QUERY}: fragGuard", f"{boot_query}: fragGuard"]
    assert summary["replaced"] == summary["removed"] == []
    assert len(summary["warnings"]) == 1 and "2 device sets" in summary["warnings"][0]


def test_upsert_appends_to_and_replaces_in_an_existing_set():
    query = "device:SERIAL0001"
    after, summary, err = _apply([_upsert(query)])
    assert err is None and summary["added"] == [f"{query}: fragGuard"]
    names = [
        h["handlerName"]
        for h in after["deviceSets"][1]["inputs"]["config"]["eventHandlers"]
    ]
    assert names == ["by-hand", "fragGuard"]
    again, summary, err = _apply([_upsert(query, ON_BOOT)], after)
    assert err is None and summary["replaced"] == [f"{query}: fragGuard"]
    handlers = again["deviceSets"][1]["inputs"]["config"]["eventHandlers"]
    assert [h["triggerType"] for h in handlers] == ["on-startup-config", "on-boot"]


@pytest.mark.parametrize("inputs", [None, {}, {"config": None}, {"config": {}}])
def test_upsert_fills_an_empty_device_set(inputs):
    doc = {"deviceSets": [{"inputs": inputs, "tags": {"query": QUERY}}]}
    after, _, err = _apply([_upsert()], doc)
    assert err is None and len(after["deviceSets"]) == 1
    handlers = after["deviceSets"][0]["inputs"]["config"]["eventHandlers"]
    assert [h["handlerName"] for h in handlers] == ["fragGuard"]


def test_remove_drops_the_handler_and_an_emptied_set():
    after, _, _ = _apply([_upsert("device:SERIAL0001")])
    after, summary, err = _apply([_remove("device:SERIAL0001", "fragGuard")], after)
    assert err is None and after == PRE_DOC
    assert summary["removed"] == ["device:SERIAL0001: fragGuard"]
    after, _, err = _apply([_remove("device:SERIAL0001", "by-hand")])
    assert err is None and after["deviceSets"] == PRE_DOC["deviceSets"][:1]


@pytest.mark.parametrize(
    "op",
    [_remove("device:SERIAL0001", "missing"), _remove("device:SERIAL0009", "by-hand")],
)
def test_remove_unknown_refuses(op):
    _, _, err = _apply([op])
    assert err["code"] == "event_handler_not_found"


def test_ambiguous_targets_refuse():
    twice = {"deviceSets": [_set(QUERY), _set(QUERY)]}
    assert _apply([_upsert()], twice)[2]["code"] == "event_handler_device_set_ambiguous"
    handler = _ui_handler("fragGuard", "x")
    doubled = {"deviceSets": [_set(QUERY, handler, handler)]}
    for op in (_upsert(), _remove(QUERY, "fragGuard")):
        assert _apply([op], doubled)[2]["code"] == "event_handler_name_ambiguous"


@pytest.mark.parametrize(
    "doc",
    [
        {"deviceSets": {}},
        {"deviceSets": ["x"]},
        {"deviceSets": [{"inputs": "x", "tags": {}}]},
        {"deviceSets": [{"inputs": {"config": []}, "tags": {}}]},
        {"deviceSets": [{"inputs": {"config": {"eventHandlers": ["x"]}}}]},
        {"deviceSets": [{"inputs": {}, "tags": "x"}]},
    ],
)
def test_unexpected_document_refuses(doc):
    assert _apply([_upsert()], doc)[2]["code"] == "event_handler_document_unexpected"


# --- the whole call ---------------------------------------------------------


@pytest.fixture(autouse=True)
def _writes_on(monkeypatch):
    monkeypatch.setenv(WRITES_ENV, "1")


@contextmanager
def _mocked(document=None):
    studio_env = {
        "coverage": "full",
        # The live studio reports its package name here, not a boolean.
        "object": {
            "studio_id": STUDIO_ID,
            "immutable": None,
            "from_package": "eos-event-handler-pkg:0.0.13",
        },
        "warnings": [],
    }
    row = {
        "key": {"studioId": STUDIO_ID, "workspaceId": "", "path": {}},
        "inputs": json.dumps(PRE_DOC if document is None else document),
    }
    workspace = {
        "value": {
            "key": {"workspaceId": WORKSPACE},
            "state": "WORKSPACE_STATE_PENDING",
        }
    }
    with (
        patch(
            "cvp_mcp.grpc.studios.get_json_with_bearer",
            return_value=(workspace, None),
        ),
        patch("cvp_mcp.grpc.studio_crud.get_cvp_studio", return_value=studio_env),
        patch(
            "cvp_mcp.grpc.studios_write.get_ndjson_all_values_with_bearer",
            return_value=([row], None, []),
        ),
        patch("urllib.request.urlopen") as urlopen,
    ):
        resp = urlopen.return_value.__enter__.return_value
        resp.read.return_value = json.dumps({"value": {}, "time": "t"}).encode()
        yield urlopen


def _call(operations, *, expected=PRE_SHA, confirm=False, token=None, ws=WORKSPACE):
    return evh.set_cvp_event_handler_inputs(
        DATADICT,
        ws,
        expected,
        copy.deepcopy(operations),
        confirm=confirm,
        preview_token_value=token,
    )


def _code(result):
    return result["object"]["error"]["code"]


def test_preview_then_confirm_posts_once():
    with _mocked() as urlopen:
        preview = _call([_upsert()])["object"]
        assert preview["outcome"] == "preview"
        assert preview["entries_added"] == [f"{QUERY}: fragGuard"]
        urlopen.assert_not_called()
        done = _call([_upsert()], confirm=True, token=preview["preview_token"])
        assert done["object"]["outcome"] == "accepted"
        assert urlopen.call_count == 1
        body = json.loads(urlopen.call_args.args[0].data)
    assert body["key"] == {
        "studioId": STUDIO_ID,
        "workspaceId": WORKSPACE,
        "path": {"values": []},
    }
    written = json.loads(body["inputs"])
    assert written["deviceSets"][:2] == PRE_DOC["deviceSets"]
    assert len(written["deviceSets"]) == 3


def test_packaged_studio_needs_the_explicit_exception(monkeypatch):
    monkeypatch.setattr(evh._CAS_CONFIG, "packaged_ok", False)
    with _mocked() as urlopen:
        assert _code(_call([_upsert()])) == "studio_from_package"
        urlopen.assert_not_called()


def test_token_is_bound_to_the_operations():
    with _mocked() as urlopen:
        token = _call([_upsert()])["object"]["preview_token"]
        other = [_upsert(actionCommand="bash /mnt/flash/other.sh")]
        assert "error" in _call(other, confirm=True, token=token)["object"]
        assert _code(_call([_upsert()], confirm=True)) == "preview_required"
        urlopen.assert_not_called()


def test_refusals_before_any_write(monkeypatch):
    with _mocked() as urlopen:
        assert _code(_call([_upsert()], expected="0" * 64)) == "inputs_digest_mismatch"
        assert _code(_call([_upsert()], expected="x")) == (
            "expected_inputs_sha256_required"
        )
        assert "error" in _call([_upsert()], ws="builtin-x")["object"]
        assert _code(_call([_upsert(loggingRegex="reload now")])) == (
            "disruptive_content_forbidden"
        )
        monkeypatch.delenv(WRITES_ENV)
        assert _code(_call([_upsert()])) == "writes_disabled"
        urlopen.assert_not_called()
