"""Keep application lock contention inside an xdist worker, including children."""

import hashlib
import os
import re
from functools import lru_cache

from sqlalchemy import event
from sqlalchemy.engine import Engine

WORKER_ENV = ("PYTEST_XDIST_WORKER", "PYTEST_XDIST_TESTRUNUID")
LOCK_CALL = re.compile(
    r"\b(pg_(?:try_)?advisory_(?:xact_)?lock(?:_shared)?"
    r"|pg_advisory_unlock(?:_shared)?)\s*\(",
    re.IGNORECASE,
)


@lru_cache
def lock_namespace(worker, run_uid):
    if worker is None:
        return None
    if not re.fullmatch(r"gw[0-9]+", worker) or not re.fullmatch(
        r"[0-9a-f]{32}", run_uid or ""
    ):
        raise AssertionError("pytest worker locks require valid xdist run metadata")
    # The first int identifies the worker; the second remains the application's
    # lock key. A child's custom environment must retain both identity fields.
    digest = hashlib.blake2s(f"{run_uid}:{worker}".encode(), digest_size=4).digest()
    return int.from_bytes(digest, "big") & 0x7FFFFFFF


def rewrite_locks(statement, namespace):
    if namespace is None:
        return statement
    return LOCK_CALL.sub(lambda match: f"{match[1]}({namespace}, ", statement)


def isolate_locks(connection, cursor, statement, parameters, context, executemany):
    if connection.engine.url.database == "maple_test":
        namespace = lock_namespace(*(os.environ.get(key) for key in WORKER_ENV))
        statement = rewrite_locks(statement, namespace)
    return statement, parameters


def install():
    # sitecustomize and conftest can import the guard under different names.
    if not getattr(Engine, "pytest_parallel_locks", False):
        event.listen(Engine, "before_cursor_execute", isolate_locks, retval=True)
        Engine.pytest_parallel_locks = True
