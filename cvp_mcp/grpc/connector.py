import logging
from collections.abc import Mapping, Sequence

from cloudvision.Connector.grpc_client import GRPCClient, create_query

from cvp_mcp.env import normalize_api_token


def find_frozen_dicts(obj, path="root"):
    if hasattr(obj, "__class__") and "frozendict" in str(type(obj)).lower():
        logging.debug(f"Found FrozenDict at {path}: {type(obj)}")
    elif isinstance(obj, dict):
        for key, value in obj.items():
            find_frozen_dicts(value, f"{path}.{key}")
    elif isinstance(obj, (list, tuple)):
        for i, item in enumerate(obj):
            find_frozen_dicts(item, f"{path}[{i}]")


def serialize_cloudvision_data(data):
    """Serialize CloudVision data structures to JSON, handling FrozenDict objects"""

    def convert_frozen_dicts(obj):
        if hasattr(obj, "__class__") and "FrozenDict" in str(type(obj)):
            # Nested values are FrozenDicts too, so convert all the way down.
            return {k: convert_frozen_dicts(v) for k, v in obj.items()}
        elif isinstance(obj, dict):
            return {k: convert_frozen_dicts(v) for k, v in obj.items()}
        elif isinstance(obj, (list, tuple)):
            return [convert_frozen_dicts(item) for item in obj]
        return obj

    converted = convert_frozen_dicts(data)
    return converted


def get(client, dataset, pathElts, dtype: str = "device"):
    """Run a unary Get for a path. ``dataset`` is the Connector dataset name (device serial or e.g. analytics)."""
    result = {}
    query = [create_query([(pathElts, [])], dataset, dtype)]

    for batch in client.get(query):
        for notif in batch["notifications"]:
            bug_info = serialize_cloudvision_data(notif["updates"])
            result.update(bug_info)
    return result


def get_device_path(client, device_id: str, pathElts: list):
    """Query the device streaming dataset for ``device_id`` at ``pathElts``."""
    return get(client, device_id, pathElts, dtype="device")


def conn_get_info_bugs(datadict, bug_ids):
    """
    Returns an array of information about each bug id
    """
    all_bugs = {}
    dataset = "analytics"
    cvp = (datadict.get("cvp") or "").strip()
    if cvp and ":" not in cvp:
        cvp = f"{cvp}:443"
    cv_addr = cvp
    token = normalize_api_token(datadict.get("cvtoken"))
    if not bug_ids:
        return all_bugs
    # One request for every bug; the notification path says which one it is.
    base = ["BugAlerts", "bugs"]
    queries = [create_query([([*base, b], [])], dataset) for b in bug_ids]
    by_key = {str(b): b for b in bug_ids}
    with GRPCClient(grpcAddr=cv_addr, tokenValue=token) as client:
        try:
            for batch in client.get(queries):
                for notif in batch["notifications"]:
                    path = notif.get("path_elements") or []
                    if len(path) <= len(base):
                        continue
                    bug_id = by_key.get(path_key(path[len(base)]))
                    if bug_id is not None:
                        updates = serialize_cloudvision_data(notif["updates"])
                        all_bugs.setdefault(bug_id, {}).update(updates)
            for bug_id in bug_ids:
                all_bugs.setdefault(bug_id, {})
        except Exception as e:
            logging.error(f"Get Bugs: {e}")
    return all_bugs


def get_device_path_either(client, device_id: str, pathElts: list):
    """Query ``pathElts``, tolerating a caller that repeated the device serial.

    ``create_query`` already sets ``dataset.name`` to ``device_id``, so a path
    that repeats the serial as its first element returns zero keys on this
    tenant. Try the de-prefixed form first and fall back to the path as given,
    so callers built either way keep working.
    """
    stripped = list(pathElts[1:]) if pathElts and pathElts[0] == device_id else None
    if stripped:
        try:
            result = get_device_path(client, device_id, stripped)
        except Exception as e:
            # The de-prefixed form failing is not evidence the path is wrong;
            # fall through to the as-given form rather than propagating and
            # reporting the whole query as empty.
            logging.debug("get_device_path_either stripped form failed: %s", e)
        else:
            if result:
                return result
    return get_device_path(client, device_id, list(pathElts))


def path_key(element) -> str:
    """Render a path element as a dict key.

    Keyed nodes are not always plain strings: VLAN ids arrive as
    ``FrozenDict {'value': 5}``, which would otherwise stringify to
    ``<FrozenDict {'value': 5}>`` and surface as a VLAN literally named that.
    """
    if isinstance(element, Mapping):
        if len(element) == 1 and "value" in element:
            return str(element["value"])
        return str(dict(element))
    return str(element)


def get_device_path_keyed(
    client,
    device_id: str,
    pathElts: list,
    dtype: str = "device",
    *,
    key_index: int = -1,
    keys: Sequence[str] = (),
):
    """Get a path, keyed by a path element from each notification.

    ``get`` merges every notification's ``updates`` into one dict, which drops
    the path and so collapses sibling nodes onto each other: a query for
    ``.../intfConfig/*`` returned one interface's 39 attribute names instead of
    the 61 interfaces. Keying by the notification path keeps them apart.

    ``key_index`` selects which path element becomes the dict key (default
    ``-1``, the last element). Use ``-2`` when every notification ends in the
    same literal (e.g. ``.../intfStatus/<Port-Channel>/member``) so siblings
    are keyed by the element before it instead of collapsing onto one entry.
    Notifications whose path is too short for ``key_index`` are skipped.

    ``keys`` asks the server for only those attributes of each node. A node
    that has none of them is not returned at all, so include one it always has.
    """
    result: dict = {}
    query = [create_query([(pathElts, list(keys))], device_id, dtype)]
    for batch in client.get(query):
        for notif in batch["notifications"]:
            updates = serialize_cloudvision_data(notif["updates"])
            path = notif.get("path_elements") or []
            if path:
                try:
                    key = path_key(path[key_index])
                except IndexError:
                    continue
                # One node can arrive as several notifications; merge them.
                if isinstance(updates, dict) and isinstance(result.get(key), dict):
                    result[key].update(updates)
                else:
                    result[key] = updates
            elif isinstance(updates, dict):
                result.update(updates)
    return result
