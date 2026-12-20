from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import uuid4

import common.outbox as outbox_module
from common.outbox import publish_pending_batch, run_outbox_relay


class _FakeTransaction:
    def __init__(self, conn):
        self.conn = conn
        self.entered = False
        self.exited = False
        self.exc_type = None

    def __enter__(self):
        self.entered = True
        self.conn.active_tx = True
        return self

    def __exit__(self, exc_type, exc, tb):
        self.exited = True
        self.exc_type = exc_type
        self.conn.active_tx = False
        return False


class _FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.result = []

    def execute(self, sql, params=None):
        self.conn.executed.append(
            {
                "sql": sql,
                "params": params,
                "in_tx": self.conn.active_tx,
            }
        )
        if "FROM outbox" in sql:
            self.result = list(self.conn.rows)
        else:
            self.result = []
        return self

    def fetchall(self):
        return self.result


class _FakeConn:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []
        self.transactions = []
        self.active_tx = False

    def cursor(self):
        return _FakeCursor(self)

    def transaction(self):
        tx = _FakeTransaction(self)
        self.transactions.append(tx)
        return tx


class _Ctx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakePool:
    def __init__(self, rows):
        self.conn = _FakeConn(rows)
        self.connection_calls = 0

    def connection(self):
        self.connection_calls += 1
        return _Ctx(self.conn)


class _FakePublisher:
    def __init__(
        self,
        *,
        pool=None,
        fail_routing_keys=None,
        fail_ensure=False,
        ensure_error=None,
    ):
        self.pool = pool
        self.fail_routing_keys = set(fail_routing_keys or [])
        self.fail_ensure = fail_ensure
        self.ensure_error = ensure_error
        self.published = []
        self.closed = 0
        self.ensure_calls = 0

    def ensure(self):
        self.ensure_calls += 1
        if self.ensure_error is not None:
            raise self.ensure_error
        if self.fail_ensure:
            raise RuntimeError("rabbit reconnect failed")

    def publish(self, routing_key, envelope):
        in_tx = self.pool.conn.active_tx if self.pool is not None else None
        if routing_key in self.fail_routing_keys:
            raise RuntimeError(f"fail publish {routing_key}")
        self.published.append((routing_key, envelope, in_tx))

    def close(self):
        self.closed += 1


class _RecordingLogger:
    def __init__(self):
        self.infos = []
        self.errors = []
        self.exceptions = []

    def info(self, message, *args, **kwargs):
        self.infos.append((message, args, kwargs))

    def error(self, message, *args, **kwargs):
        self.errors.append((message, args, kwargs))

    def exception(self, message, *args, **kwargs):
        self.exceptions.append((message, args, kwargs))


def _row(
    row_id: int,
    *,
    routing_key: str = "payment.requested",
    event_type: str = "payment.requested",
    attempts: int = 0,
) -> dict:
    return {
        "id": row_id,
        "event_id": uuid4(),
        "aggregate_id": uuid4(),
        "event_type": event_type,
        "routing_key": routing_key,
        "payload": {"order_id": f"order-{row_id}", "amount": 100},
        "correlation_id": "corr-1",
        "created_at": datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
        "attempts": attempts,
    }


def test_publish_pending_batch_empty():
    pool = _FakePool([])
    publisher = _FakePublisher(pool=pool)
    published, failed = publish_pending_batch(
        pool, publisher, logger=_RecordingLogger()
    )
    assert (published, failed) == (0, 0)
    assert publisher.published == []
    assert len(pool.conn.transactions) == 1
    assert pool.conn.transactions[0].exited
    select = pool.conn.executed[0]
    assert "attempts < %s" in select["sql"]
    assert select["params"] == (outbox_module.DEFAULT_OUTBOX_MAX_ATTEMPTS, 20)


def test_publish_pending_batch_publishes_outside_transaction_and_marks_published():
    row = _row(1)
    pool = _FakePool([row])
    publisher = _FakePublisher(pool=pool)
    logger = _RecordingLogger()
    published, failed = publish_pending_batch(pool, publisher, logger=logger)
    assert (published, failed) == (1, 0)
    assert len(publisher.published) == 1
    routing_key, envelope, in_tx = publisher.published[0]
    assert routing_key == "payment.requested"
    assert envelope["message_id"] == str(row["event_id"])
    assert envelope["payload"] == {"order_id": "order-1", "amount": 100}
    # Публикация обязательно вне DB-транзакции.
    assert in_tx is False
    assert len(pool.conn.transactions) == 2
    assert all(tx.entered and tx.exited for tx in pool.conn.transactions)
    assert all(item["in_tx"] for item in pool.conn.executed)
    updates = [
        item["params"]
        for item in pool.conn.executed
        if "SET status = 'PUBLISHED'" in item["sql"]
    ]
    assert updates == [(row["id"],)]
    assert logger.infos[0][0] == "Outbox event published"


