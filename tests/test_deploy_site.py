"""Run deployment contracts in Windows PowerShell 5.1 using only local fakes."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_deploy_cli_failure_is_nonzero(tmp_path):
    shell = shutil.which("powershell.exe")
    if not shell:
        pytest.skip("Windows PowerShell required")
    result = subprocess.run(
        [
            shell,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(Path(__file__).parents[1] / "scripts/deploy-site.ps1"),
            "-Action",
            "Deploy",
            "-SourceRoot",
            str(tmp_path),
            "-TargetRoot",
            str(tmp_path),
            "-Commit",
            "a" * 40,
        ],
        capture_output=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert b"Source and target must be separate" in result.stderr


@pytest.mark.parametrize(
    "scenario",
    [
        "success",
        "checkout",
        "start",
        "occupied",
        "enablefail",
        "same",
        "missing",
        "dirty",
        "env",
        "schema",
        "sync",
        "imports",
        "health",
        "rollback",
        "prepare",
        "existing",
        "existingincomplete",
        "whatif",
        "status",
    ],
)
def test_deploy_contract(tmp_path, scenario):
    shell = shutil.which("powershell.exe")
    if not shell:
        pytest.skip("Windows PowerShell required")
    root = tmp_path / "中文 site with spaces"
    root.mkdir()
    (root / ".env").write_text("SECRET=never-print-this", encoding="utf-8")
    result = subprocess.run(
        [
            shell,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(Path(__file__).with_name("deploy_site_mock.ps1")),
            "-Root",
            str(root),
            "-Scenario",
            scenario,
        ],
        capture_output=True,
        timeout=30,
    )
    output = (result.stdout + result.stderr).decode(errors="replace")
    assert "never-print-this" not in output
    assert result.returncode == 0, output


@pytest.mark.parametrize(
    "scenario",
    [
        "gitreal",
        "native",
        "lifecycle",
        "portbusy",
        "portrelease",
        "schemaequal",
        "schemadifferent",
        "httpok",
        "httptimeout",
        "httpstatus",
    ],
)
def test_deploy_boundaries(tmp_path, scenario):
    shell = shutil.which("powershell.exe")
    if not shell:
        pytest.skip("Windows PowerShell required")
    result = subprocess.run(
        [
            shell,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(Path(__file__).with_name("deploy_site_boundaries.ps1")),
            "-Root",
            str(tmp_path / "中文 with spaces"),
            "-Scenario",
            scenario,
        ],
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, (result.stdout + result.stderr).decode(
        errors="replace"
    )


def test_f1_cli_default_source(tmp_path):
    result = subprocess.run(
        [
            shutil.which("powershell.exe"),
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(Path(__file__).parents[1] / "scripts/deploy-site.ps1"),
            "-Action",
            "Deploy",
            "-TargetRoot",
            str(tmp_path),
            "-WhatIf",
        ],
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_f2_utf8_schema_contract():
    script = (Path(__file__).parents[1] / "scripts/deploy-site.ps1").read_text()
    assert "encoding='utf-8'" in script


def test_f2_real_head_and_chinese_migrations(tmp_path):
    import json
    import sys

    repo = Path(__file__).parents[1]
    script = (repo / "scripts/deploy-site.ps1").read_text()
    code = script.split("$code = @'", 1)[1].split("'@", 1)[0]
    # Force the legacy Windows default: explicit UTF-8 must still win.
    code = "import locale; locale.getencoding=lambda: 'cp950'\n" + code
    for root, revision in [(repo, "HEAD"), (tmp_path, "HEAD")]:
        if root == tmp_path:

            def git(*args, root=root):
                return subprocess.run(
                    ["git", *args], cwd=root, check=True, capture_output=True
                )

            git("init")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            migrations = root / "migrations/versions"
            migrations.mkdir(parents=True)
            (migrations / "one.py").write_text(
                "# \u4e2d\u6587\nrevision = 'one'\ndown_revision = None\n",
                encoding="utf-8",
            )
            git("add", ".")
            git("commit", "-m", "Fixture")
        result = subprocess.run(
            [sys.executable, "-c", code, revision],
            cwd=root,
            capture_output=True,
            check=True,
        )
        assert len(json.loads(result.stdout)) == 1


def test_f3_lifecycle_contract():
    script = (Path(__file__).parents[1] / "scripts/deploy-site.ps1").read_text()
    assert "Stop-DeploySite $TargetRoot" in script


def test_f4_health_default():
    script = (Path(__file__).parents[1] / "scripts/deploy-site.ps1").read_text()
    assert "$TimeoutSeconds = 180" in script


def test_f5_step_diagnostics():
    script = (Path(__file__).parents[1] / "scripts/deploy-site.ps1").read_text()
    assert "step $script:DeployStep" in script


def test_f6_readme_placement():
    text = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    assert (
        text.index("### Windows")
        < text.index("scripts/deploy-site.ps1")
        < text.index("### \u532f\u5165 Node")
    )
