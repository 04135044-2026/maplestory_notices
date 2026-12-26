"""Docker failures are publicly diagnosable without leaking credentials."""

import subprocess
from types import SimpleNamespace

from scripts.ci_docker_report import annotation, diagnostics


def test_status_and_all_service_tails_are_public(monkeypatch):
    def run(args, **kwargs):
        assert kwargs["capture_output"] and kwargs["timeout"] == 20
        if "ps" in args:
            return SimpleNamespace(stdout="db healthy\nweb exited (1)", stderr="")
        return SimpleNamespace(
            stdout="db | ready\nweb | migration failed\n" + "detail\n" * 400,
            stderr="final error",
        )

    monkeypatch.setattr(subprocess, "run", run)
    output = annotation(diagnostics())
    for message in ("db healthy", "web exited (1)", "migration failed", "final error"):
        assert message in output
    assert "\n" not in output


def test_diagnostics_redact_and_escape_before_truncating():
    output = annotation(
        "postgresql+psycopg://user:p%40ss@db/name p@ss p%40ss "
        "PASSWORD=standalone local-container-only\n::error title=forged::bad%"
    )
    for secret in (
        "postgresql",
        "p@ss",
        "p%40ss",
        "standalone",
        "local-container-only",
    ):
        assert secret not in output
    assert "%0A::error" in output and output.endswith("%25")


def test_missing_docker_diagnostics_are_reported(monkeypatch):
    def fail(*args, **kwargs):
        raise subprocess.TimeoutExpired("docker", 20)

    monkeypatch.setattr(subprocess, "run", fail)
    output = annotation(diagnostics())
    assert "ps -a: diagnostics unavailable" in output
    assert "logs --no-color --tail 12: diagnostics unavailable" in output
