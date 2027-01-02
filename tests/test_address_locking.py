"""Address-locking CAS on one access-interface ``eosCli`` leaf.

Invented locators only. HTTP is mocked the same way as ``test_studios_write``.
"""

import json
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from cvp_mcp.grpc import studios_write
from cvp_mcp.grpc.inputs_digest import inputs_sha256
from cvp_mcp.write_access import WRITES_ENV, preview_token

STUDIO_ID = studios_write.ACCESS_INTERFACE_STUDIO_ID
WORKSPACE = "ws-mcp-lock-20270102-abcd1234"
DEVICE = "SN-TEST-0001"
INTERFACE = "Ethernet3"
LOCATOR = f"interface:{INTERFACE}@{DEVICE}"
OTHER_IFACE = "Ethernet4"

DATADICT = {"cvtoken": "container-token", "cvp": "cvp.example.com", "cert": None}

BASE_CLI = "flow tracker sampled tr1"
LOCK_IPV4 = "address locking\n  address-family ipv4"
LOCK_BOTH = "address locking\n  address-family ipv4\n  address-family ipv6"
CLI_WITH_IPV4 = f"{BASE_CLI}\n{LOCK_IPV4}"
CLI_WITH_BOTH = f"{BASE_CLI}\n{LOCK_BOTH}"


@pytest.fixture(autouse=True)
def _writes_on(monkeypatch):
    monkeypatch.setenv(WRITES_ENV, "1")


def _document(eos_cli=BASE_CLI, *, include_eos_cli=True, extra=None):
    details = {
        "description": "lab-host",
        "enabled": "Yes",
        "portChannel": {},
        "portProfile": "vl 2",
        "vlans": {"vlans": None},
    }
    if include_eos_cli:
        details["eosCli"] = eos_cli
    if extra:
        details.update(extra)
    return {
        "campus": {
            "connectedEndpoints": [
                {"inputs": {"adapterDetails": details}, "tags": {"query": LOCATOR}},
                {
                    "inputs": {
                        "adapterDetails": {
                            "description": "sibling",
                            "eosCli": "spanning-tree portfast",
                        }
                    },
                    "tags": {"query": f"interface:{OTHER_IFACE}@{DEVICE}"},
                },
            ],
            "portProfiles": [
                {
                    "name": "vl 2",
                    "mode": "access",
                    "eosCli": "flow tracker sampled tr1",
                }
            ],
        }
    }


def _row(workspace_id, document):
    return {
        "key": {"studioId": STUDIO_ID, "workspaceId": workspace_id, "path": {}},
        "inputs": json.dumps(document),
    }


def _workspace():
    return {
        "value": {
            "key": {"workspaceId": WORKSPACE},
            "displayName": "mcp lock test",
            "state": "WORKSPACE_STATE_PENDING",
            "lastModifiedAt": "2027-01-02T05:00:00Z",
        },
        "time": "2027-01-02T05:00:00Z",
    }


@contextmanager
def _mocked(inputs):
    studio_env = {
        "coverage": "full",
        "object": {
            "studio_id": STUDIO_ID,
            "immutable": None,
            "from_package": None,
        },
        "warnings": [],
    }
    with (
        patch(
            "cvp_mcp.grpc.studios.get_json_with_bearer",
            return_value=(_workspace(), None),
        ),
        patch("cvp_mcp.grpc.studios_write.get_cvp_studio", return_value=studio_env),
        patch(
            "cvp_mcp.grpc.studios_write.get_ndjson_all_values_with_bearer",
            return_value=(list(inputs), None, []),
        ),
        patch("urllib.request.urlopen") as urlopen,
    ):
        resp = urlopen.return_value.__enter__.return_value
        resp.read.return_value = json.dumps(
            {"value": {}, "time": "2027-01-02T05:05:00Z"}
        ).encode()
        yield urlopen


def _obj(envelope):
    return envelope["object"]


def _code(envelope):
    return _obj(envelope)["error"]["code"]


def _call(
    inputs,
    *,
    expected=BASE_CLI,
    families=None,
    confirm=False,
    token=None,
    interface=INTERFACE,
):
    if families is None:
        families = ["ipv4"]
    with _mocked(inputs) as urlopen:
        env = studios_write.set_cvp_access_interface_address_locking(
            DATADICT,
            WORKSPACE,
            DEVICE,
            interface,
            expected,
            families,
            confirm=confirm,
            preview_token_value=token,
        )
        body = (
            json.loads(urlopen.call_args[0][0].data.decode())
            if urlopen.call_count
            else None
        )
        posted = urlopen.call_count
    return env, posted, body


def _details(document):
    return document["campus"]["connectedEndpoints"][0]["inputs"]["adapterDetails"]


