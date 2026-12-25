"""Preflight the local Windows website, then run app in this same process."""

import ctypes
import os
import runpy
import socket
import sys
import time
import traceback
from pathlib import Path

import psutil

from app.config import ROOT, Settings, postgres_url
from app.site_log import DailyLog

PORT = 3221


def disable_power_throttling():
    """Explicitly opt only this process out of Windows execution throttling."""
    if sys.platform != "win32":
        raise OSError(50, "Windows power throttling is unavailable")

    class PowerThrottlingState(ctypes.Structure):
        _fields_ = [
            ("Version", ctypes.c_uint32),
            ("ControlMask", ctypes.c_uint32),
            ("StateMask", ctypes.c_uint32),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.SetProcessInformation.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    kernel32.SetProcessInformation.restype = ctypes.c_int
    state = PowerThrottlingState(1, 1, 0)
    if not kernel32.SetProcessInformation(
        kernel32.GetCurrentProcess(), 4, ctypes.byref(state), ctypes.sizeof(state)
    ):
        raise ctypes.WinError(ctypes.get_last_error())


def configure_process_power(log):
    """Power tuning is best effort and must never prevent website startup."""
    try:
        disable_power_throttling()
    except Exception as exc:
        code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
        log.record(
            "WARNING: Could not disable Windows power throttling "
            f"(error code: {code if code is not None else 'unavailable'}, "
            f"{type(exc).__name__}); continuing website startup."
        )
    else:
        log.record("Windows power throttling disabled for this website process.")


def website_process(process, root):
    """Require both this checkout and a known Python website entry point."""
    if Path(process.cwd()).resolve() != root.resolve():
        return False
    args = process.cmdline()
    if not args or Path(args[0]).name.lower() not in {"python.exe", "pythonw.exe"}:
        return False
    args = args[1:]
    while args:
        arg, *args = args
        if arg == "-m":
            return args == ["app"]
        if arg in {"-X", "-W"} and args:
            args = args[1:]
        elif arg in {"-u", "-B"}:
            continue
        elif arg.startswith("-"):
            return False
        else:
            script = Path(arg)
            script = script if script.is_absolute() else root / script
            script = script.resolve()
            if script == root / "scripts/start_site.py":
                return not args
            # Recognize the earlier approved manual launches during cutover.
            return (
                not args
                and script.name == "launch.py"
                and script.is_relative_to(root / ".scratch/python-rewrite")
            )
    return False


def port_state(root, *, connections=None, process=None):
    connections = connections or psutil.net_connections
    process = process or psutil.Process
    try:
        listeners = [
            c
            for c in connections(kind="tcp")
            if c.status == psutil.CONN_LISTEN and c.laddr.port == PORT
        ]
        if not listeners:
            return "free"
        if all(c.pid and website_process(process(c.pid), root) for c in listeners):
            return "website"
        return "conflict"
    except (psutil.Error, OSError):
        # An unreadable owner is not evidence that the port is available.
        return "unknown"


def database_address(settings):
    if not settings.maple_py_database_url:
        raise ValueError("MAPLE_PY_DATABASE_URL is required")
    url = postgres_url(settings.maple_py_database_url, "maple_py")
    host = url.query.get("host", url.host or "localhost")
    port = int(url.query.get("port", url.port or 5432))
    if not isinstance(host, str) or not host or "," in host or not 1 <= port <= 65535:
        raise ValueError("A single TCP database host and port are required")
    return host, port


def wait_database(address, *, timeout=120, connect=None, clock=None, sleep=None):
    connect = connect or socket.create_connection
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    deadline = clock() + timeout
    while (remaining := deadline - clock()) > 0:
        try:
            with connect(address, timeout=min(2, remaining)):
                return True
        except OSError:
            remaining = deadline - clock()
            if remaining > 0:
                sleep(min(1, remaining))
    return False


def serve(log, *, root=ROOT, settings_factory=Settings, run_module=None):
    os.chdir(root)
    expected = root / ".venv/Scripts"
    if Path(sys.executable).parent.resolve() != expected.resolve():
        log.record("ERROR: Start with this project's .venv Python interpreter.")
        return 1
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    state = port_state(root)
    if state == "website":
        log.record("Website already owns port 3221; no duplicate was started.")
        return 0
    if state != "free":
        log.record(f"ERROR: Port 3221 owner is {state}; no process was started.")
        return 1
    settings = settings_factory()
    if settings.maple_py_port != PORT:
        log.record("ERROR: This launcher requires MAPLE_PY_PORT=3221.")
        return 1
    log.record("Waiting up to 120 seconds for PostgreSQL TCP readiness.")
    if not wait_database(database_address(settings)):
        log.record("ERROR: PostgreSQL did not become reachable within 120 seconds.")
        return 1
    # Recheck after waiting: another launch may have acquired the port meanwhile.
    state = port_state(root)
    if state != "free":
        log.record(f"Port 3221 became {state} while waiting; no process was started.")
        return 0 if state == "website" else 1
    configure_process_power(log)
    log.record(f"Starting website in foreground on port 3221 (PID {os.getpid()}).")
    (run_module or runpy.run_module)("app", run_name="__main__", alter_sys=True)
    return 0


def main():
    # pythonw has no console streams. Install redacted logs before app imports.
    log = DailyLog(ROOT / "logs")
    original = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = log
    try:
        return serve(log)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1 if exc.code else 0
    except Exception:
        traceback.print_exc()
        return 1
    finally:
        log.finish()
        sys.stdout, sys.stderr = original
