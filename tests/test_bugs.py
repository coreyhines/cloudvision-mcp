"""Tests for bug-exposure collection in cvp_mcp.grpc.bugs."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from arista.bugexposure.v1 import models

from cvp_mcp.grpc import bugs


def _bug_row(device_id: str) -> SimpleNamespace:
    """A stream item shaped like what BugExposureServiceStub.GetAll yields.

    The collector reads ``bug.value.key.device_id.value`` and the exposure
    enums, so mirror that access path with a real StringValue wrapper.
    """
    be = models.BugExposure()
    be.key.device_id.value = device_id
    be.highest_bug_exposure = models.HIGHEST_EXPOSURE_HIGH
    be.highest_cve_exposure = models.HIGHEST_EXPOSURE_NONE
    return SimpleNamespace(value=be)


def _run_with_rows(rows):
    stub = MagicMock()
    stub.GetAll.return_value = rows
    with patch.object(bugs.services, "BugExposureServiceStub", return_value=stub):
        return bugs.grpc_all_bug_exposure(MagicMock())


def test_127_0_0_1_sentinel_is_filtered_out():
    """The loopback sentinel row must not be served as a device's bugs.

    device_id is a StringValue wrapper; the guard compared the wrapper to a
    str, which is always true, so the sentinel slipped through and produced a
    bogus row plus an extra inventory RPC.
    """
    out = _run_with_rows([_bug_row("127.0.0.1"), _bug_row("SN-REAL")])
    assert [b["serial_number"] for b in out] == ["SN-REAL"]


def test_real_device_rows_are_kept():
    out = _run_with_rows([_bug_row("SN-ONE"), _bug_row("SN-TWO")])
    assert [b["serial_number"] for b in out] == ["SN-ONE", "SN-TWO"]
    assert all(b["highest_bug_exposure"] == "High" for b in out)