def test_preview_adds_ipv4_lock_and_does_not_post():
    document = _document()
    env, posted, _ = _call([_row("", document)])
    obj = _obj(env)
    assert obj["outcome"] == "preview"
    assert obj["operation"] == "set_address_locking"
    assert obj["before_eos_cli"] == BASE_CLI
    assert obj["after_eos_cli"] == CLI_WITH_IPV4
    assert obj["changed_leaves"] == 1
    assert obj["changed_leaf_path"].endswith("adapterDetails.eosCli")
    assert obj["disruptive"] is True
    assert obj["posted_at_root"] is True
    assert obj["profile_eos_cli"] == "flow tracker sampled tr1"
    assert not any("profile_eos_cli" in w for w in env["warnings"])
    assert obj["preview_token"] == preview_token(
        "set_cvp_access_interface_address_locking",
        {
            "workspace_id": WORKSPACE,
            "device_id": DEVICE,
            "interface": INTERFACE,
            "expected_current_eos_cli": BASE_CLI,
            "address_families": ["ipv4"],
            "inputs_sha256": inputs_sha256(document),
        },
    )
    assert posted == 0


def test_lock_on_a_port_without_cli_warns_that_the_profile_cli_is_lost():
    document = _document(None)
    profiles = document["campus"]["portProfiles"]
    profiles[0] = {"name": "vl 2", "eosCli": None, "parentProfile": "base"}
    profiles.append({"name": "base", "eosCli": "flow tracker sampled tr9"})
    env, _, _ = _call([_row("", document)], expected=None)
    assert _obj(env)["profile_eos_cli"] == "flow tracker sampled tr9"
    assert any("replaces it" in w and "profile:base" in w for w in env["warnings"])


def test_removing_the_last_line_warns_that_the_profile_cli_returns():
    env, _, _ = _call([_row("", _document(LOCK_IPV4))], expected=LOCK_IPV4, families=[])
    assert _obj(env)["after_eos_cli"] == ""
    assert any("applies again" in w for w in env["warnings"])


def test_confirm_changes_only_eos_cli_leaf():
    document = _document()
    rows = [_row("", document)]
    env, _, _ = _call(rows)
    token = _obj(env)["preview_token"]
    env, posted, body = _call(rows, confirm=True, token=token)
    assert _obj(env)["outcome"] == "accepted"
    assert posted == 1
    assert body["key"]["path"] == {"values": []}
    posted_doc = json.loads(body["inputs"])
    details = _details(posted_doc)
    assert details["eosCli"] == CLI_WITH_IPV4
    assert details["description"] == "lab-host"
    assert details["portProfile"] == "vl 2"
    assert details["enabled"] == "Yes"
    sibling = posted_doc["campus"]["connectedEndpoints"][1]
    assert sibling == document["campus"]["connectedEndpoints"][1]
    assert posted_doc["campus"]["portProfiles"] == document["campus"]["portProfiles"]


def test_preview_then_confirm_without_token_writes_nothing():
    rows = [_row("", _document())]
    env, posted, _ = _call(rows, confirm=True)
    assert _code(env) == "preview_required"
    assert posted == 0


def test_confirm_with_token_for_other_families_writes_nothing():
    rows = [_row("", _document())]
    env, _, _ = _call(rows, families=["ipv4"])
    stale = _obj(env)["preview_token"]
    env, posted, _ = _call(rows, families=["ipv6"], confirm=True, token=stale)
    assert _code(env) == "preview_required"
    assert posted == 0


def test_add_then_remove_restores_earlier_text():
    original = _document(BASE_CLI)
    env, _, _ = _call([_row("", original)])
    token = _obj(env)["preview_token"]
    env, _, body = _call([_row("", original)], confirm=True, token=token)
    after_add = json.loads(body["inputs"])
    assert _details(after_add)["eosCli"] == CLI_WITH_IPV4

    env, _, _ = _call(
        [_row(WORKSPACE, after_add)],
        expected=CLI_WITH_IPV4,
        families=[],
    )
    token = _obj(env)["preview_token"]
    env, posted, body = _call(
        [_row(WORKSPACE, after_add)],
        expected=CLI_WITH_IPV4,
        families=[],
        confirm=True,
        token=token,
    )
    assert _obj(env)["outcome"] == "accepted"
    assert posted == 1
    restored = json.loads(body["inputs"])
    assert _details(restored)["eosCli"] == BASE_CLI
    assert restored["campus"]["connectedEndpoints"][1] == (
        original["campus"]["connectedEndpoints"][1]
    )


