from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pika

import common.rabbit as rabbit
from common.errors import InvalidMessageError
from common.rabbit import JsonPublisher, declare_topology, dispatch_delivery, parse_envelope


class _FakeChannel:
    def __init__(self, *, nack_error=False, publish_error=None):
        self.acks = []
        self.nacks = []
        self.nack_error = nack_error
        self.publish_error = publish_error
        self.exchanges = []
        self.queues = []
        self.bindings = []
        self.published = []
        self.confirm_enabled = False
        self.is_closed = False
        self.is_open = True

    def basic_ack(self, delivery_tag):
        self.acks.append(delivery_tag)

    def basic_nack(self, delivery_tag, requeue):
        self.nacks.append((delivery_tag, requeue))
        if self.nack_error:
            raise RuntimeError("channel closed")

    def exchange_declare(self, **kwargs):
        self.exchanges.append(kwargs)

    def queue_declare(self, **kwargs):
        self.queues.append(kwargs)

    def queue_bind(self, **kwargs):
        self.bindings.append(kwargs)

    def confirm_delivery(self):
        self.confirm_enabled = True

    def basic_publish(self, **kwargs):
        if self.publish_error is not None:
            raise self.publish_error
        self.published.append(kwargs)


class _DummyLogger:
    def __init__(self):
        self.errors = []
        self.exceptions = []
        self.infos = []

    def error(self, message, *args, **kwargs):
        self.errors.append((message, args, kwargs))

    def exception(self, message, *args, **kwargs):
        self.exceptions.append((message, args, kwargs))

    def info(self, message, *args, **kwargs):
        self.infos.append((message, args, kwargs))


class _FakeConnection:
    def __init__(self, channel):
        self.channel_obj = channel
        self.is_open = True
        self.is_closed = False
        self.closed = False
        self.process_events_calls = []
        self.process_events_error = None

    def channel(self):
        return self.channel_obj

    def process_data_events(self, time_limit=None):
        self.process_events_calls.append(time_limit)
        if self.process_events_error is not None:
            raise self.process_events_error

    def close(self):
        self.closed = True
        self.is_open = False
        self.is_closed = True


def _method(tag=1, *, exchange="vymmarket.events", routing_key="payment.requested"):
    return SimpleNamespace(
        delivery_tag=tag,
        exchange=exchange,
        routing_key=routing_key,
    )


def test_dispatch_valid_json_passes_dict_to_handler():
    channel = _FakeChannel()
    logger = _DummyLogger()
    received = []

    def handler(ch, method, properties, envelope):
        assert isinstance(envelope, dict)
        received.append(envelope)
        ch.basic_ack(delivery_tag=method.delivery_tag)

    message = (
        '{"message_id": "%s", "event_type": "payment.requested", '
        '"payload": {"order_id": "o-1"}}' % uuid4()
    )
    dispatch_delivery(
        channel,
        _method(5),
        None,
        message.encode("utf-8"),
        handler=handler,
        logger=logger,
        queue="q",
    )
    assert len(received) == 1
    assert received[0]["payload"] == {"order_id": "o-1"}
    assert channel.acks == [5]
    assert channel.nacks == []


def test_dispatch_malformed_json_goes_to_dlq():
    channel = _FakeChannel()
    dispatch_delivery(
        channel,
        _method(3),
        None,
        b"{broken",
        handler=lambda *args: None,
        logger=_DummyLogger(),
        queue="q",
    )
    assert channel.nacks == [(3, False)]
    assert channel.acks == []


def test_dispatch_non_utf8_goes_to_dlq():
    channel = _FakeChannel()
    dispatch_delivery(
        channel,
        _method(4),
        None,
        b"\xff\xfe",
        handler=lambda *args: None,
        logger=_DummyLogger(),
        queue="q",
    )
    assert channel.nacks == [(4, False)]


def test_dispatch_invalid_message_goes_to_dlq():
    channel = _FakeChannel()

    def handler(*args):
        raise InvalidMessageError("bad contract")

    dispatch_delivery(
        channel,
        _method(6),
        None,
        b"{}",
        handler=handler,
        logger=_DummyLogger(),
        queue="q",
    )
    assert channel.nacks == [(6, False)]


