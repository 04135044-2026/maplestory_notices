from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.config import Settings, postgres_url


def test_dotenv_is_separate_from_node_and_environment_takes_precedence(
    tmp_path, monkeypatch
):
    path = tmp_path / ".env"
    path.write_text(
        "MAPLE_PY_DATABASE_URL=postgresql://test_user@localhost/maple_py\n"
        "MAPLE_TEST_DATABASE_URL=postgresql://test_user@localhost/maple_test\n"
        "MAPLE_DATABASE_URL=postgresql://test_user@localhost/maple_native\n"
        "PORT=3211\nMAPLE_PY_PORT=3221\n",
        encoding="utf-8",
    )
    for key in ("MAPLE_PY_DATABASE_URL", "MAPLE_TEST_DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MAPLE_PY_PORT", "3222")
    settings = Settings(_env_file=path)
    assert settings.maple_py_port == 3222
    assert (
        postgres_url(settings.maple_py_database_url, "maple_py").database == "maple_py"
    )
    assert (
        postgres_url(settings.maple_test_database_url, "maple_test").drivername
        == "postgresql+psycopg"
    )
    monkeypatch.setenv("MAPLE_TEST_DATABASE_URL", "")
    assert Settings(_env_file=path).maple_test_database_url is None


@pytest.mark.parametrize(
    ("field", "target"),
    [
        ("maple_py_database_url", "maple_native"),
        ("maple_py_database_url", "maple_test"),
        ("maple_test_database_url", "maple_py"),
        ("maple_test_database_url", "maple_native"),
    ],
)
def test_wrong_database_is_rejected_before_connecting(field, target):
    with pytest.raises(ValidationError, match="connection must target"):
        Settings(_env_file=None, **{field: f"postgresql://localhost/{target}"})


@pytest.mark.parametrize(
    "url", ["sqlite:///maple_py", "postgresql+asyncpg://localhost/maple_py"]
)
def test_only_synchronous_postgresql_is_accepted(url):
    with pytest.raises(ValueError, match="synchronous psycopg"):
        postgres_url(url, "maple_py")


def test_secrets_are_hidden_in_settings_and_validation_errors():
    secret = uuid4().hex
    url = f"postgresql://test_user:{secret}@localhost/maple_py"
    settings = Settings(_env_file=None, maple_py_database_url=url)
    assert secret not in repr(settings)
    with pytest.raises(ValidationError) as captured:
        Settings(
            _env_file=None,
            maple_py_database_url=url.replace("maple_py", "maple_native"),
        )
    assert secret not in str(captured.value)