def test_other_eos_cli_lines_stay_in_order():
    current = "alpha\nflow tracker sampled tr1\nomega"
    document = _document(current)
    env, posted, _ = _call([_row("", document)], expected=current, families=["ipv6"])
    assert _obj(env)["after_eos_cli"] == (
        "alpha\nflow tracker sampled tr1\nomega\n"
        "address locking\n  address-family ipv6"
    )
    assert posted == 0


def test_replace_families_rewrites_only_the_lock_block():
    document = _document(CLI_WITH_IPV4)
    env, _, _ = _call(
        [_row("", document)], expected=CLI_WITH_IPV4, families=["ipv4", "ipv6"]
    )
    assert _obj(env)["after_eos_cli"] == CLI_WITH_BOTH


def test_cas_mismatch_shows_current_text_and_does_not_post():
    env, posted, _ = _call([_row("", _document())], expected="other text")
    assert _code(env) == "current_eos_cli_mismatch"
    details = _obj(env)["error"]["details"]
    assert details["current_eos_cli"] == BASE_CLI
    assert details["expected_current_eos_cli"] == "other text"
    assert posted == 0


@pytest.mark.parametrize("stored", [None, ""])
def test_missing_or_null_eos_cli_matches_empty_expected(stored):
    document = _document(stored)
    env, posted, _ = _call([_row("", document)], expected="", families=["ipv4"])
    obj = _obj(env)
    assert obj["outcome"] == "preview"
    assert obj["before_eos_cli"] == ""
    assert obj["after_eos_cli"] == LOCK_IPV4
    assert posted == 0


def test_absent_eos_cli_matches_empty_expected():
    document = _document(include_eos_cli=False)
    env, posted, _ = _call([_row("", document)], expected="", families=["ipv4"])
    assert _obj(env)["outcome"] == "preview"
    assert _obj(env)["after_eos_cli"] == LOCK_IPV4
    assert posted == 0


def test_null_expected_counts_as_empty():
    document = _document(None)
    env, posted, _ = _call([_row("", document)], expected=None, families=["ipv4"])
    assert _obj(env)["outcome"] == "preview"
    assert posted == 0


def test_port_not_in_studio_is_refused():
    env, posted, _ = _call([_row("", _document())], interface="Ethernet99")
    assert _code(env) == "inputs_path_not_found"
    assert posted == 0


def test_noop_is_refused():
    document = _document(CLI_WITH_IPV4)
    env, posted, _ = _call(
        [_row("", document)], expected=CLI_WITH_IPV4, families=["ipv4"]
    )
    assert _code(env) == "address_locking_unchanged"
    assert posted == 0


def test_remove_when_no_lock_is_noop():
    env, posted, _ = _call([_row("", _document())], families=[])
    assert _code(env) == "address_locking_unchanged"
    assert posted == 0


@pytest.mark.parametrize(
    "cli",
    [
        f"{BASE_CLI}\naddress locking\n  dhcp server ipv4 192.0.2.1",
        f"{BASE_CLI}\naddress locking\n  address-family ipv4 disabled",
        f"{BASE_CLI}\naddress locking\n    address-family ipv4\n  address-family ipv6",
        f"{BASE_CLI}\n  address locking\n    address-family ipv4",
    ],
)
def test_unknown_or_ambiguous_lock_block_is_refused(cli):
    env, posted, _ = _call([_row("", _document(cli))], expected=cli, families=["ipv4"])
    assert _code(env) == "address_locking_block_unrecognized"
    assert posted == 0


@pytest.mark.parametrize("families", [["ipv4", "ipv4"], ["dual"], "ipv4", ["IPV4"]])
def test_invalid_address_families_are_refused(families):
    env, posted, _ = _call([_row("", _document())], families=families)
    assert _code(env) == "invalid_address_families"
    assert posted == 0


def test_mainline_workspace_is_refused():
    with _mocked([_row("", _document())]) as urlopen:
        env = studios_write.set_cvp_access_interface_address_locking(
            DATADICT, "", DEVICE, INTERFACE, BASE_CLI, ["ipv4"]
        )
    assert _code(env) == "workspace_id_required"
    urlopen.assert_not_called()


def test_lines_after_the_lock_block_stay():
    before = f"{BASE_CLI}\n{LOCK_IPV4}\nspanning-tree portfast"
    env, _, _ = _call([_row("", _document(before))], expected=before, families=["ipv6"])
    assert _obj(env)["after_eos_cli"] == (
        f"{BASE_CLI}\naddress locking\n  address-family ipv6\nspanning-tree portfast"
    )
    env, _, _ = _call([_row("", _document(before))], expected=before, families=[])
    assert _obj(env)["after_eos_cli"] == f"{BASE_CLI}\nspanning-tree portfast"
    assert any("turns address locking off" in w for w in env["warnings"])
    assert not any("no known lease" in w for w in env["warnings"])
