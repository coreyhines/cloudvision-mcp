"""Regression tests for hardware lifecycle date extraction in DeviceLifecycleSummary.

The hardware fields on arista.lifecycle.v1 are DateAndModels wrappers (nested
`date` Timestamp), not Timestamps themselves. Calling ToDatetime() on the wrapper
raised AttributeError, which the surrounding except swallowed, so every hardware
EoL date silently came back empty.
"""

from __future__ import annotations

import datetime
from types import SimpleNamespace

from arista.lifecycle.v1 import lifecycle_pb2 as lifecycle

from cvp_mcp.grpc.utils import convert_response_to_device_lifecycle

_HW_DATE_FIELDS = (
    "end_of_life",
    "end_of_sale",
    "end_of_tac_support",
    "end_of_hardware_rma_requests",
)


def _device(**hw_dates: datetime.datetime) -> SimpleNamespace:
    """Wrap a real proto the way the stream yields it (as `.value`)."""
    proto = lifecycle.DeviceLifecycleSummary()
    proto.key.device_id.value = "JPEF1234567"
    for name, when in hw_dates.items():
        field = proto.hardware_lifecycle_summary.DESCRIPTOR.fields_by_name[name]
        assert field.message_type.name == "DateAndModels"
        getattr(proto.hardware_lifecycle_summary, name).date.FromDatetime(when)
    return SimpleNamespace(value=proto)


def test_all_hardware_dates_are_extracted():
    device = _device(
        end_of_life=datetime.datetime(2028, 4, 25),
        end_of_sale=datetime.datetime(2026, 10, 1),
        end_of_tac_support=datetime.datetime(2031, 4, 25),
        end_of_hardware_rma_requests=datetime.datetime(2033, 4, 25),
    )

    hw = convert_response_to_device_lifecycle(device)["hardware_lifecycle_summary"]

    assert hw["end_of_life"] == "Tuesday, April 25, 2028"
    assert hw["end_of_sale"] == "Thursday, October 01, 2026"
    assert hw["end_of_tac_support"] == "Friday, April 25, 2031"
    assert hw["end_of_hardware_rma_requests"] == "Monday, April 25, 2033"


def test_software_dates_still_extracted():
    device = _device()
    device.value.software_eol.version.value = "4.34.1F"
    device.value.software_eol.end_of_support.FromDatetime(datetime.datetime(2029, 5, 1))

    out = convert_response_to_device_lifecycle(device)

    assert out["software_eol"] == {
        "version": "4.34.1F",
        "end_of_support": "Tuesday, May 01, 2029",
    }


def test_absent_software_date_does_not_read_as_epoch():
    device = _device()
    device.value.software_eol.version.value = "4.34.1F"

    out = convert_response_to_device_lifecycle(device)

    assert out["software_eol"]["end_of_support"] == ""


def test_absent_hardware_dates_yield_empty_strings():
    device = _device()

    hw = convert_response_to_device_lifecycle(device)["hardware_lifecycle_summary"]

    assert hw == dict.fromkeys(_HW_DATE_FIELDS, "")


def test_partial_hardware_dates_only_fill_set_fields():
    device = _device(end_of_tac_support=datetime.datetime(2031, 4, 25))

    hw = convert_response_to_device_lifecycle(device)["hardware_lifecycle_summary"]

    assert hw["end_of_tac_support"] == "Friday, April 25, 2031"
    assert hw["end_of_life"] == ""
    assert hw["end_of_sale"] == ""
    assert hw["end_of_hardware_rma_requests"] == ""


def test_serial_number_is_preserved():
    device = _device(end_of_life=datetime.datetime(2028, 4, 25))

    assert (
        convert_response_to_device_lifecycle(device)["serial_number"] == "JPEF1234567"
    )


def test_device_without_value_propagates_to_caller():
    """
    serial_number is read outside the per-block try/except, so a stream entry
    without .value raises into grpc_all_device_lifecycle, which logs and skips it.
    """
    import pytest

    with pytest.raises(AttributeError):
        convert_response_to_device_lifecycle(SimpleNamespace(value=None))
