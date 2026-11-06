"""Client for the cell entry store (gRPC service, see cells/proto)."""
from datetime import datetime, timezone
from threading import Lock

import grpc
from django.conf import settings
from google.protobuf import struct_pb2

from . import cell_pb2, cell_pb2_grpc  # noqa: F401

# Feed content is full HTML; allow large single messages and
# Search responses. The write path streams, so batches are not
# bounded by this.
MAX_MESSAGE_SIZE = 64 * 1024 * 1024


class CellClient:
    """Holds gRPC channels, one per cell address."""

    def __init__(self, addresses):
        self.addresses = addresses
        self._channels = {}
        self._lock = Lock()

    def address_for(self, user_id):
        return self.addresses[user_id % len(self.addresses)]

    def channel_for(self, user_id):
        return self.channel_for_address(self.address_for(user_id))

    def channel_for_address(self, address):
        with self._lock:
            if address not in self._channels:
                self._channels[address] = grpc.insecure_channel(address, options=[
                    ('grpc.max_send_message_length', MAX_MESSAGE_SIZE),
                    ('grpc.max_receive_message_length', MAX_MESSAGE_SIZE),
                ])
            return self._channels[address]

    def stub_for(self, user_id):
        return cell_pb2_grpc.CellStub(self.channel_for(user_id))


_client = CellClient(settings.CELLS)


def stub_for_user(user_id):
    return _client.stub_for(user_id)


def all_stubs():
    stubs = []
    for address in _client.addresses:
        stubs.append(cell_pb2_grpc.CellStub(_client.channel_for_address(address)))
    return stubs


_DATE_FORMATS = (
    '%Y-%m-%d',
    '%Y-%m-%dT%H:%M:%S.%f',
    '%Y-%m-%dT%H:%M:%S',
    '%Y-%m-%d %H:%M:%S',
)


def _date_to_ms(value):
    # ES date fields parse these string formats; date-only means UTC
    # midnight.
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(value, fmt)
        except ValueError:
            continue
        return int(dt.replace(tzinfo=timezone.utc).timestamp() * 1000)
    return None


def _value_of(value):
    if value is None:
        return struct_pb2.Value(null_value=0)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return struct_pb2.Value(number_value=int(value.timestamp() * 1000))
    if isinstance(value, str):
        ms = _date_to_ms(value)
        if ms is not None:
            return struct_pb2.Value(number_value=ms)
        return struct_pb2.Value(string_value=value)
    if isinstance(value, dict):
        return struct_pb2.Value(struct_value=struct_pb2.Struct(
            fields={str(k): _value_of(v) for k, v in value.items()}))
    if isinstance(value, (list, tuple)):
        return struct_pb2.Value(list_value=struct_pb2.ListValue(
            values=[_value_of(v) for v in value]))
    if isinstance(value, bool):
        return struct_pb2.Value(bool_value=value)
    if isinstance(value, int):
        return struct_pb2.Value(number_value=value)
    if isinstance(value, float):
        return struct_pb2.Value(number_value=value)
    raise TypeError('cannot convert {0!r} to a Struct value'.format(value))


def dict_to_struct(value):
    if not value:
        return struct_pb2.Struct()
    return struct_pb2.Struct(
        fields={str(k): _value_of(v) for k, v in value.items()})
