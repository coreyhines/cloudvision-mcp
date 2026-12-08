import logging
import os

import grpc
from arista.endpointlocation.v1 import models as endpoint_models
from arista.inventory.v1 import models

from cvp_mcp.env import normalize_api_token

from .models import (
    DeviceHardwareEoL,
    DeviceLifecycleSummary,
    DeviceSoftwareEoL,
    EndpointLocation,
    ProbeStats,
    SwitchInfo,
)

RPC_TIMEOUT = 30
EOS_PLATFORMS = ["DCS-", "CCS-", "AWE-"]
EOS_VIRTUAL = ["cEOS", "vEOS"]


def _is_lab_device(dev: dict) -> bool:
    return dev.get("device_type") == "Virtual EOS"


def datetime_to_readable_format(dt, format_type="full"):
    """
    Convert datetime object to various readable formats.

    Args:
        dt: datetime object
        format_type: Type of format to return

    Returns:
        str: Formatted date string
    """
    if dt is None:
        return None

    formats = {
        "full": "%B %d, %Y",  # April 25, 2028
        "short": "%b %d, %Y",  # Apr 25, 2028
        "with_day": "%A, %B %d, %Y",  # Friday, April 25, 2028
        "numeric": "%m/%d/%Y",  # 04/25/2028
        "iso_date": "%Y-%m-%d",  # 2028-04-25
        "friendly": "%B %d, %Y at %I:%M %p",  # April 25, 2028 at 12:00 AM
    }

    return dt.strftime(formats.get(format_type, formats["full"]))


def _date_and_models_to_readable(date_and_models):
    """
    Render a DateAndModels field. The date lives in a nested Timestamp, and the
    wrapper message has no ToDatetime of its own. An unset date reads as unknown
    rather than the proto3 epoch default (1970-01-01).
    """
    if date_and_models is None or not date_and_models.HasField("date"):
        return ""
    return datetime_to_readable_format(date_and_models.date.ToDatetime(), "with_day")


def _timestamp_to_readable(timestamp):
    """Render an optional Timestamp field, or "" when the field is unset."""
    if timestamp is None:
        return ""
    return datetime_to_readable_format(timestamp.ToDatetime(), "with_day")


def _software_end_of_support(software_eol):
    """Render software_eol.end_of_support, or "" when the Timestamp is unset."""
    if software_eol is None or not software_eol.HasField("end_of_support"):
        return ""
    return _timestamp_to_readable(software_eol.end_of_support)


def createConnection(datadict):
    # datadict = get_env_vars()
    token = normalize_api_token(datadict.get("cvtoken"))
    callCreds = grpc.access_token_call_credentials(token)

    cert_path = datadict.get("cert")
    if cert_path:
        cert_path = cert_path.strip()
    if cert_path and os.path.exists(cert_path):
        with open(cert_path, "rb") as f:
            cert = f.read()
        channelCreds = grpc.ssl_channel_credentials(root_certificates=cert)
    else:
        channelCreds = grpc.ssl_channel_credentials()
    connCreds = grpc.composite_channel_credentials(channelCreds, callCreds)
    return connCreds


def serialize_repeated_int32(repeated_int32):
    # Convert RepeatedInt32 to a list of integers
    int_list = [int(value) for value in repeated_int32]

    return int_list


def convert_response_to_switch(device) -> SwitchInfo:
    if device.value.system_mac_address.value:
        match device.value.streaming_status:
            case models.STREAMING_STATUS_INACTIVE:
                streaming_status = "Inactive"
            case models.STREAMING_STATUS_ACTIVE:
                streaming_status = "Active"
            case _:
                streaming_status = "Unknown"
        if any(x in device.value.model_name.value for x in EOS_PLATFORMS):
            device_type = "EOS"
        elif any(x in device.value.model_name.value for x in EOS_VIRTUAL):
            device_type = "Virtual EOS"
        elif "C-" in device.value.model_name.value:
            device_type = "Access Point"
        else:
            device_type = "Third Party"
        switch = SwitchInfo(
            hostname=device.value.hostname.value,
            model=device.value.model_name.value,
            serial_number=device.value.key.device_id.value,
            system_mac=device.value.system_mac_address.value,
            version=device.value.software_version.value,
            streaming_status=streaming_status,
            device_type=device_type,
            hardware_revision=device.value.hardware_revision.value,
            fqdn=device.value.fqdn.value,
            domain_name=device.value.domain_name.value,
        )
    else:
        switch = SwitchInfo()
    return switch


def convert_response_to_probe_stat(probe) -> ProbeStats:
    _probe = ProbeStats(
        serial_number=probe.value.key.device_id.value,
        host=probe.value.key.host.value,
        vrf=probe.value.key.vrf.value,
        source_intf=probe.value.key.source_intf.value,
        latency_millis=probe.value.latency_millis.value,
        jitter_millis=probe.value.jitter_millis.value,
        http_response_time_millis=probe.value.http_response_time_millis.value,
        packet_loss_percent=probe.value.packet_loss_percent.value,
        error=probe.value.error.value,
    )
    return _probe


