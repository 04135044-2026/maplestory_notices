"""CI diagnostics retain complete failures and exact skip reasons."""

from scripts.ci_pytest_report import annotations, report


def test_failures_and_skips_are_complete(tmp_path):
    path = tmp_path / "result.xml"
    path.write_text(
        "<testsuite>"
        + "".join(
            f'<testcase classname="tests.test_demo" name="test_case[secret-{i}]">'
            '<failure message="AssertionError: private-password '
            'postgresql://private official-text">'
            "assert actual == expected</failure></testcase>"
            for i in range(120)
        )
        + '<testcase name="test_skip"><skipped message="private backup missing"/>'
        '</testcase><testcase name="test_error">'
        '<error message="RuntimeError: private"/></testcase></testsuite>'
    )
    lines = report(path)
    output = "\n".join(annotations(lines))
    assert "failure=120" in output and "error=1" in output
    assert "skipped (1): private backup missing" in output
    assert len(annotations(lines)) <= 10
    assert all(f"test_case[secret-{i}]" in output for i in range(120))
    assert "test_case[secret-119]" in output
    assert "assert actual == expected" in output
    assert "postgresql://private" not in output


def test_all_passed(tmp_path):
    path = tmp_path / "result.xml"
    path.write_text('<testsuite><testcase name="test_ok"/></testsuite>')
    assert report(path) == ["pytest: passed=1, failure=0, skipped=0, error=0"]


def test_missing_or_invalid_result(tmp_path):
    path = tmp_path / "result.xml"
    assert "unavailable" in report(path)[0]
    path.write_text("invalid")
    assert "unavailable" in report(path)[0]


def test_connection_password_is_redacted_everywhere():
    output = "\n".join(
        annotations(
            [
                "tests.demo::test_one: postgresql+psycopg://user:hide%40me@db/maple_test",
                "password=hide@me encoded=hide%40me",
            ]
        )
    )
    assert "hide" not in output
    assert "postgresql" not in output
    assert "test_one" in output
