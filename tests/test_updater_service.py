"""Updater service tests: boot resilience and deployed liveness.

The updater died silently once: after a reboot it crashed at import because
Postgres was not up yet, and the pool's non-daemon worker threads kept the
half-alive process running — systemd reported the service as active while no
site was ever polled and no chapter downloaded. These tests pin the behavior
that prevents that failure mode from recurring or escaping detection.
"""

import logging
import os
import subprocess
import sys
import time

import pytest

from conftest import REPO_ROOT


def test_pool_workers_are_daemon_threads():
    """A crashed main thread must end the process so systemd can restart it."""
    import update_new

    try:
        assert update_new.pool.workers, "the pool has no workers"
        assert all(worker.daemon for worker in update_new.pool.workers), (
            "non-daemon workers keep a crashed updater alive as a zombie "
            "while systemd reports the service as active"
        )
    finally:
        update_new.pool.shutdown()


def test_build_sites_retries_until_the_database_answers(monkeypatch, caplog):
    import update_new

    class FlakySite:
        attempts = 0

        def __init__(self, session_factory):
            FlakySite.attempts += 1
            if FlakySite.attempts <= 2:
                raise RuntimeError("database is down")

    monkeypatch.setattr(update_new, "SITE_CLASSES", [FlakySite])
    with caplog.at_level(logging.ERROR, logger="update_new"):
        built = update_new.build_sites(retry_seconds=0)

    assert len(built) == 1
    assert FlakySite.attempts == 3, "build_sites gave up before the database answered"
    assert "Database unavailable" in caplog.text, "the retry was not logged"


def test_updater_process_survives_a_database_outage(tmp_path):
    """With the database unreachable the service waits and logs; it does not die silently."""
    log_file = tmp_path / "reader.log"
    env = {
        **os.environ,
        # config.py builds DATABASE_URL from this; dotenv does not override it.
        "DATABASE_IP": "127.0.0.1",
        "DATABASE_PORT": "1",
        "DATABASE_PASSWORD": "***",
        "LOG_FILE": str(log_file),
    }
    process = subprocess.Popen(
        [sys.executable, "update_new.py"],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 15
        logged = False
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            if log_file.is_file() and "Database unavailable" in log_file.read_text(encoding="utf-8"):
                logged = True
                break
            time.sleep(0.5)

        assert process.poll() is None, (
            f"the updater exited with code {process.poll()} instead of waiting for the database"
        )
        assert logged, (
            "the updater neither logged nor served while the database was unreachable "
            "(silent zombie)"
        )
    finally:
        process.kill()
        process.wait(timeout=10)


@pytest.mark.deployment
def test_deployed_updater_is_making_progress():
    """The running service logs every poll cycle; a stale log means a dead updater."""
    log_file = REPO_ROOT / "logs" / "reader.log"
    assert log_file.is_file(), (
        "logs/reader.log is missing — reader_update_new.service has never logged"
    )
    age_minutes = (time.time() - log_file.stat().st_mtime) / 60
    assert age_minutes < 15, (
        f"reader_update_new.service has not logged for {age_minutes:.0f} minutes — "
        "the updater is not polling; restart it: "
        "sudo systemctl restart reader_update_new.service"
    )
