"""Shared live fixtures: a real Celery worker process on the `graph` queue."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def worker(tmp_path_factory):
    log = tmp_path_factory.mktemp("worker") / "worker.log"
    cmd = [
        sys.executable,
        "-m",
        "celery",
        "-A",
        "app.workers.celery_app",
        "worker",
        "-Q",
        "graph",
        "--pool=solo",
        "-l",
        "info",
        "--without-heartbeat",
        "--without-gossip",
    ]
    with open(log, "w") as out:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + 60
        while "ready" not in log.read_text(errors="ignore"):
            assert proc.poll() is None, log.read_text(errors="ignore")
            assert time.time() < deadline, "worker did not start:\n" + log.read_text(
                errors="ignore"
            )
            time.sleep(0.5)
        yield log
    finally:
        proc.terminate()
        proc.wait(timeout=30)


@pytest.fixture(scope="session", autouse=True)
def _test_database():
    from tests.conftest import prepare_test_database

    prepare_test_database()
