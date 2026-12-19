"""Integration tests run against the isolated careflow_test database (see tests/conftest.py)."""

import pytest


@pytest.fixture(scope="session", autouse=True)
def _test_database():
    from tests.conftest import prepare_test_database

    prepare_test_database()
