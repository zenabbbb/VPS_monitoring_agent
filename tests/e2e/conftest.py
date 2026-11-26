import pytest


@pytest.fixture(autouse=True)
def env():
    """Override the unit-test fixture: e2e tests talk to a real running server and must keep its VPSMON_* paths."""
    yield
