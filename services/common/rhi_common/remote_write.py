"""Prometheus's remote write, signed for Managed Prometheus (system design, 7.1; agent hosts, section 7).

The part every function that pushes its own metrics shares: the scaler (`rhi_scaler.metrics`), and
the sweeper, the hosts API and the host issuer (`rhi_common.host_metrics`). A function's bundle
holds `rhi_common` and its own package only (`rhi.packaging`), so the encoding and the sender live
here; the series' names live with whoever names them.

Remote write is a protobuf `WriteRequest`, compressed with snappy's block format and sent by an
HTTP POST signed with SigV4 for the service `aps`. The message types are declared here from a
descriptor, at import: nothing runs protoc and no generated code is checked in.
"""

from __future__ import annotations

import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import cramjam
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

SERVICE = "aps"
# How long one push may take: the function's own timeout bounds the run.
SEND_TIMEOUT_SECONDS = 10
HEADERS = {
    "Content-Type": "application/x-protobuf",
    "Content-Encoding": "snappy",
    "X-Prometheus-Remote-Write-Version": "0.1.0",
}


def _remote_write_types() -> tuple[Any, Any]:
    """`WriteRequest` and `TimeSeries` of Prometheus's remote write (`prompb`), from a descriptor."""
    # descriptor_pb2 builds its classes at import, from a serialized descriptor: ty cannot see them.
    file = descriptor_pb2.FileDescriptorProto(  # ty: ignore[missing-attribute]
        name="rhi_remote_write.proto", package="prometheus", syntax="proto3"
    )
    kinds = descriptor_pb2.FieldDescriptorProto  # ty: ignore[missing-attribute]

    def message(name: str, *fields: tuple[str, int, int, int, str]) -> None:
        declared = file.message_type.add(name=name)
        for field_name, number, kind, label, type_name in fields:
            added = declared.field.add(name=field_name, number=number, type=kind, label=label)
            if type_name:
                added.type_name = type_name

    one, many = kinds.LABEL_OPTIONAL, kinds.LABEL_REPEATED
    message("Label", ("name", 1, kinds.TYPE_STRING, one, ""), ("value", 2, kinds.TYPE_STRING, one, ""))
    message("Sample", ("value", 1, kinds.TYPE_DOUBLE, one, ""), ("timestamp", 2, kinds.TYPE_INT64, one, ""))
    message(
        "TimeSeries",
        ("labels", 1, kinds.TYPE_MESSAGE, many, ".prometheus.Label"),
        ("samples", 2, kinds.TYPE_MESSAGE, many, ".prometheus.Sample"),
    )
    message("WriteRequest", ("timeseries", 1, kinds.TYPE_MESSAGE, many, ".prometheus.TimeSeries"))
    # A pool of its own, so that nothing else declared under `prometheus` can clash. protobuf
    # defines the class's `__new__` only under a condition, which ty reads as possibly missing.
    pool = descriptor_pool.DescriptorPool()  # ty: ignore[possibly-missing-implicit-call]
    pool.Add(file)
    return (
        message_factory.GetMessageClass(pool.FindMessageTypeByName("prometheus.WriteRequest")),
        message_factory.GetMessageClass(pool.FindMessageTypeByName("prometheus.TimeSeries")),
    )


WriteRequest, TimeSeries = _remote_write_types()


@dataclass(frozen=True)
class Series:
    """One series: its name, its labels other than the name, and its samples (value, milliseconds)."""

    name: str
    labels: tuple[tuple[str, str], ...]
    samples: tuple[tuple[float, int], ...]


def encode(series: Iterable[Series]) -> bytes:
    """The remote-write body: a `WriteRequest`, compressed with snappy's block format."""
    request = WriteRequest()
    for one in series:
        timeseries = request.timeseries.add()
        # Remote write wants the labels sorted by name; `__name__` sorts first.
        for name, value in sorted((("__name__", one.name), *one.labels)):
            timeseries.labels.add(name=name, value=value)
        for value, timestamp in one.samples:
            timeseries.samples.add(value=value, timestamp=timestamp)
    return bytes(cramjam.snappy.compress_raw(request.SerializeToString()))


def decode(body: bytes) -> Any:
    """The `WriteRequest` of a remote-write body."""
    return WriteRequest.FromString(bytes(cramjam.snappy.decompress_raw(body)))


Sender = Callable[[str, Mapping[str, str], bytes], None]


def send_with_urllib(url: str, headers: Mapping[str, str], body: bytes) -> None:
    """POSTs the body; an answer that is not 2xx raises."""
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    with urllib.request.urlopen(request, timeout=SEND_TIMEOUT_SECONDS):
        pass


@dataclass(frozen=True)
class RemoteWriter:
    """Sends series to one workspace, signed with the credentials given, for the region given."""

    url: str
    region: str
    credentials: Any
    send: Sender = send_with_urllib

    def signed_headers(self, body: bytes) -> dict[str, str]:
        request = AWSRequest(method="POST", url=self.url, data=body, headers=dict(HEADERS))
        SigV4Auth(self.credentials, SERVICE, self.region).add_auth(request)
        return dict(request.headers.items())

    def push(self, series: Iterable[Series]) -> None:
        body = encode(series)
        self.send(self.url, self.signed_headers(body), body)
