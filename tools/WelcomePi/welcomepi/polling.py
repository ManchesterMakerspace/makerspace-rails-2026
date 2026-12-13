"""Carry a periodic job's cancellation gate to each database or HTTP read."""
from concurrent.futures import CancelledError
from contextvars import ContextVar

_active = ContextVar("periodic_read", default=None)


def next_retry_delay(previous):
    """Back off transient failures from five seconds to five minutes."""
    return min(300, previous * 2) if previous else 5


def check():
    paused = _active.get()
    if paused is not None and paused():
        raise CancelledError()


def run(paused, function, *args):
    token = _active.set(paused)
    try:
        check()
        return function(*args)
    finally:
        _active.reset(token)


class ReadCursor:
    def __init__(self, cursor):
        self.cursor = cursor

    def __iter__(self):
        return self

    def __next__(self):
        check()
        return next(self.cursor)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.cursor.close()

    def __getattr__(self, name):
        # Query options such as sort, limit, batch_size and max_time_ms chain.
        def option(*args, **kwargs):
            getattr(self.cursor, name)(*args, **kwargs)
            return self
        return option


class ReadCollection:
    def __init__(self, collection):
        self.collection = collection

    def with_options(self, **options):
        return ReadCollection(self.collection.with_options(**options))

    def __getattr__(self, name):
        def read(*args, **kwargs):
            check()
            value = getattr(self.collection, name)(*args, **kwargs)
            return ReadCursor(value) if name in ("find", "aggregate") else value
        return read


class ReadDatabase:
    def __init__(self, database):
        self.database = database
        self.client = database.client

    def __getitem__(self, name):
        return ReadCollection(self.database[name])

    __getattr__ = __getitem__
