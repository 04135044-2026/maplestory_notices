"""Exercise missing local prerequisites and the real CI output pipeline."""

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def test_default_source_skips_without_powershell(monkeypatch, tmp_path):
    import test_deploy_site as deploy

    monkeypatch.setattr(deploy.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        deploy.subprocess, "run", lambda *a, **kw: pytest.fail("must skip before spawn")
    )
    with pytest.raises(pytest.skip.Exception, match="Windows PowerShell required"):
        deploy.test_f1_cli_default_source(tmp_path)


def test_private_trial_skips_without_backup(monkeypatch, tmp_path):
    import conftest

    from app import organization_eval

    monkeypatch.setattr(
        organization_eval, "FROZEN", {str(tmp_path / "missing"): "hash"}
    )
    with pytest.raises(pytest.skip.Exception, match="backup, manifest or model calls"):
        conftest.private_trial_inputs.__wrapped__()


@pytest.mark.parametrize("fails", [False, True])
def test_ci_pipeline_preserves_pytest_status_and_output(tmp_path, fails):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("Bash required to exercise GitHub runner pipeline")
    workflow = (Path(__file__).parents[1] / ".github/workflows/ci.yml").read_text(
        encoding="utf-8"
    )
    block = workflow.split("- name: Python tests\n", 1)[1].split("      - name:", 1)[0]
    assert "shell: bash" in block
    script = "\n".join(line[10:] for line in block.split("run: |\n", 1)[1].splitlines())
    case = tmp_path / "test_pipeline.py"
    case.write_text(f"def test_pipeline():\n    assert {not fails}\n", encoding="utf-8")
    command = " ".join(
        shlex.quote(str(arg).replace("\\", "/"))
        for arg in [
            sys.executable,
            "-m",
            "pytest",
            case,
            "-q",
            "--tb=short",
            "--basetemp",
            tmp_path / "pytest-temp",
            "-p",
            "no:cacheprovider",
        ]
    )
    start = script.index("uv run pytest")
    end = script.index(" 2>&1", start)
    script = script[:start] + command + script[end:]
    result = subprocess.run(
        [bash, "-c", script],
        cwd=tmp_path,
        env={**os.environ, "RUNNER_TEMP": tmp_path.as_posix(), "CI": "false"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == (1 if fails else 0), result.stdout + result.stderr
    assert ("1 failed" if fails else "1 passed") in result.stdout
    assert (tmp_path / "pytest.log").read_text(encoding="utf-8") == result.stdout
