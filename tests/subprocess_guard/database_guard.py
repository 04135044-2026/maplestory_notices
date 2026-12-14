"""Fail closed before pytest PostgreSQL connections leave the process."""

import inspect
import os
import shlex
import subprocess
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import Engine

try:
    from .parallel_locks import WORKER_ENV
    from .parallel_locks import install as install_parallel_locks
except ImportError:
    # sitecustomize imports this module from the guard directory itself.
    from parallel_locks import WORKER_ENV
    from parallel_locks import install as install_parallel_locks

GUARD_PATH = str(Path(__file__).resolve().parent)
PROTECTED_ENV = {
    "MAPLE_PY_DATABASE_URL": "",
    "MAPLE_NATIVE_DATABASE_URL": "",
    "MAPLE_DATABASE_URL": "",
    "PGDATABASE": "maple_test",
    "PYTHONUTF8": "1",
}


def protected_environment(environment):
    result = dict(environment)
    result.update(PROTECTED_ENV)
    for key in WORKER_ENV:
        if key in os.environ:
            result[key] = os.environ[key]
    result.pop("PGSERVICE", None)
    paths = result.get("PYTHONPATH", "").split(os.pathsep)
    result["PYTHONPATH"] = os.pathsep.join(
        [GUARD_PATH, *(p for p in paths if p and p != GUARD_PATH)]
    )
    return result


def require_test_database(database):
    if database != "maple_test":
        label = database if database in {"maple_py", "maple_native"} else "unapproved"
        raise AssertionError(f"pytest database guard: blocked {label}; use maple_test")


def check_conninfo(conninfo, kwargs):
    parsed = conninfo_to_dict(conninfo)
    database = kwargs.get("dbname")
    if database is None:
        database = parsed.get("dbname")
    if database is None and not (kwargs.get("service") or parsed.get("service")):
        database = os.environ.get("PGDATABASE")
    require_test_database(database)


def install():
    install_parallel_locks()
    os.environ.update(protected_environment(os.environ))
    os.environ.pop("PGSERVICE", None)
    if getattr(Engine.raw_connection, "pytest_database_guard", False):
        return
    original_raw = Engine.raw_connection

    def raw_connection(self, *args, **kwargs):
        if self.url.get_backend_name() == "postgresql":
            require_test_database(self.url.database)
        return original_raw(self, *args, **kwargs)

    raw_connection.pytest_database_guard = True
    Engine.raw_connection = raw_connection
    original_connect = psycopg.connect
    original_class_connect = psycopg.Connection.connect.__func__
    original_async_connect = psycopg.AsyncConnection.connect.__func__

    def connect(conninfo="", **kwargs):
        check_conninfo(conninfo, kwargs)
        return original_connect(conninfo, **kwargs)

    def class_connect(cls, conninfo="", **kwargs):
        check_conninfo(conninfo, kwargs)
        return original_class_connect(cls, conninfo, **kwargs)

    async def async_connect(cls, conninfo="", **kwargs):
        check_conninfo(conninfo, kwargs)
        return await original_async_connect(cls, conninfo, **kwargs)

    psycopg.connect = connect
    psycopg.Connection.connect = classmethod(class_connect)
    psycopg.AsyncConnection.connect = classmethod(async_connect)
    original_popen = subprocess.Popen
    popen_signature = inspect.signature(original_popen)

    class GuardedPopen(original_popen):
        def __init__(self, *args, **kwargs):
            bound = popen_signature.bind_partial(*args, **kwargs)
            command = bound.arguments.get("args", [])
            if isinstance(command, str):
                command = shlex.split(command, posix=os.name != "nt")
            if isinstance(command, (list, tuple)) and command:
                executable = Path(
                    str(bound.arguments.get("executable") or command[0]).strip('"')
                ).name.lower()
                if "python" in executable and any(
                    str(flag).startswith("-")
                    and not str(flag).startswith("--")
                    and set("IES").intersection(str(flag)[1:])
                    for flag in command[1:]
                ):
                    raise AssertionError("pytest database guard: Python startup bypass")
            environment = bound.arguments.get("env")
            bound.arguments["env"] = protected_environment(
                os.environ if environment is None else environment
            )
            super().__init__(*bound.args, **bound.kwargs)

    subprocess.Popen = GuardedPopen
