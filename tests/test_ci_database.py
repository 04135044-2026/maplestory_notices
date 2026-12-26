"""CI must never succeed by silently skipping the database suite."""

from types import SimpleNamespace

import pytest
from conftest import pytest_sessionstart


def test_local_without_database_keeps_optional_behavior(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    pytest_sessionstart(None)


def test_ci_requires_database_without_reading_dotenv(monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv("MAPLE_TEST_DATABASE_URL", raising=False)
    with pytest.raises(pytest.UsageError, match="requires MAPLE_TEST_DATABASE_URL"):
        pytest_sessionstart(None)


def test_ci_unreachable_database_hides_credentials(monkeypatch):
    import conftest

    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv(
        "MAPLE_TEST_DATABASE_URL",
        "postgresql://test:private-password@localhost/maple_test",
    )

    def connect():
        raise RuntimeError("private-password")

    closed = []
    monkeypatch.setattr(
        conftest,
        "create_database",
        lambda url: SimpleNamespace(
            engine=SimpleNamespace(connect=connect), close=lambda: closed.append(True)
        ),
    )
    with pytest.raises(
        pytest.UsageError, match="cannot connect to maple_test"
    ) as error:
        pytest_sessionstart(None)
    assert "private-password" not in str(error.value)
    assert closed == [True]
