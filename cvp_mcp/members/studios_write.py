"""CloudVision studio and workspace write member callables."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from cvp_mcp.env import env_datadict_from_os
from cvp_mcp.errors import client_error
from cvp_mcp.grouped_tool import MemberSpec
from cvp_mcp.grpc.studio_campus_svi_inputs import (
    set_cvp_campus_svi_inputs as grpc_set_campus_svi_inputs,
)
from cvp_mcp.grpc.studio_crud import (
    create_cvp_studio as grpc_create_studio,
)
from cvp_mcp.grpc.studio_crud import (
    delete_cvp_studio as grpc_delete_studio,
)
from cvp_mcp.grpc.studio_event_handler_inputs import (
    set_cvp_event_handler_inputs as grpc_set_event_handler_inputs,
)
from cvp_mcp.grpc.studio_inputs_generic import (
    set_cvp_studio_inputs as grpc_set_studio_inputs,
)
from cvp_mcp.grpc.studio_mss_inputs import (
    set_cvp_mss_policy_inputs as grpc_set_mss_policy_inputs,
)
from cvp_mcp.grpc.studio_tags import (
    assign_cvp_studio_tags as grpc_assign_studio_tags,
)
from cvp_mcp.grpc.studio_telemetry_inputs import (
    set_cvp_telemetry_inputs as grpc_set_telemetry_inputs,
)
from cvp_mcp.grpc.studios_write import (
    build_cvp_workspace as grpc_build_workspace,
)
from cvp_mcp.grpc.studios_write import (
    create_cvp_workspace as grpc_create_workspace,
)
from cvp_mcp.grpc.studios_write import (
    delete_cvp_workspace as grpc_delete_workspace,
)
from cvp_mcp.grpc.studios_write import (
    set_cvp_access_interface_address_locking as grpc_set_address_locking,
)
from cvp_mcp.grpc.studios_write import (
    set_cvp_access_interface_description as grpc_set_access_description,
)
from cvp_mcp.grpc.studios_write import (
    set_cvp_access_interface_port_profile as grpc_set_access_interface_port_profile,
)
from cvp_mcp.grpc.studios_write import (
    set_cvp_access_interface_trunk_vlans as grpc_set_access_interface_trunk_vlans,
)


def _write_call(
    failure_code: str,
    context: str,
    call: Callable[..., dict],
    *args: Any,
    **kwargs: Any,
) -> dict:
    datadict = env_datadict_from_os()
    try:
        return call(datadict, *args, **kwargs)
    except Exception as exc:
        return client_error(failure_code, log_exc=exc, context=context)


def studios_write_create_workspace(
    workspace_id: str,
    display_name: str,
    description: str = "",
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Create a draft workspace."""
    return _write_call(
        "create_workspace_failed",
        "create_cvp_workspace",
        grpc_create_workspace,
        workspace_id,
        display_name,
        description=description,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_delete_workspace(
    workspace_id: str,
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Delete a pending draft workspace."""
    return _write_call(
        "delete_workspace_failed",
        "delete_cvp_workspace",
        grpc_delete_workspace,
        workspace_id,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_build(
    workspace_id: str,
    request_id: str | None = None,
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Start a workspace build."""
    return _write_call(
        "build_workspace_failed",
        "build_cvp_workspace",
        grpc_build_workspace,
        workspace_id,
        request_id=request_id,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_set_description(
    workspace_id: str,
    device_id: str,
    interface: str,
    expected_current_description: str,
    new_description: str,
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Compare and set one access-interface description."""
    return _write_call(
        "set_access_description_failed",
        "set_cvp_access_interface_description",
        grpc_set_access_description,
        workspace_id,
        device_id,
        interface,
        expected_current_description,
        new_description,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_set_inputs(
    studio_id: str,
    workspace_id: str,
    path_values: list[str],
    inputs: Any,
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Set one studio input subtree."""
    return _write_call(
        "set_studio_inputs_failed",
        "set_cvp_studio_inputs",
        grpc_set_studio_inputs,
        studio_id,
        workspace_id,
        path_values,
        inputs,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_set_port_profile(
    workspace_id: str,
    device_id: str,
    interface: str,
    expected_current_port_profile: str,
    new_port_profile: str,
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Compare and set one access-interface port profile."""
    return _write_call(
        "set_access_interface_port_profile_failed",
        "set_cvp_access_interface_port_profile",
        grpc_set_access_interface_port_profile,
        workspace_id,
        device_id,
        interface,
        expected_current_port_profile,
        new_port_profile,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_set_address_locking(
    workspace_id: str,
    device_id: str,
    interface: str,
    expected_current_eos_cli: str,
    address_families: list[str],
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Compare and set address locking on one access-interface eosCli."""
    return _write_call(
        "set_access_interface_address_locking_failed",
        "set_cvp_access_interface_address_locking",
        grpc_set_address_locking,
        workspace_id,
        device_id,
        interface,
        expected_current_eos_cli,
        address_families,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_set_trunk_vlans(
    workspace_id: str,
    device_id: str,
    interface: str,
    expected_current_trunk_vlans: str,
    new_trunk_vlans: str,
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Compare and set one trunk port's allowed-VLAN list."""
    return _write_call(
        "set_access_interface_trunk_vlans_failed",
        "set_cvp_access_interface_trunk_vlans",
        grpc_set_access_interface_trunk_vlans,
        workspace_id,
        device_id,
        interface,
        expected_current_trunk_vlans,
        new_trunk_vlans,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_assign_tags(
    studio_id: str,
    workspace_id: str,
    query: str,
    expected_current_query: str,
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Compare and set a studio tag query."""
    return _write_call(
        "assign_studio_tags_failed",
        "assign_cvp_studio_tags",
        grpc_assign_studio_tags,
        studio_id,
        workspace_id,
        query,
        expected_current_query,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_create_studio(
    workspace_id: str,
    studio_id: str,
    display_name: str,
    template_body: str = "",
    description: str = "",
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Create a studio in a draft workspace."""
    return _write_call(
        "create_studio_failed",
        "create_cvp_studio",
        grpc_create_studio,
        workspace_id,
        studio_id,
        display_name,
        template_body=template_body,
        description=description,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_delete_studio(
    workspace_id: str,
    studio_id: str,
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Delete a studio from a draft workspace."""
    return _write_call(
        "delete_studio_failed",
        "delete_cvp_studio",
        grpc_delete_studio,
        workspace_id,
        studio_id,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_set_mss_inputs(
    workspace_id: str,
    expected_inputs_sha256: str,
    operations: list[dict],
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Compare and set MSS policy inputs."""
    return _write_call(
        "set_mss_policy_inputs_failed",
        "set_cvp_mss_policy_inputs",
        grpc_set_mss_policy_inputs,
        workspace_id,
        expected_inputs_sha256,
        operations,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_set_telemetry_inputs(
    workspace_id: str,
    expected_inputs_sha256: str,
    operations: list[dict],
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Compare and set Streaming Telemetry Agent onboarding inputs."""
    return _write_call(
        "set_telemetry_inputs_failed",
        "set_cvp_telemetry_inputs",
        grpc_set_telemetry_inputs,
        workspace_id,
        expected_inputs_sha256,
        operations,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_set_event_handlers(
    workspace_id: str,
    expected_inputs_sha256: str,
    operations: list[dict],
    confirm: bool = False,
    preview_token: str | None = None,
) -> dict:
    """Compare and set event handlers in the EOS Event Handler studio."""
    return _write_call(
        "set_event_handlers_failed",
        "set_cvp_event_handler_inputs",
        grpc_set_event_handler_inputs,
        workspace_id,
        expected_inputs_sha256,
        operations,
        confirm=confirm,
        preview_token_value=preview_token,
    )


def studios_write_set_campus_svi_inputs(
    workspace_id: str,
    expected_inputs_sha256: str,
    operations: list[dict],
    confirm: bool = False,
    preview_token: str | None = None,
    campus_tag: str = "Campus:campus-1709",
    pod_tag: str = "Campus-Pod:1",
) -> dict:
    """Compare and set Campus Fabric SVI entries under campusServices."""
    return _write_call(
        "set_campus_svi_inputs_failed",
        "set_cvp_campus_svi_inputs",
        grpc_set_campus_svi_inputs,
        workspace_id,
        expected_inputs_sha256,
        operations,
        confirm=confirm,
        campus_tag=campus_tag,
        pod_tag=pod_tag,
        preview_token_value=preview_token,
    )


def members() -> dict[str, MemberSpec]:
    """Return studio write member specifications keyed by action."""
    workspace_id = {
        "workspace_id": {
            "type": "string",
            "description": "Draft workspace id starting with ws-mcp-*.",
        }
    }
    studio_id = {"studio_id": {"type": "string", "description": "Studio id."}}
    confirmation = {
        "confirm": {
            "type": "boolean",
            "default": False,
            "description": "Set true only when supplying the matching preview token.",
        },
        "preview_token": {
            "type": "string",
            "description": "Token returned by the matching dry-run preview.",
        },
    }
    return {
        "create_workspace": MemberSpec(
            action="create_workspace",
            description="Create a draft workspace.",
            required=["workspace_id", "display_name"],
            properties={
                **workspace_id,
                "display_name": {"type": "string"},
                "description": {"type": "string", "default": ""},
                **confirmation,
            },
            call=studios_write_create_workspace,
        ),
        "delete_workspace": MemberSpec(
            action="delete_workspace",
            description="Delete a pending draft workspace.",
            required=["workspace_id"],
            properties={**workspace_id, **confirmation},
            call=studios_write_delete_workspace,
        ),
        "build": MemberSpec(
            action="build",
            description="Start a workspace build.",
            required=["workspace_id"],
            properties={
                **workspace_id,
                "request_id": {"type": "string"},
                **confirmation,
            },
            call=studios_write_build,
        ),
        "set_description": MemberSpec(
            action="set_description",
            description="Compare and set one access-interface description.",
            required=[
                "workspace_id",
                "device_id",
                "interface",
                "expected_current_description",
                "new_description",
            ],
            properties={
                **workspace_id,
                "device_id": {
                    "type": "string",
                    "description": (
                        "Device id used verbatim in the interface:<iface>@<device_id> "
                        "tag locator; no hostname, FQDN, or MAC resolution is performed."
                    ),
                },
                "interface": {
                    "type": "string",
                    "description": "Interface name used in the target tag locator.",
                },
                "expected_current_description": {
                    "type": "string",
                    "description": "Current description required for compare-and-set.",
                },
                "new_description": {
                    "type": "string",
                    "description": "Replacement access-interface description.",
                },
                **confirmation,
            },
            call=studios_write_set_description,
        ),
        "set_inputs": MemberSpec(
            action="set_inputs",
            description="Set one non-root studio input subtree.",
            required=["studio_id", "workspace_id", "path_values", "inputs"],
            properties={
                **studio_id,
                **workspace_id,
                "path_values": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Exact non-root Studio Inputs resource path to replace."
                    ),
                },
                "inputs": {
                    "description": (
                        "Full replacement document at path_values; changed leaves "
                        "must be allowed by the write helper."
                    )
                },
                **confirmation,
            },
            call=studios_write_set_inputs,
        ),
        "set_port_profile": MemberSpec(
            action="set_port_profile",
            description=(
                "Compare and set one access-interface port profile. The profile "
                "carries the port's VLAN, so this moves the port between VLANs."
            ),
            required=[
                "workspace_id",
                "device_id",
                "interface",
                "expected_current_port_profile",
                "new_port_profile",
            ],
            properties={
                **workspace_id,
                "device_id": {
                    "type": "string",
                    "description": (
                        "Device id used verbatim in the interface:<iface>@<device_id> "
                        "tag locator; no hostname, FQDN, or MAC resolution is performed."
                    ),
                },
                "interface": {
                    "type": "string",
                    "description": "Interface name used in the target tag locator.",
                },
                "expected_current_port_profile": {
                    "type": "string",
                    "description": (
                        "Port profile currently on the interface, for compare-and-set."
                    ),
                },
                "new_port_profile": {
                    "type": "string",
                    "description": (
                        "Replacement port profile; must already exist in the studio's "
                        "portProfiles list."
                    ),
                },
                **confirmation,
            },
            call=studios_write_set_port_profile,
        ),
        "set_trunk_vlans": MemberSpec(
            action="set_trunk_vlans",
            description=(
                "Compare and set a trunk port's allowed VLANs in the access "
                "studio. Trunk ports only; nativeVlan is left as is."
            ),
            required=[
                "workspace_id",
                "device_id",
                "interface",
                "expected_current_trunk_vlans",
                "new_trunk_vlans",
            ],
            properties={
                **workspace_id,
                "device_id": {
                    "type": "string",
                    "description": (
                        "Device id used verbatim in the interface:<iface>@<device_id> "
                        "tag locator; no hostname, FQDN, or MAC resolution is performed."
                    ),
                },
                "interface": {
                    "type": "string",
                    "description": "Interface name used in the target tag locator.",
                },
                "expected_current_trunk_vlans": {
                    "type": "string",
                    "description": (
                        "Allowed-VLAN list currently on the trunk, e.g. '3,10', "
                        "for compare-and-set."
                    ),
                },
                "new_trunk_vlans": {
                    "type": "string",
                    "description": (
                        "Replacement allowed-VLAN list: comma-separated IDs or "
                        "ranges, 1-4094, no spaces, e.g. '3,5,10' or '3,5-7'."
                    ),
                },
                **confirmation,
            },
            call=studios_write_set_trunk_vlans,
        ),
        "set_address_locking": MemberSpec(
            action="set_address_locking",
            description=(
                "Compare and set IPv4/IPv6 address locking on one access port "
                "by rewriting only the address locking block in "
                "adapterDetails.eosCli. Disruptive: locking can block a device "
                "with no known lease. Never submits; a person reviews the draft."
            ),
            required=[
                "workspace_id",
                "device_id",
                "interface",
                "expected_current_eos_cli",
                "address_families",
            ],
            properties={
                **workspace_id,
                "device_id": {
                    "type": "string",
                    "description": (
                        "Device id used verbatim in the interface:<iface>@<device_id> "
                        "tag locator; no hostname, FQDN, or MAC resolution is performed."
                    ),
                },
                "interface": {
                    "type": "string",
                    "description": "Interface name used in the target tag locator.",
                },
                "expected_current_eos_cli": {
                    "type": "string",
                    "description": (
                        "Current adapterDetails.eosCli text required for "
                        "compare-and-set. Empty, missing, or null counts as empty."
                    ),
                },
                "address_families": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["ipv4", "ipv6"]},
                    "description": (
                        "Address families to lock: ipv4 and/or ipv6. An empty "
                        "list removes the address locking block. No free-form CLI."
                    ),
                },
                **confirmation,
            },
            call=studios_write_set_address_locking,
            empty_ok=frozenset({"expected_current_eos_cli"}),
        ),
        "assign_tags": MemberSpec(
            action="assign_tags",
            description="Compare and set a studio tag query.",
            required=[
                "studio_id",
                "workspace_id",
                "query",
                "expected_current_query",
            ],
            properties={
                **studio_id,
                **workspace_id,
                "query": {"type": "string"},
                "expected_current_query": {"type": "string"},
                **confirmation,
            },
            call=studios_write_assign_tags,
            # "" is a valid CAS token when the studio has no assigned query.
            empty_ok=frozenset({"expected_current_query"}),
        ),
        "create_studio": MemberSpec(
            action="create_studio",
            description="Create a studio in a draft workspace.",
            required=["workspace_id", "studio_id", "display_name"],
            properties={
                **workspace_id,
                **studio_id,
                "display_name": {"type": "string"},
                "template_body": {"type": "string", "default": ""},
                "description": {"type": "string", "default": ""},
                **confirmation,
            },
            call=studios_write_create_studio,
        ),
        "delete_studio": MemberSpec(
            action="delete_studio",
            description="Delete a studio from a draft workspace.",
            required=["workspace_id", "studio_id"],
            properties={**workspace_id, **studio_id, **confirmation},
            call=studios_write_delete_studio,
        ),
        "set_mss_inputs": MemberSpec(
            action="set_mss_inputs",
            description=(
                "Compare and set MSS policy inputs. Rule upserts may carry "
                "optional sourcesOperation and destinationsOperation "
                "(union or intersection)."
            ),
            required=["workspace_id", "expected_inputs_sha256", "operations"],
            properties={
                **workspace_id,
                "expected_inputs_sha256": {
                    "type": "string",
                    "description": (
                        "64-hex inputs_sha256 from studios.inputs for "
                        "studio-mss-service."
                    ),
                },
                "operations": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": (
                        "MSS edits using op upsert|remove|set_policy_rules against "
                        "staticGroups|services|rules|policies. Rule keys: name, "
                        "action, sources, destinations, services, packet, direction; "
                        "optional monitorName, sourcesOperation, destinationsOperation "
                        "(union or intersection)."
                    ),
                },
                **confirmation,
            },
            call=studios_write_set_mss_inputs,
        ),
        "set_campus_svi_inputs": MemberSpec(
            action="set_campus_svi_inputs",
            description=(
                "Compare and set Campus Fabric SVI entries under campusServices."
            ),
            required=["workspace_id", "expected_inputs_sha256", "operations"],
            properties={
                **workspace_id,
                "expected_inputs_sha256": {
                    "type": "string",
                    "description": (
                        "64-hex inputs_sha256 from studios.inputs for "
                        "studio-avd-campus-fabric."
                    ),
                },
                "operations": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": (
                        "Campus SVI edits: op upsert_svi with entry, or remove_svi "
                        "with id. Match by integer VLAN id."
                    ),
                },
                "campus_tag": {
                    "type": "string",
                    "default": "Campus:campus-1709",
                    "description": "campusServices tags.query to target.",
                },
                "pod_tag": {
                    "type": "string",
                    "default": "Campus-Pod:1",
                    "description": "campusPodsServices tags.query to target.",
                },
                **confirmation,
            },
            call=studios_write_set_campus_svi_inputs,
        ),
        "set_telemetry_inputs": MemberSpec(
            action="set_telemetry_inputs",
            description=(
                "Compare and set Streaming Telemetry Agent onboarding profiles "
                "and profile assignments."
            ),
            required=["workspace_id", "expected_inputs_sha256", "operations"],
            properties={
                **workspace_id,
                "expected_inputs_sha256": {
                    "type": "string",
                    "description": (
                        "64-hex inputs_sha256 from studios.inputs for "
                        "studio-telemetry-config."
                    ),
                },
                "operations": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": (
                        "Telemetry edits: upsert_onboarding_profile, "
                        "remove_onboarding_profile, set_profile_assignment, "
                        "patch_onboarding_profile."
                    ),
                },
                **confirmation,
            },
            call=studios_write_set_telemetry_inputs,
        ),
        "set_event_handlers": MemberSpec(
            action="set_event_handlers",
            description=(
                "Compare and set EOS event handlers that run a script in "
                "/mnt/flash on named devices."
            ),
            required=["workspace_id", "expected_inputs_sha256", "operations"],
            properties={
                **workspace_id,
                "expected_inputs_sha256": {
                    "type": "string",
                    "description": (
                        "64-hex inputs_sha256 from studios.inputs for "
                        "studio-eos-event-handler-pkg."
                    ),
                },
                "operations": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": (
                        "Event handler edits: upsert_event_handler {query, "
                        "handler: {handlerName, triggerType on-boot|on-logging, "
                        "actionCommand, loggingRegex, loggingPollInterval, delay, "
                        "timeout, timeoutTerminate, asynchronous}}, or "
                        "remove_event_handler {query, handlerName}. query is "
                        "'device:SER1 OR device:SER2'."
                    ),
                },
                **confirmation,
            },
            call=studios_write_set_event_handlers,
        ),
    }
