import json
import logging

import grpc
from arista.inventory.v1 import models, services
from google.protobuf import wrappers_pb2 as wrappers

from .models import SwitchInfo
from .utils import RPC_TIMEOUT, convert_response_to_switch


def grpc_one_device_by_hostname(channel, hostname: str) -> SwitchInfo | None:
    """
    Resolve a device by hostname when GetOne(device_id) cannot (e.g. user passed hostname).

    Uses DeviceStreamRequest with a hostname partial_eq_filter and returns the same shape
    as grpc_one_inventory_serial / convert_response_to_switch.
    """
    h = (hostname or "").strip()
    if not h:
        return None
    stub = services.DeviceServiceStub(channel)
    get_all_req = services.DeviceStreamRequest()
    get_all_req.partial_eq_filter.append(
        models.Device(hostname=wrappers.StringValue(value=h))
    )
    try:
        for device in stub.GetAll(get_all_req, timeout=RPC_TIMEOUT):
            try:
                if device.value.system_mac_address.value:
                    return convert_response_to_switch(device)
            except Exception as e:
                logging.debug("inventory by hostname skip device: %s", e)
    except Exception as e:
        logging.debug("inventory GetAll by hostname: %s", e)
    return None


def grpc_all_inventory(channel, *, exclude_access_points: bool = True):
    """
    Stream all active + inactive streaming devices.

    ``exclude_access_points``: WiFi APs (C-* wireless) do not expose EOS running
    config; omitting them keeps bulk operations fast.
    """
    logging.info("CVP Get all Tool")
    all_active = []
    all_inactive = []
    # create the Python stub for the inventory API
    # this is essentially the client, but Python gRPC refers to them as "stubs"
    # because they call into the gRPC C API
    stub = services.DeviceServiceStub(channel)
    get_all_req = services.DeviceStreamRequest()
    # Add filters to only get Active and Inactive streaming devices
    get_all_req.partial_eq_filter.append(
        models.Device(
            streaming_status=models.STREAMING_STATUS_INACTIVE,
        )
    )
    get_all_req.partial_eq_filter.append(
        models.Device(
            streaming_status=models.STREAMING_STATUS_ACTIVE,
        )
    )
    for device in stub.GetAll(get_all_req, timeout=RPC_TIMEOUT):
        try:
            # Check to make sure the device has a valid System MAC
            if device.value.system_mac_address.value:
                switch = convert_response_to_switch(device)
                if (
                    exclude_access_points
                    and switch.get("device_type") == "Access Point"
                ):
                    continue
                match switch["streaming_status"]:
                    case "Active":
                        logging.debug(f"Active: {switch['hostname']}")
                        all_active.append(switch)
                    case "Inactive":
                        logging.debug(f"Inactive: {switch['hostname']}")
                        all_inactive.append(switch)
        except Exception as e:
            logging.error(f"Error with device: {e}")
    return (all_active, all_inactive)
    # return(json.dumps(all_devices))


def grpc_one_inventory_serial(channel, device_id) -> SwitchInfo | None:
    """
    Function to get details of one device from CloudVision.

    Returns ``None`` when the device is not found. Raises on transport or
    conversion failures so callers can distinguish errors from missing devices.
    """
    logging.info("Get one device from CVP by serial number")
    stub = services.DeviceServiceStub(channel)
    req = services.DeviceRequest(
        key={"device_id": wrappers.StringValue(value=device_id)}
    )
    try:
        device = stub.GetOne(req, timeout=RPC_TIMEOUT)
    except grpc.RpcError as e:
        if e.code() == grpc.StatusCode.NOT_FOUND:
            return None
        logging.error("GetOne inventory %s: %s", device_id, e)
        raise
    converted_device = convert_response_to_switch(device)
    logging.debug(json.dumps(converted_device))
    return converted_device


def grpc_devices_by_serial(channel, serials) -> dict[str, SwitchInfo | None]:
    """Details of several devices in one request, ``None`` for unknown ones.

    Raises on transport failures, like ``grpc_one_inventory_serial``.
    """
    devices: dict[str, SwitchInfo | None] = {s: None for s in serials if s}
    if not devices:
        return devices
    stub = services.DeviceServiceStub(channel)
    req = services.DeviceSomeRequest(
        keys=[
            models.DeviceKey(device_id=wrappers.StringValue(value=s)) for s in devices
        ]
    )
    for resp in stub.GetSome(req, timeout=RPC_TIMEOUT):
        if resp.error.value:
            # May still carry the key; the device stays ``None``.
            logging.debug("inventory GetSome: %s", resp.error.value)
            continue
        serial = resp.value.key.device_id.value
        if serial in devices:
            devices[serial] = convert_response_to_switch(resp)
    return devices
