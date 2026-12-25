"""Offline startup preflights; never launch the real site or register tasks."""

import subprocess
import sys
import textwrap
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import quote

import psutil
import pytest

from app import error_redaction, site_log, site_start
from app.config import Settings


def owner(root, *args):
    return SimpleNamespace(cwd=lambda: str(root), cmdline=lambda: ["python.exe", *args])


@pytest.mark.parametrize(
    "args",
    [
        ["-m", "app"],
        ["-u", "-X", "utf8", "-m", "app"],
        ["scripts/start_site.py"],
        [".scratch/python-rewrite/46-stage3/launch.py"],
    ],
)
def test_only_known_entry_points_in_this_checkout_are_our_site(tmp_path, args):
    assert site_start.website_process(owner(tmp_path, *args), tmp_path)
    assert not site_start.website_process(owner(tmp_path / "other", *args), tmp_path)


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["other.py"],
        ["other.py", "-m", "app"],
        ["-c", "import app"],
        ["-m", "another_app"],
        ["-m", "app", "--unrecognized"],
        [".scratch/other/launch.py"],
        ["scripts/../other.py"],
    ],
)
def test_similar_commands_are_not_mistaken_for_the_site(tmp_path, args):
    assert not site_start.website_process(owner(tmp_path, *args), tmp_path)


def listener(port=3221, pid=10):
    return SimpleNamespace(
        status=psutil.CONN_LISTEN, laddr=SimpleNamespace(port=port), pid=pid
    )


def test_port_ownership_free_same_site_foreign_and_unknown(tmp_path):
    def state(rows, factory=lambda _: owner(tmp_path, "-m", "app")):
        return site_start.port_state(
            tmp_path, connections=lambda **_: rows, process=factory
        )

    assert state([]) == "free"
    assert state([listener(5432)]) == "free"
    assert state([listener()]) == "website"
    assert state([listener()], lambda _: owner(tmp_path, "other.py")) == "conflict"
    assert state([listener(pid=None)]) == "conflict"

    def denied(_):
        raise psutil.AccessDenied()

    assert state([listener()], denied) == "unknown"

    def inaccessible(**_):
        raise psutil.AccessDenied()

    assert site_start.port_state(tmp_path, connections=inaccessible) == "unknown"


def test_database_address_uses_effective_settings_and_explicit_tcp_query():
    settings = Settings(_env_file=None, maple_py_database_url=None)
    # Construct synthetic settings without connecting to a database.
    settings = settings.model_copy(
        update={
            "maple_py_database_url": "postgresql://user:fake@db.invalid:5433/maple_py"
        }
    )
    assert site_start.database_address(settings) == ("db.invalid", 5433)
    settings = settings.model_copy(
        update={
            "maple_py_database_url": "postgresql://user:fake@db.invalid/maple_py?host=override.invalid&port=5555"
        }
    )
    assert site_start.database_address(settings) == ("override.invalid", 5555)
    with pytest.raises(ValueError):
        site_start.database_address(
            Settings(_env_file=None, maple_py_database_url=None)
        )


def test_wait_database_retries_then_succeeds_without_querying():
    tick, attempts = [0.0], []

    def connect(address, timeout):
        attempts.append((address, timeout))
        if len(attempts) < 3:
            raise OSError("synthetic unavailable")
        return nullcontext()

    assert site_start.wait_database(
        ("fake.invalid", 5433),
        connect=connect,
        clock=lambda: tick[0],
        sleep=lambda t: tick.__setitem__(0, tick[0] + t),
    )
    assert len(attempts) == 3 and tick[0] == 2
    assert all(a == ("fake.invalid", 5433) and t == 2 for a, t in attempts)


def test_wait_database_never_exceeds_two_minutes():
    tick, timeouts = [0.0], []

    def connect(address, timeout):
        timeouts.append(timeout)
        tick[0] += timeout
        raise OSError("password=must-not-be-logged")

    assert not site_start.wait_database(
        ("fake.invalid", 5433),
        connect=connect,
        clock=lambda: tick[0],
        sleep=lambda t: tick.__setitem__(0, tick[0] + t),
    )
    assert tick[0] == 120 and max(timeouts) <= 2