def test_dispatch_transient_error_republishes_with_retry_header_and_acks():
    channel = _FakeChannel()
    sleeps = []
    body = b'{"message_id": "x"}'
    properties = pika.BasicProperties(
        delivery_mode=2,
        content_type="application/json",
        message_id="msg-1",
        correlation_id="corr-1",
        type="payment.requested",
        headers={"x-existing": "1"},
    )

    def handler(*args):
        raise RuntimeError("db down")

    dispatch_delivery(
        channel,
        _method(7),
        properties,
        body,
        handler=handler,
        logger=_DummyLogger(),
        queue="q",
        sleep=sleeps.append,
        max_attempts=3,
        retry_base_delay=1.0,
    )
    assert sleeps == [1.0]
    assert channel.acks == [7]
    assert channel.nacks == []
    assert len(channel.published) == 1
    published = channel.published[0]
    assert published["exchange"] == "vymmarket.events"
    assert published["routing_key"] == "payment.requested"
    assert published["body"] == body
    assert published["mandatory"] is True
    retry_props = published["properties"]
    assert isinstance(retry_props, pika.BasicProperties)
    assert retry_props.delivery_mode == 2
    assert retry_props.content_type == "application/json"
    assert retry_props.message_id == "msg-1"
    assert retry_props.correlation_id == "corr-1"
    assert retry_props.type == "payment.requested"
    assert retry_props.headers["x-existing"] == "1"
    assert retry_props.headers["x-retry-count"] == 1
    assert "RuntimeError: db down" in retry_props.headers["x-last-error"]


def test_dispatch_second_failure_uses_exponential_backoff_and_increments_header():
    channel = _FakeChannel()
    sleeps = []
    properties = pika.BasicProperties(
        headers={"x-retry-count": 1},
        delivery_mode=2,
    )

    def handler(*args):
        raise RuntimeError("still down")

    dispatch_delivery(
        channel,
        _method(8),
        properties,
        b"{}",
        handler=handler,
        logger=_DummyLogger(),
        queue="q",
        sleep=sleeps.append,
        max_attempts=5,
        retry_base_delay=1.0,
    )
    assert sleeps == [2.0]
    assert channel.acks == [8]
    assert channel.published[0]["properties"].headers["x-retry-count"] == 2


def test_dispatch_max_attempts_sends_to_dlq():
    channel = _FakeChannel()
    sleeps = []
    properties = pika.BasicProperties(headers={"x-retry-count": 4})

    def handler(*args):
        raise RuntimeError("permanent")

    dispatch_delivery(
        channel,
        _method(9),
        properties,
        b"{}",
        handler=handler,
        logger=_DummyLogger(),
        queue="q",
        sleep=sleeps.append,
        max_attempts=5,
    )
    assert sleeps == []
    assert channel.published == []
    assert channel.acks == []
    assert channel.nacks == [(9, False)]


def test_dispatch_first_failure_with_max_attempts_one_goes_to_dlq():
    channel = _FakeChannel()

    def handler(*args):
        raise RuntimeError("boom")

    dispatch_delivery(
        channel,
        _method(10),
        None,
        b"{}",
        handler=handler,
        logger=_DummyLogger(),
        queue="q",
        sleep=lambda seconds: None,
        max_attempts=1,
    )
    assert channel.nacks == [(10, False)]
    assert channel.acks == []


def test_dispatch_republish_failure_requeues_original():
    channel = _FakeChannel(publish_error=RuntimeError("publish failed"))

    def handler(*args):
        raise RuntimeError("db down")

    dispatch_delivery(
        channel,
        _method(11),
        None,
        b"{}",
        handler=handler,
        logger=_DummyLogger(),
        queue="q",
        sleep=lambda seconds: None,
        max_attempts=3,
    )
    assert channel.acks == []
    assert channel.nacks == [(11, True)]


def test_dispatch_ignores_nack_failure_on_closed_channel():
    channel = _FakeChannel(
        nack_error=True,
        publish_error=RuntimeError("publish failed"),
    )

    def handler(*args):
        raise RuntimeError("boom")

    dispatch_delivery(
        channel,
        _method(12),
        None,
        b"{}",
        handler=handler,
        logger=_DummyLogger(),
        queue="q",
        sleep=lambda seconds: None,
    )
    assert channel.nacks == [(12, True)]


def test_dispatch_handles_none_properties_on_retry():
    channel = _FakeChannel()

    def handler(*args):
        raise RuntimeError("boom")

    dispatch_delivery(
        channel,
        _method(13, exchange="", routing_key=""),
        None,
        b"{}",
        handler=handler,
        logger=_DummyLogger(),
        queue="test-queue",
        sleep=lambda seconds: None,
    )
    assert channel.acks == [13]
    published = channel.published[0]
    assert published["routing_key"] == "test-queue"
    assert published["properties"].delivery_mode == 2
    assert published["properties"].headers["x-retry-count"] == 1


@pytest.mark.parametrize(
    "attempt,expected",
    [(1, 1.0), (2, 2.0), (3, 4.0), (4, 8.0), (10, 30.0)],
)
def test_calculate_retry_delay(attempt, expected):
    assert rabbit.calculate_retry_delay(attempt, 1.0) == expected


