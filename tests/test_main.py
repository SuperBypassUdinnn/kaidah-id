# Purpose: Unit tests for core service entrypoint.
# Data & Logic Flow: Asserts health check response structure and status code.
# Key Components: test_health_check

from src.main import health_check


def test_health_check() -> None:
    res = health_check()
    assert res["code"] == "200"