@pytest.fixture
def startup(tmp_path, monkeypatch):
    monkeypatch.setattr(site_start, "disable_power_throttling", lambda: None)
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "0")
    monkeypatch.setattr(sys, "executable", str(tmp_path / ".venv/Scripts/pythonw.exe"))
    monkeypatch.setattr(site_start, "port_state", lambda _: "free")
    monkeypatch.setattr(site_start, "wait_database", lambda _: True)
    monkeypatch.setattr(site_start.os, "chdir", lambda p: None)
    settings = SimpleNamespace(
        maple_py_port=3221,
        maple_py_database_url="postgresql://u:fake@fake.invalid:5433/maple_py",
    )
    lines, calls = [], []
    log = SimpleNamespace(record=lines.append)

    def run(run_module=None):
        return site_start.serve(
            log,
            root=tmp_path,
            settings_factory=lambda: settings,
            run_module=run_module or (lambda *a, **kw: calls.append((a, kw))),
        )

    return SimpleNamespace(
        run=run, lines=lines, calls=calls, settings=settings, root=tmp_path
    )


@pytest.mark.parametrize(
    "failure", [None, OSError(5, "denied"), RuntimeError("broken")]
)
def test_power_configuration_finishes_and_logs_before_site_load(
    startup, monkeypatch, failure
):
    events = []

    def configure():
        events.append("power")
        if failure:
            raise failure

    monkeypatch.setattr(
        site_start, "port_state", lambda _: events.append("port") or "free"
    )
    monkeypatch.setattr(
        site_start, "wait_database", lambda _: events.append("database") or True
    )

    def configure_and_check():
        assert events == ["port", "database", "port"]
        configure()

    monkeypatch.setattr(site_start, "disable_power_throttling", configure_and_check)

    def load(*args, **kwargs):
        assert events == ["port", "database", "port", "power"]
        assert "power throttling" in startup.lines[-2]
        events.append("app")

    assert startup.run(run_module=load) == 0
    assert events == ["port", "database", "port", "power", "app"]
    message = startup.lines[-2]
    if failure:
        assert "continuing website startup" in message
        assert (
            f"error code: {5 if isinstance(failure, OSError) else 'unavailable'}"
            in message
        )
    else:
        assert "power throttling disabled" in message


def test_non_windows_power_failure_is_logged_and_startup_continues(monkeypatch):
    # Test the platform guard without invoking any native API.
    monkeypatch.setattr(site_start.sys, "platform", "linux")
    lines = []
    site_start.configure_process_power(SimpleNamespace(record=lines.append))
    assert len(lines) == 1
    assert "error code: 50" in lines[0]
    assert "continuing website startup" in lines[0]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process power API")
def test_windows_child_process_really_disables_power_throttling():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            textwrap.dedent("""
            import ctypes
            from app.site_start import disable_power_throttling

            disable_power_throttling()
            class State(ctypes.Structure):
                _fields_ = [(name, ctypes.c_uint32) for name in
                            ('Version', 'ControlMask', 'StateMask')]
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.GetCurrentProcess.argtypes = []
            kernel.GetCurrentProcess.restype = ctypes.c_void_p
            kernel.GetProcessInformation.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
            kernel.GetProcessInformation.restype = ctypes.c_int
            state = State(1, 0, 0)
            if not kernel.GetProcessInformation(
                kernel.GetCurrentProcess(), 4, ctypes.byref(state), ctypes.sizeof(state)
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            assert (state.ControlMask, state.StateMask) == (1, 0), (
                state.ControlMask, state.StateMask)
            print('ControlMask=1 StateMask=0')
        """),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=site_start.ROOT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "ControlMask=1 StateMask=0"


@pytest.mark.parametrize(
    "state,code", [("website", 0), ("conflict", 1), ("unknown", 1)]
)
def test_existing_listener_does_not_start_or_wait_for_database(
    startup, monkeypatch, state, code
):
    monkeypatch.setattr(site_start, "port_state", lambda _: state)
    monkeypatch.setattr(
        site_start, "wait_database", lambda _: pytest.fail("must not wait")
    )
    assert startup.run() == code and not startup.calls
    assert "no " in startup.lines[-1].lower()


def test_database_timeout_is_a_failed_task_with_clear_log(startup, monkeypatch):
    monkeypatch.setattr(site_start, "wait_database", lambda _: False)
    assert startup.run() == 1 and not startup.calls
    assert "PostgreSQL" in startup.lines[-1] and "120 seconds" in startup.lines[-1]


def test_foreground_module_uses_same_interpreter_and_offline_environment(
    startup, monkeypatch
):
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)
    assert startup.run() == 0
    assert startup.calls == [(("app",), {"run_name": "__main__", "alter_sys": True})]
    assert (
        site_start.os.environ["HF_HUB_OFFLINE"]
        == site_start.os.environ["TRANSFORMERS_OFFLINE"]
        == "1"
    )