def test_declare_topology_declares_exchange_queues_and_dlq():
    channel = _FakeChannel()
    declare_topology(channel)
    exchanges = {item["exchange"] for item in channel.exchanges}
    queues = {item["queue"] for item in channel.queues}
    bindings = {(item["exchange"], item["routing_key"]) for item in channel.bindings}
    assert rabbit.EXCHANGE_NAME in exchanges
    assert rabbit.DLX_NAME in exchanges
    assert rabbit.PAYMENT_COMMANDS_QUEUE in queues
    assert rabbit.PAYMENT_RESULTS_QUEUE in queues
    assert rabbit.DLQ_NAME in queues
    assert (rabbit.EXCHANGE_NAME, rabbit.PAYMENT_REQUESTED_ROUTING_KEY) in bindings
    assert (rabbit.EXCHANGE_NAME, rabbit.PAYMENT_SUCCEEDED_ROUTING_KEY) in bindings
    assert (rabbit.EXCHANGE_NAME, rabbit.PAYMENT_FAILED_ROUTING_KEY) in bindings
    for queue in channel.queues:
        if queue["queue"] in (rabbit.PAYMENT_COMMANDS_QUEUE, rabbit.PAYMENT_RESULTS_QUEUE):
            assert queue["arguments"]["x-dead-letter-exchange"] == rabbit.DLX_NAME


def test_json_publisher_publish_sets_confirm_persistent_and_properties(monkeypatch):
    channel = _FakeChannel()
    connection = _FakeConnection(channel)
    calls = []

    def fake_connect(url):
        calls.append(url)
        return connection

    monkeypatch.setattr(rabbit, "connect_rabbit", fake_connect)
    publisher = JsonPublisher("amqp://example")
    envelope = {
        "message_id": str(uuid4()),
        "event_type": "payment.requested",
        "schema_version": 1,
        "correlation_id": "corr-1",
        "payload": {"order_id": "o-1"},
    }
    publisher.publish("payment.requested", envelope)

    assert calls == ["amqp://example"]
    assert channel.confirm_enabled is True
    assert len(channel.published) == 1
    published = channel.published[0]
    assert published["exchange"] == rabbit.EXCHANGE_NAME
    assert published["routing_key"] == "payment.requested"
    assert published["mandatory"] is True
    assert json.loads(published["body"].decode("utf-8")) == envelope
    props = published["properties"]
    assert isinstance(props, pika.BasicProperties)
    assert props.delivery_mode == 2
    assert props.content_type == "application/json"
    assert props.message_id == envelope["message_id"]
    assert props.correlation_id == "corr-1"
    assert props.type == "payment.requested"
    assert props.headers == {"schema_version": 1}

    publisher.close()
    assert connection.closed is True


def test_json_publisher_reconnects_when_connection_closed(monkeypatch):
    channel1 = _FakeChannel()
    conn1 = _FakeConnection(channel1)
    channel2 = _FakeChannel()
    conn2 = _FakeConnection(channel2)
    connections = iter([conn1, conn2])
    monkeypatch.setattr(rabbit, "connect_rabbit", lambda url: next(connections))
    publisher = JsonPublisher("amqp://example")
    publisher.ensure()
    conn1.is_closed = True
    conn1.is_open = False
    publisher.ensure()
    assert publisher.connection is conn2
    publisher.close()


def test_json_publisher_ensure_keeps_heartbeat_alive(monkeypatch):
    channel = _FakeChannel()
    connection = _FakeConnection(channel)
    monkeypatch.setattr(rabbit, "connect_rabbit", lambda url: connection)
    publisher = JsonPublisher("amqp://example")
    publisher.ensure()
    publisher.ensure()
    publisher.ensure()
    assert connection.process_events_calls == [0, 0]


def test_json_publisher_reconnects_if_heartbeat_processing_fails(monkeypatch):
    channel1 = _FakeChannel()
    conn1 = _FakeConnection(channel1)
    conn1.process_events_error = RuntimeError("connection lost")
    channel2 = _FakeChannel()
    conn2 = _FakeConnection(channel2)
    connections = iter([conn1, conn2])
    monkeypatch.setattr(rabbit, "connect_rabbit", lambda url: next(connections))
    publisher = JsonPublisher("amqp://example")
    publisher.ensure()
    publisher.ensure()
    assert conn1.closed is True
    assert publisher.connection is conn2
    publisher.close()


def test_parse_envelope_dict_from_dispatch_works():
    envelope = parse_envelope(
        {
            "message_id": str(uuid4()),
            "event_type": "payment.succeeded",
            "payload": {"order_id": str(uuid4())},
        },
        expected_event_types={"payment.succeeded", "payment.failed"},
    )
    assert envelope["event_type"] == "payment.succeeded"
    with pytest.raises(InvalidMessageError):
        parse_envelope({"message_id": "bad", "event_type": "x", "payload": {}})