def convert_response_to_device_lifecycle(device) -> DeviceLifecycleSummary:
    try:
        _sw = DeviceSoftwareEoL(
            version=device.value.software_eol.version.value,
            end_of_support=_software_end_of_support(device.value.software_eol),
        )
    except Exception:
        _sw = DeviceSoftwareEoL(version="", end_of_support="")
    logging.debug(f"SW: {_sw}")
    try:
        _hw = DeviceHardwareEoL(
            end_of_life=_date_and_models_to_readable(
                device.value.hardware_lifecycle_summary.end_of_life
            ),
            end_of_sale=_date_and_models_to_readable(
                device.value.hardware_lifecycle_summary.end_of_sale
            ),
            end_of_tac_support=_date_and_models_to_readable(
                device.value.hardware_lifecycle_summary.end_of_tac_support
            ),
            end_of_hardware_rma_requests=_date_and_models_to_readable(
                device.value.hardware_lifecycle_summary.end_of_hardware_rma_requests
            ),
        )
    except Exception:
        _hw = DeviceHardwareEoL(
            end_of_life="",
            end_of_sale="",
            end_of_tac_support="",
            end_of_hardware_rma_requests="",
        )
    _device = DeviceLifecycleSummary(
        serial_number=device.value.key.device_id.value,
        software_eol=_sw,
        hardware_lifecycle_summary=_hw,
    )
    return _device


def convert_response_to_endpoint_location(endpoint) -> EndpointLocation:
    all_locations = []
    if endpoint.location_list.values:
        location = serialize_arista_protobuf(endpoint.location_list.values[0])
        all_locations.append(location)
        # for _location in endpoint.location_list.values:
        #     location = serialize_arista_protobuf(_location)
        #     # _device_enum = _location.device_status.value
        #     # location = EndpointLocationList(
        #     #     serial_number = _location.device_id.value,
        #     #     device_status = _location.device_status.enum_type.values_by_number[_device_enum].name
        #     # )
        #     all_locations.append(location)
    hostname = ""
    mac_address = ""
    ip_address = ""
    if endpoint.identifier_list:
        for _endpoint in endpoint.identifier_list.values:
            match _endpoint.type:
                case endpoint_models.IDENTIFIER_TYPE_MAC_ADDR:
                    mac_address = convert_protobuf_value(_endpoint.value)
                    logging.debug(f"MAC TYPE: {type(mac_address)}")
                case endpoint_models.IDENTIFIER_TYPE_IPV4_ADDR:
                    ip_address = convert_protobuf_value(_endpoint.value)
                case endpoint_models.IDENTIFIER_TYPE_HOSTNAME:
                    hostname = convert_protobuf_value(_endpoint.value)
    return EndpointLocation(
        hostname=hostname,
        mac_address=mac_address,
        ip_address=ip_address,
        location_list=all_locations,
    )


def serialize_arista_protobuf(pb_obj, max_depth=10, current_depth=0):
    """Recursively serialize Arista protobuf objects to dict with enum names"""
    if current_depth >= max_depth:
        return str(pb_obj)

    result = {}

    try:
        for field, value in pb_obj.ListFields():
            field_name = field.name

            try:
                # Handle different field types
                if hasattr(value, "ListFields"):  # Nested protobuf message
                    result[field_name] = serialize_arista_protobuf(
                        value, max_depth, current_depth + 1
                    )

                elif hasattr(value, "__iter__") and not isinstance(
                    value, (str, bytes)
                ):  # Repeated field
                    result[field_name] = []
                    for item in value:
                        if hasattr(item, "ListFields"):  # Repeated protobuf messages
                            result[field_name].append(
                                serialize_arista_protobuf(
                                    item, max_depth, current_depth + 1
                                )
                            )
                        else:
                            result[field_name].append(
                                convert_protobuf_value(item, field)
                            )

                else:  # Simple field
                    result[field_name] = convert_protobuf_value(value, field)

            except Exception as e:
                result[field_name] = f"<serialization_error: {str(e)}>"

    except Exception as e:
        return {"serialization_error": str(e), "object_type": str(type(pb_obj))}

    return result


def _is_protobuf_wrapper(value) -> bool:
    """True for google.protobuf well-known wrapper messages (StringValue, ...).

    These are single-field protobuf messages whose only field is ``value``.
    """
    descriptor = getattr(value, "DESCRIPTOR", None)
    if descriptor is None or not hasattr(value, "ListFields"):
        return False
    fields = getattr(descriptor, "fields", ())
    return len(fields) == 1 and fields[0].name == "value"


def convert_protobuf_value(value, field_descriptor=None):
    """Convert protobuf values to JSON-serializable types, preserving enum names"""

    # Check if this is an enum field
    if (
        field_descriptor
        and hasattr(field_descriptor, "enum_type")
        and field_descriptor.enum_type
    ):
        try:
            # Get the enum name from the descriptor
            enum_name = field_descriptor.enum_type.values_by_number[value].name
            return enum_name
        except (KeyError, AttributeError):
            # Fallback to int if enum name lookup fails
            return value

    # Handle other types
    if isinstance(value, (str, int, float, bool)):
        return value
    elif isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    elif hasattr(value, "seconds") and hasattr(value, "nanos"):  # Timestamp
        return {"seconds": value.seconds, "nanos": value.nanos}
    elif _is_protobuf_wrapper(value):
        # google.protobuf well-known wrapper types (StringValue, Int32Value, ...)
        # are single-field messages whose only field is ``value``. Without this
        # branch they fall through to str(value) and leak the text repr
        # (``value: "x"\n``) into MAC/IP/hostname, breaking matching and dedupe.
        inner = value.value
        if isinstance(inner, (str, int, float, bool)):
            return inner
        return str(inner) if inner is not None else ""
    else:
        return str(value)