def test_interpreter_and_port_configuration_errors_do_not_launch(startup, monkeypatch):
    monkeypatch.setattr(sys, "executable", "wrong-python.exe")
    assert startup.run() == 1 and not startup.calls
    monkeypatch.setattr(
        sys, "executable", str(startup.root / ".venv/Scripts/pythonw.exe")
    )
    startup.settings.maple_py_port = 4000
    assert startup.run() == 1


@pytest.mark.parametrize("state,code", [("website", 0), ("conflict", 1)])
def test_port_is_rechecked_after_waiting_for_database(
    startup, monkeypatch, state, code
):
    states = iter(["free", state])
    monkeypatch.setattr(site_start, "port_state", lambda _: next(states))
    assert startup.run() == code and not startup.calls


@pytest.fixture
def synthetic_secrets(monkeypatch):
    config = {
        "MAPLE_PY_DATABASE_URL": "postgresql://u:encoded%40password@fake.invalid/maple_py",
        "GEMINI_API_KEY": "synthetic-api-key",
        "DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/123/synthetic-hook",
    }
    monkeypatch.setattr(site_log, "dotenv_values", lambda _: config)
    monkeypatch.setattr(error_redaction, "dotenv_values", lambda _: config)
    return config


def test_daily_logs_rotate_and_redact_streams_and_exception_text(
    tmp_path, synthetic_secrets
):
    dates = iter(
        [datetime(2026, 12, 9, 23, 59, tzinfo=UTC), datetime(2026, 12, 10, tzinfo=UTC)]
    )
    log = site_log.DailyLog(tmp_path / "logs", clock=lambda: next(dates))
    log.write(
        "password=unconfigured-secret "
        + synthetic_secrets["MAPLE_PY_DATABASE_URL"]
        + "\n"
    )
    log.write("synthetic-api-")
    log.flush()
    assert len(list((tmp_path / "logs").iterdir())) == 1
    log.write("key encoded@password " + synthetic_secrets["DISCORD_WEBHOOK_URL"] + "\n")
    files = sorted((tmp_path / "logs").iterdir())
    assert [p.name for p in files] == ["site-2026-12-09.log", "site-2026-12-10.log"]
    text = "".join(p.read_text(encoding="utf-8") for p in files)
    assert "[已遮蔽]" in text
    for value in [
        *synthetic_secrets.values(),
        "encoded%40password",
        "encoded@password",
        "unconfigured-secret",
    ]:
        assert value not in text


def test_url_encoded_configured_secrets_cannot_leak_in_access_logs(synthetic_secrets):
    encoded = [quote(value, safe="") for value in synthetic_secrets.values()]
    result = site_log.redact_line("GET /?q=" + "&value=".join(encoded))
    assert all(value not in result for value in encoded)
    assert "[已遮蔽]" in result


def test_unreadable_redaction_configuration_fails_closed(monkeypatch):
    def broken(_):
        raise OSError("synthetic-secret")

    monkeypatch.setattr(site_log, "dotenv_values", broken)
    assert site_log.redact_line("anything secret") == error_redaction.MASK


def test_nested_redaction_warnings_cannot_recurse_or_leak(tmp_path, monkeypatch):
    log = site_log.DailyLog(tmp_path)

    def warning(_):
        log.write("nested-secret\n")
        return "safe"

    monkeypatch.setattr(site_log, "redact_line", warning)
    log.write("normal\n")
    text = next(tmp_path.iterdir()).read_text(encoding="utf-8")
    assert "nested-secret" not in text and "safe" in text


def test_unhandled_failure_and_exit_code_reach_scheduler_without_secret_leak(
    tmp_path, monkeypatch, synthetic_secrets
):
    log = site_log.DailyLog(tmp_path)
    monkeypatch.setattr(site_start, "DailyLog", lambda _: log)
    original = sys.stdout, sys.stderr

    def crash(_):
        print("synthetic-api-key")
        raise RuntimeError("encoded@password")

    monkeypatch.setattr(site_start, "serve", crash)
    assert site_start.main() == 1
    assert (sys.stdout, sys.stderr) == original
    text = next(tmp_path.iterdir()).read_text(encoding="utf-8")
    assert "synthetic-api-key" not in text and "encoded@password" not in text
    assert "RuntimeError" in text

    def fail(_):
        raise SystemExit(7)

    monkeypatch.setattr(site_start, "serve", fail)
    assert site_start.main() == 7