def test_publish_pending_batch_failed_row_does_not_block_next_rows():
    row1 = _row(1, routing_key="bad.key")
    row2 = _row(2)
    pool = _FakePool([row1, row2])
    publisher = _FakePublisher(pool=pool, fail_routing_keys={"bad.key"})
    logger = _RecordingLogger()
    published, failed = publish_pending_batch(pool, publisher, logger=logger)
    assert (published, failed) == (1, 1)
    assert len(publisher.published) == 1
    assert publisher.published[0][1]["payload"]["order_id"] == "order-2"
    assert publisher.closed == 1
    assert publisher.ensure_calls == 1

    marked = [
        item["params"]
        for item in pool.conn.executed
        if "SET status = 'PUBLISHED'" in item["sql"]
    ]
    assert marked == [(row2["id"],)]
    failed_updates = [
        item["params"]
        for item in pool.conn.executed
        if "last_error = %s" in item["sql"]
    ]
    assert len(failed_updates) == 1
    assert failed_updates[0][1] == row1["id"]
    assert "fail publish bad.key" in failed_updates[0][0]


def test_publish_pending_batch_first_failure_still_publishes_later_rows():
    row1 = _row(1, routing_key="bad.key")
    row2 = _row(2)
    row3 = _row(3)
    pool = _FakePool([row1, row2, row3])
    publisher = _FakePublisher(pool=pool, fail_routing_keys={"bad.key"})
    published, failed = publish_pending_batch(pool, publisher, logger=_RecordingLogger())
    assert (published, failed) == (2, 1)
    assert [item[1]["payload"]["order_id"] for item in publisher.published] == [
        "order-2",
        "order-3",
    ]


def test_publish_pending_batch_reconnect_failure_leaves_rest_untouched():
    row1 = _row(1, routing_key="bad.key")
    row2 = _row(2)
    pool = _FakePool([row1, row2])
    publisher = _FakePublisher(
        pool=pool,
        fail_routing_keys={"bad.key"},
        fail_ensure=True,
    )
    published, failed = publish_pending_batch(pool, publisher, logger=_RecordingLogger())
    assert (published, failed) == (0, 1)
    assert publisher.published == []
    failed_updates = [
        item["params"]
        for item in pool.conn.executed
        if "last_error = %s" in item["sql"]
    ]
    assert len(failed_updates) == 1
    assert failed_updates[0][1] == row1["id"]
    marked = [item for item in pool.conn.executed if "SET status = 'PUBLISHED'" in item["sql"]]
    assert marked == []


def test_publish_pending_batch_quarantines_after_max_attempts():
    row = _row(1, routing_key="bad.key", attempts=4)
    pool = _FakePool([row])
    publisher = _FakePublisher(pool=pool, fail_routing_keys={"bad.key"})
    logger = _RecordingLogger()
    published, failed = publish_pending_batch(
        pool,
        publisher,
        max_attempts=5,
        logger=logger,
    )
    assert (published, failed) == (0, 1)
    assert any(
        message == "Outbox message quarantined after max attempts"
        for message, _, _ in logger.errors
    )


def test_publish_pending_batch_last_failure_does_not_reconnect():
    row = _row(1, routing_key="bad.key")
    pool = _FakePool([row])
    publisher = _FakePublisher(pool=pool, fail_routing_keys={"bad.key"})
    published, failed = publish_pending_batch(pool, publisher, logger=_RecordingLogger())
    assert (published, failed) == (0, 1)
    assert publisher.closed == 1
    assert publisher.ensure_calls == 0


def test_run_outbox_relay_stops_cleanly_on_interrupt(monkeypatch):
    publisher = _FakePublisher(ensure_error=KeyboardInterrupt())
    monkeypatch.setattr(outbox_module, "JsonPublisher", lambda url: publisher)
    run_outbox_relay(object(), "amqp://test", logger=_RecordingLogger())
    assert publisher.ensure_calls == 1
    assert publisher.closed == 1


def test_run_outbox_relay_retries_after_connection_failure(monkeypatch):
    publisher = _FakePublisher(ensure_error=RuntimeError("no rabbit"))
    monkeypatch.setattr(outbox_module, "JsonPublisher", lambda url: publisher)

    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        raise KeyboardInterrupt

    monkeypatch.setattr(outbox_module.time, "sleep", fake_sleep)
    run_outbox_relay(object(), "amqp://test", poll_interval=0.2, logger=_RecordingLogger())
    assert sleeps == [1.0]
    assert publisher.ensure_calls == 1
    assert publisher.closed == 1


def test_run_outbox_relay_sleeps_after_batch_failure(monkeypatch):
    publisher = _FakePublisher(ensure_error=None)
    monkeypatch.setattr(outbox_module, "JsonPublisher", lambda url: publisher)
    calls = []

    def fake_batch(*args, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return 1, 1
        raise KeyboardInterrupt

    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        raise KeyboardInterrupt

    monkeypatch.setattr(outbox_module, "publish_pending_batch", fake_batch)
    monkeypatch.setattr(outbox_module.time, "sleep", fake_sleep)
    run_outbox_relay(
        object(),
        "amqp://test",
        poll_interval=0.2,
        max_attempts=7,
        logger=_RecordingLogger(),
    )
    assert sleeps == [1.0]
    assert calls[0]["max_attempts"] == 7
    assert publisher.closed == 1
