"""Wait for actual port/process shutdown, without controlling the real website."""

import json
from types import SimpleNamespace

import pytest

from app import reward_class_rollout as rollout


class Clock:
    def __init__(self):
        self.now = 0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, duration):
        self.sleeps.append(duration)
        self.now += duration


def process(pid, alive):
    return SimpleNamespace(
        pid=pid,
        is_running=alive,
        cmdline=lambda: ["pythonw.exe", "scripts/start_site.py"],
    )


def listener(pid=42):
    return SimpleNamespace(pid=pid)


def test_delayed_port_release_still_waits_for_original_process(monkeypatch):
    clock = Clock()
    original = process(42, lambda: clock.now < 0.75)
    monkeypatch.setattr(
        rollout, "site_listeners", lambda: [listener()] if clock.now < 0.5 else []
    )
    rollout.wait_for_site_stop([original], clock=clock.time, sleep=clock.sleep)
    assert clock.now == 0.75 and clock.sleeps == [0.25, 0.25, 0.25]


def test_stuck_listener_has_bounded_wait_and_pid_command_diagnostics(monkeypatch):
    clock = Clock()
    original = process(42, lambda: True)
    monkeypatch.setattr(rollout, "site_listeners", lambda: [listener()])
    monkeypatch.setattr(rollout.psutil, "Process", lambda _: original)
    with pytest.raises(rollout.SiteStopTimeout) as error:
        rollout.wait_for_site_stop(
            [original], timeout=0.6, clock=clock.time, sleep=clock.sleep
        )
    assert clock.now == pytest.approx(0.6)
    assert clock.sleeps == pytest.approx([0.25, 0.25, 0.1])
    assert error.value.diagnostics["listeners"] == [
        {"pid": 42, "command_line": ["pythonw.exe", "scripts/start_site.py"]}
    ]
    assert error.value.diagnostics["original_processes"][0]["pid"] == 42


def test_free_port_alone_does_not_allow_a_live_process(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(rollout, "site_listeners", lambda: [])
    with pytest.raises(rollout.SiteStopTimeout) as error:
        rollout.wait_for_site_stop(
            [process(42, lambda: True)],
            timeout=0.5,
            clock=clock.time,
            sleep=clock.sleep,
        )
    assert not error.value.diagnostics["listeners"]
    assert error.value.diagnostics["original_processes"][0]["pid"] == 42


def test_original_process_handles_are_captured_before_stopping(monkeypatch):
    original = process(42, lambda: True)
    monkeypatch.setattr(rollout, "site_listeners", lambda: [listener(), listener()])
    monkeypatch.setattr(rollout.psutil, "Process", lambda _: original)
    monkeypatch.setattr(rollout, "website_process", lambda p, root: p is original)
    assert rollout.original_site_processes() == [original]


def test_foreign_listener_prevents_task_control(monkeypatch, tmp_path):
    monkeypatch.setattr(rollout, "site_listeners", lambda: [listener()])
    monkeypatch.setattr(rollout.psutil, "Process", lambda _: process(42, lambda: True))
    monkeypatch.setattr(rollout, "website_process", lambda *_: False)
    monkeypatch.setattr(
        rollout.subprocess,
        "run",
        lambda *a, **kw: pytest.fail("No task control allowed"),
    )
    with pytest.raises(rollout.RolloutError, match="another process"):
        rollout.site("stop", tmp_path)


def test_site_waits_after_task_stop_command_and_continues_after_release(
    monkeypatch, tmp_path
):
    original = process(42, lambda: True)
    events = []
    monkeypatch.setattr(rollout, "original_site_processes", lambda: [original])
    monkeypatch.setattr(
        rollout.subprocess, "run", lambda *a, **kw: events.append("task-stop")
    )

    def wait(originals):
        assert originals == [original] and events == ["task-stop"]
        events.append("released")

    monkeypatch.setattr(rollout, "wait_for_site_stop", wait)
    rollout.site("stop", tmp_path)
    assert events == ["task-stop", "released"]


def test_timeout_diagnostics_are_saved_in_rollout_checkpoint(monkeypatch, tmp_path):
    # Drive only shutdown/checkpoint control; there is no real database or task.
    plan = {"plan_sha256": "approved"}
    monkeypatch.setattr(rollout, "load_artifacts", lambda _: ({}, [], []))
    monkeypatch.setattr(rollout, "read_plan", lambda *a, **kw: plan)
    monkeypatch.setattr(
        rollout,
        "Settings",
        lambda: SimpleNamespace(
            maple_py_read_only=False, maple_py_database_url="postgresql://fake/maple_py"
        ),
    )
    monkeypatch.setattr(
        rollout, "create_database", lambda _: SimpleNamespace(close=lambda: None)
    )
    from contextlib import nullcontext

    monkeypatch.setattr(rollout, "transaction", lambda *a, **kw: nullcontext(None))
    monkeypatch.setattr(rollout, "verify_plan", lambda *a, **kw: None)
    diagnostics = dict(
        port=3221,
        listeners=[dict(pid=42, command_line=["pythonw.exe", "scripts/start_site.py"])],
        original_processes=[],
    )

    def fail(*args):
        raise rollout.SiteStopTimeout(diagnostics)

    monkeypatch.setattr(rollout, "site", fail)
    with pytest.raises(RuntimeError):
        rollout.main(
            [
                "--database",
                "maple_py",
                "--apply",
                "--plan",
                "approved.json",
                "--output",
                str(tmp_path),
            ]
        )
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["phase"] == "stopping_site" and state["site_state"] == "stop_attempted"
    assert (
        state["stop_diagnostics"] == diagnostics
        and "Keep site offline" in state["recovery"]
    )
