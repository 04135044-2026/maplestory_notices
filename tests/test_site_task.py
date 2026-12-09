"""Execute PowerShell logic with a fake scheduler, and inspect its XML contract."""

import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest


def test_powershell_task_operations_and_definition_without_registration(tmp_path):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Windows PowerShell is required for the mocked task-script test")
    fixture = tmp_path / "site & 中文 with spaces"
    for name in (".venv/Scripts/pythonw.exe", "scripts/start_site.py"):
        path = fixture / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic fixture, never executed", encoding="utf-8")
    xml_path = tmp_path / "definition.xml"
    result = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(Path(__file__).with_name("site_task_mock.ps1")),
            "-FixtureRoot",
            str(fixture),
            "-XmlOutput",
            str(xml_path),
        ],
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, (result.stdout + result.stderr).decode(
        errors="replace"
    )
    root = ET.parse(xml_path).getroot()
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}

    def value(path):
        return root.find(path, ns).text

    assert value("t:Triggers/t:LogonTrigger/t:Delay") == "PT30S"
    assert value("t:Triggers/t:LogonTrigger/t:UserId") == "S-1-5-21-111-222-333-1001"
    assert value("t:Principals/t:Principal/t:LogonType") == "InteractiveToken"
    assert value("t:Principals/t:Principal/t:RunLevel") == "LeastPrivilege"
    assert value("t:Settings/t:ExecutionTimeLimit") == "PT0S"
    assert value("t:Settings/t:RestartOnFailure/t:Interval") == "PT1M"
    assert value("t:Settings/t:RestartOnFailure/t:Count") == "3"
    assert value("t:Settings/t:DisallowStartIfOnBatteries") == "false"
    assert value("t:Settings/t:StopIfGoingOnBatteries") == "false"
    assert value("t:Settings/t:Hidden") == "true"
    assert value("t:Settings/t:MultipleInstancesPolicy") == "IgnoreNew"
    assert (
        value("t:Actions/t:Exec/t:Command")
        == str(fixture) + r"\.venv\Scripts\pythonw.exe"
    )
    assert (
        value("t:Actions/t:Exec/t:Arguments")
        == '"' + str(fixture) + r'\scripts\start_site.py"'
    )
    assert value("t:Actions/t:Exec/t:WorkingDirectory") == str(fixture)
    assert not root.findall(".//t:Password", ns)
