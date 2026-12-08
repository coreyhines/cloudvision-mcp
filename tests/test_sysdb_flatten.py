"""A single-key connector reply must not consume the key that names the entity.

``flatten_nested_device_map`` unwrapped every single-key dict whose child lacked
Name/name/value/operStatus, up to six levels. A reply with exactly one wrapper
level and exactly one entity under it (``{"default": {"10.99.0.0/24": {...}}}``)
lost the entity's own prefix to a second unwrap, so ``grpc_get_routes`` iterated
the prefix's *attributes*, found no dict-valued record, and answered "no route
data at known paths" for a device that had a route.
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

from cvp_mcp.grpc import routing
from cvp_mcp.grpc.sysdb_parse import flatten_nested_device_map

DD = {"cvp": "cvp.example.com", "cvtoken": "tok"}
SER = "JPE12345678"

_TWO_PREFIXES = {
    "default": {
        "10.99.0.0/24": {"protocol": "BGP"},
        "10.98.0.0/24": {"protocol": "IS-IS"},
    }
}
_ONE_PREFIX = {"default": {"10.99.0.0/24": {"protocol": "BGP"}}}


@contextmanager
def _connector(reply: dict):
    with patch.object(routing, "GRPCClient") as client_cls:
        client = client_cls.return_value
        client.__enter__ = lambda *a: client
        client.__exit__ = lambda *a: False
        with patch.object(routing, "normalize_api_token", side_effect=lambda t: t):
            with patch.object(routing, "get_device_path_either", return_value=reply):
                with patch.object(
                    routing, "serialize_cloudvision_data", side_effect=lambda d: d
                ):
                    yield


def _routes(reply: dict) -> dict:
    with _connector(reply):
        return routing.grpc_get_routes(DD, SER, vrf="default")


def test_one_prefix_vrf_keeps_its_route_row():
    out = _routes(_ONE_PREFIX)
    assert [row["destination"] for row in out["items"]] == ["10.99.0.0/24"]
    assert out["items"][0]["detail"] == {"protocol": "BGP"}
    assert out["items"][0]["vrf"] == "default"


def test_one_prefix_vrf_reports_full_coverage():
    out = _routes(_ONE_PREFIX)
    assert out["warnings"] == []
    assert out["coverage"] == "full"


def test_two_prefix_vrf_still_unwraps_its_single_wrapper():
    out = _routes(_TWO_PREFIXES)
    assert [row["destination"] for row in out["items"]] == [
        "10.98.0.0/24",
        "10.99.0.0/24",
    ]


def test_multi_key_reply_is_untouched():
    reply = {"10.99.0.0/24": {"protocol": "BGP"}, "10.98.0.0/24": {"protocol": "BGP"}}
    out = _routes(reply)
    assert [row["destination"] for row in out["items"]] == [
        "10.98.0.0/24",
        "10.99.0.0/24",
    ]


def test_device_with_no_routes_still_reports_the_warning():
    out = _routes({"default": {}})
    assert out["items"] == []
    assert out["warnings"] == ["no_route_data_at_known_paths"]
    assert out["coverage"] == "partial"


def test_flatten_strips_exactly_one_wrapper_level():
    assert flatten_nested_device_map({"Sysdb": {"a": {"b": 1}}}) == {"a": {"b": 1}}


def test_flatten_keeps_a_second_single_key_as_an_entity():
    assert flatten_nested_device_map({"default": {"10.99.0.0/24": {"p": "BGP"}}}) == {
        "10.99.0.0/24": {"p": "BGP"}
    }


def test_flatten_stops_before_a_leaf_scalar_payload():
    assert flatten_nested_device_map({"Ethernet1": {"operStatus": "up"}}) == {
        "Ethernet1": {"operStatus": "up"}
    }
    assert flatten_nested_device_map({"Arista": {"name": "leaf1"}}) == {
        "Arista": {"name": "leaf1"}
    }


def test_flatten_still_strips_the_device_key_off_a_plain_payload():
    assert flatten_nested_device_map({"Sysdb": {"version": "4.31.0"}}) == {
        "version": "4.31.0"
    }


def test_flatten_leaves_multi_key_and_empty_replies_alone():
    assert flatten_nested_device_map({"a": {"x": 1}, "b": {"y": 2}}) == {
        "a": {"x": 1},
        "b": {"y": 2},
    }
    assert flatten_nested_device_map({}) == {}
