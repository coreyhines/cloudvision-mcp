"""Failed workspace builds report per-device errors from WorkspaceBuildDetails."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from cvp_mcp.grpc.studios import (
    MAX_BUILD_ERROR_DEVICES,
    MAX_BUILD_ERROR_MESSAGE_CHARS,
    MAX_BUILD_ERROR_MESSAGES,
    get_cvp_workspace_build,
)
from cvp_mcp.members.studios import members

# Put together here so that secret scanners do not take it for a real key.
_PEM_KIND = "PRIVATE " + "KEY"
_PEM_BEGIN = f"-----BEGIN {_PEM_KIND}-----"
_DATADICT = {"cvp": "cv.example.com:443", "cvtoken": "tok", "cert": None}
_WS = "ws-1"
_BUILD = "build-1"
_SUCCESS_OBJECT_KEYS = {
    "workspace_id",
    "build_id",
    "state",
    "error",
    "built_by",
    "time",
}


def _build_payload(state: str, error: str = "") -> dict:
    return {
        "value": {
            "key": {"workspaceId": _WS, "buildId": _BUILD},
            "state": state,
            "error": error,
            "builtBy": "provisioning",
        },
        "time": "2026-01-02T00:00:00Z",
    }


def _detail(
    device_id: str,
    *,
    stage: str,
    state: str = "BUILD_STATE_FAIL",
    **fields: object,
) -> dict:
    row = {
        "key": {
            "workspaceId": _WS,
            "buildId": _BUILD,
            "deviceId": device_id,
        },
        "state": state,
        "stage": stage,
    }
    row.update(fields)
    return row


def _run(build: dict, details=None, details_err=None, details_warns=None):
    ndjson_result = (
        details,
        details_err,
        list(details_warns or []),
    )
    with (
        patch(
            "cvp_mcp.grpc.studios.get_json_with_bearer",
            return_value=(build, None),
        ) as keyed,
        patch(
            "cvp_mcp.grpc.studios.get_ndjson_all_values_with_bearer",
            return_value=ndjson_result,
        ) as stream,
    ):
        out = get_cvp_workspace_build(_DATADICT, _WS, _BUILD)
    return out, keyed, stream


def test_get_build_help_mentions_failed_device_errors() -> None:
    description = members()["get_build"].description.lower()
    assert "failed" in description
    assert "device" in description


def test_success_matches_today_and_skips_details() -> None:
    out, keyed, stream = _run(_build_payload("BUILD_STATE_SUCCESS"))
    stream.assert_not_called()
    keyed.assert_called_once()
    assert set(out["object"]) == _SUCCESS_OBJECT_KEYS
    assert out["object"]["state"] == "BUILD_STATE_SUCCESS"
    assert out["coverage"] == "full"
    assert out["warnings"] == []


def test_running_matches_today_and_skips_details() -> None:
    out, _, stream = _run(_build_payload("BUILD_STATE_IN_PROGRESS"))
    stream.assert_not_called()
    assert set(out["object"]) == _SUCCESS_OBJECT_KEYS
    assert out["object"]["state"] == "BUILD_STATE_IN_PROGRESS"


def test_failed_build_asks_server_for_this_workspace_and_build() -> None:
    details = [
        _detail(
            "SN-A",
            stage="BUILD_STAGE_INPUT_VALIDATION",
            inputValidationResults={
                "values": {
                    "studio-campus": {
                        "inputValueErrors": {
                            "values": [{"message": "vlan is required"}]
                        }
                    }
                }
            },
        )
    ]
    _, _, stream = _run(_build_payload("BUILD_STATE_FAIL"), details=details)
    stream.assert_called_once()
    kwargs = stream.call_args.kwargs
    assert kwargs["partial_eq_filter"] == [
        {"key": {"workspaceId": _WS, "buildId": _BUILD}}
    ]
    uri = stream.call_args.args[0]
    assert uri.endswith("/api/resources/workspace/v1/WorkspaceBuildDetails/all")


def test_failed_build_reports_errors_per_device_and_stage() -> None:
    details = [
        _detail(
            "SN-A",
            stage="BUILD_STAGE_INPUT_VALIDATION",
            inputValidationResults={
                "values": {
                    "studio-campus": {
                        "inputValueErrors": {
                            "values": [{"message": "vlan is required"}]
                        }
                    }
                }
            },
        ),
        _detail(
            "SN-B",
            stage="BUILD_STAGE_CONFIGLET_BUILD",
            configletBuildResults={
                "values": {
                    "studio-mlag": {
                        "templateErrors": {
                            "values": [
                                {
                                    "exception": "AssertionError",
                                    "exceptionMsg": "peer link missing",
                                    "lineNum": 12,
                                    "detail": "traceback with config",
                                }
                            ]
                        }
                    }
                }
            },
        ),
        _detail(
            "SN-C",
            stage="BUILD_STAGE_CONFIG_VALIDATION",
            state="BUILD_STATE_SUCCESS",
            configValidationResult={"errors": {"values": []}},
        ),
    ]
    out, _, _ = _run(_build_payload("BUILD_STATE_FAIL"), details=details)
    assert out["object"]["state"] == "BUILD_STATE_FAIL"
    by_device = {row["device_id"]: row for row in out["object"]["device_errors"]}
    assert set(by_device) == {"SN-A", "SN-B"}
    assert by_device["SN-A"]["errors"] == [
        {
            "stage": "BUILD_STAGE_INPUT_VALIDATION",
            "studio": "studio-campus",
            "message": "vlan is required",
        }
    ]
    assert by_device["SN-B"]["errors"][0]["stage"] == "BUILD_STAGE_CONFIGLET_BUILD"
    assert by_device["SN-B"]["errors"][0]["studio"] == "studio-mlag"
    assert "peer link missing" in by_device["SN-B"]["errors"][0]["message"]
    assert "traceback with config" not in by_device["SN-B"]["errors"][0]["message"]
    assert out["coverage"] == "full"


def test_failed_build_keeps_several_messages_on_one_device() -> None:
    details = [
        _detail(
            "SN-A",
            stage="BUILD_STAGE_CONFIG_VALIDATION",
            configValidationResult={
                "errors": {
                    "values": [
                        {"errorMsg": "invalid interface"},
                        {"errorMsg": "unknown vlan"},
                    ]
                }
            },
            imageValidationResult={
                "errors": {"values": [{"errorMsg": "image not compatible"}]},
                "imageInputError": "bundle missing",
            },
        )
    ]
    out, _, _ = _run(_build_payload("BUILD_STATE_FAIL"), details=details)
    messages = [err["message"] for err in out["object"]["device_errors"][0]["errors"]]
    assert messages == [
        "invalid interface",
        "unknown vlan",
        "image not compatible",
        "bundle missing",
    ]
    stages = {err["stage"] for err in out["object"]["device_errors"][0]["errors"]}
    assert stages == {
        "BUILD_STAGE_CONFIG_VALIDATION",
        "BUILD_STAGE_IMAGE_VALIDATION",
    }


def test_failed_build_cuts_device_and_message_lists() -> None:
    details = []
    for i in range(MAX_BUILD_ERROR_DEVICES + 3):
        details.append(
            _detail(
                f"SN-{i:03d}",
                stage="BUILD_STAGE_INPUT_VALIDATION",
                inputValidationResults={
                    "values": {
                        "studio-campus": {
                            "otherErrors": {
                                "values": [
                                    f"err-{n}"
                                    for n in range(MAX_BUILD_ERROR_MESSAGES + 2)
                                ]
                            }
                        }
                    }
                },
            )
        )
    long_msg = "x" * (MAX_BUILD_ERROR_MESSAGE_CHARS + 25)
    details[0]["inputValidationResults"]["values"]["studio-campus"]["otherErrors"][
        "values"
    ][0] = long_msg
    out, _, _ = _run(_build_payload("BUILD_STATE_FAIL"), details=details)
    obj = out["object"]
    assert len(obj["device_errors"]) == MAX_BUILD_ERROR_DEVICES
    assert obj["device_error_count"] == MAX_BUILD_ERROR_DEVICES + 3
    first = obj["device_errors"][0]
    assert len(first["errors"]) == MAX_BUILD_ERROR_MESSAGES
    assert first["error_count"] == MAX_BUILD_ERROR_MESSAGES + 2
    assert len(first["errors"][0]["message"]) == MAX_BUILD_ERROR_MESSAGE_CHARS
    assert first["errors"][0]["message_truncated"] is True
    assert out["coverage"] == "partial"
    joined = " ".join(out["warnings"])
    assert "device_errors_truncated" in joined
    assert "device_error_messages_truncated" in joined
    assert str(MAX_BUILD_ERROR_DEVICES + 3) in joined


def _config_error_messages(*texts: str) -> list[dict]:
    out, _, _ = _run(
        _build_payload("BUILD_STATE_FAIL"),
        details=[
            _detail(
                "SN-A",
                stage="BUILD_STAGE_CONFIG_VALIDATION",
                configValidationResult={
                    "errors": {
                        "values": [
                            {
                                "errorMsg": text,
                                "lineNum": 7,
                                "configletName": "studio-aaa",
                            }
                            for text in texts
                        ]
                    }
                },
            )
        ],
    )
    return out["object"]["device_errors"][0]["errors"]


@pytest.mark.parametrize(
    "text",
    [
        "> username admin secret sha512 $6$HIDDEN % Invalid input",
        'Invalid command "username admin secret HIDDEN"',
        "> tacacs-server host 192.0.2.1 key 7 HIDDEN % Invalid input",
        "> snmp-server community HIDDEN ro",
        "> snmp-server user u g v3 auth sha HIDDEN priv aes HIDDEN",
        "> neighbor 192.0.2.1 password 7 HIDDEN",
        "unexpected value $1$HIDDEN",
        "cannot fetch https://user:HIDDEN@example.com/image",
        "cannot fetch user:HIDDEN@example.com/image",
        "admin_password=HIDDEN",
        "adminPassword: HIDDEN",
        "api_key=HIDDEN",
        "apiKey=HIDDEN",
        "auth_token=HIDDEN",
        "Authorization: Bearer HIDDEN",
        "username admin secret\nHIDDEN",
        f"bad PEM {_PEM_BEGIN}\nHIDDEN\n-----END {_PEM_KIND}-----",
        f"bad PEM {_PEM_BEGIN}\nHIDDEN",
    ],
)
def test_secrets_are_redacted_from_messages(text: str) -> None:
    message = _config_error_messages(text)[0]["message"]
    assert "HIDDEN" not in message
    assert "[redacted]" in message


def test_the_build_error_itself_is_redacted() -> None:
    build = _build_payload("BUILD_STATE_FAIL", error="username admin secret HIDDEN")
    out, _, _ = _run(build, details=[])
    assert out["object"]["error"] == "username admin secret [redacted]"


def test_rows_of_another_build_or_workspace_are_dropped() -> None:
    details = [_detail(f"SN-{n}", stage="BUILD_STAGE_INPUT_VALIDATION") for n in "AB"]
    for row in details:
        row["state"] = "BUILD_STATE_FAIL"
    details[0]["key"]["buildId"] = "other"
    details[1]["key"]["workspaceId"] = "other"
    out, _, _ = _run(_build_payload("BUILD_STATE_FAIL"), details=details)
    assert out["object"]["device_errors"] == []


def test_names_and_apostrophes_stay_readable() -> None:
    texts = (
        "Unable to get the intersected group name used by rule 'web-in'.",
        "sources can't be empty, it isn't optional",
    )
    assert [e["message"] for e in _config_error_messages(*texts)] == list(texts)


def test_config_error_names_configlet_and_line() -> None:
    error = _config_error_messages("> interface Foo % Invalid input")[0]
    assert error["configlet"] == "studio-aaa"
    assert error["line"] == 7


def test_failed_build_keeps_state_when_details_are_unreadable() -> None:
    out, _, stream = _run(
        _build_payload("BUILD_STATE_FAIL", error="build failed"),
        details=None,
        details_err="http_error:403",
    )
    stream.assert_called_once()
    assert out["object"]["state"] == "BUILD_STATE_FAIL"
    assert out["object"]["error"] == "build failed"
    assert "device_errors" not in out["object"]
    assert out["coverage"] == "partial"
    assert any("http_error:403" in w for w in out["warnings"])
    assert any("build_details" in w for w in out["warnings"])


def test_failed_build_does_not_raise_when_details_read_throws() -> None:
    with (
        patch(
            "cvp_mcp.grpc.studios.get_json_with_bearer",
            return_value=(_build_payload("BUILD_STATE_FAIL"), None),
        ),
        patch(
            "cvp_mcp.grpc.studios.get_ndjson_all_values_with_bearer",
            side_effect=RuntimeError("permission denied"),
        ),
    ):
        out = get_cvp_workspace_build(_DATADICT, _WS, _BUILD)
    assert out["object"]["state"] == "BUILD_STATE_FAIL"
    assert out["coverage"] == "partial"
    assert any("build_details" in w for w in out["warnings"])
