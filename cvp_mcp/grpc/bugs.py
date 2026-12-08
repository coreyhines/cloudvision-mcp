import logging

from arista.bugexposure.v1 import models, services

from .models import BugExposure
from .utils import RPC_TIMEOUT, serialize_repeated_int32


def grpc_all_bug_exposure(channel):
    """
    Gets all bugs in CVP
    """
    all_bugs = []
    # create the Python stub for the inventory API
    # this is essentially the client, but Python gRPC refers to them as "stubs"
    # because they call into the gRPC C API
    stub = services.BugExposureServiceStub(channel)
    get_all_req = services.BugExposureStreamRequest()
    # print(json.dumps(stub.GetAll(get_all_req, timeout=RPC_TIMEOUT)))
    # print(list(stub.GetAll(get_all_req, timeout=RPC_TIMEOUT)), file=sys.stderr)
    for bug in stub.GetAll(get_all_req, timeout=RPC_TIMEOUT):
        try:
            # Check to make sure the device is valid. device_id is a
            # google.protobuf StringValue wrapper, so compare its payload, not
            # the wrapper object (comparing the wrapper to a str is always true,
            # which made this filter dead and let the 127.0.0.1 sentinel through).
            if bug.value.key.device_id.value != "127.0.0.1":
                match bug.value.highest_bug_exposure:
                    case models.HIGHEST_EXPOSURE_HIGH:
                        highest_bug = "High"
                    case models.HIGHEST_EXPOSURE_LOW:
                        highest_bug = "Low"
                    case models.HIGHEST_EXPOSURE_NONE:
                        highest_bug = "None"
                    case _:
                        highest_bug = "Unspecified"
                match bug.value.highest_cve_exposure:
                    case models.HIGHEST_EXPOSURE_HIGH:
                        highest_cve = "High"
                    case models.HIGHEST_EXPOSURE_LOW:
                        highest_cve = "Low"
                    case models.HIGHEST_EXPOSURE_NONE:
                        highest_cve = "None"
                    case _:
                        highest_cve = "Unspecified"
                bug_exposure = BugExposure(
                    serial_number=bug.value.key.device_id.value,
                    bug_ids=serialize_repeated_int32(bug.value.bug_ids.values),
                    cve_ids=serialize_repeated_int32(bug.value.cve_ids.values),
                    bug_count=bug.value.bug_count.value,
                    cve_count=bug.value.cve_count.value,
                    highest_cve_exposure=highest_cve,
                    highest_bug_exposure=highest_bug,
                )
                all_bugs.append(bug_exposure)
        except Exception as e:
            logging.error(f"Error with device: {e}")
    return all_bugs
    # return(json.dumps(all_devices))
