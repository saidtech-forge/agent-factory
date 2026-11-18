# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
import os
import subprocess
import sys
from datetime import timedelta

import pytest

from agent_factory.state import LOCK_STALE_SECONDS, LockLost, Store, pid_alive, to_iso, utcnow


def dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    pid = proc.pid
    del proc
    return pid


@pytest.fixture
def sleeper():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    yield proc
    proc.kill()
    proc.wait()


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "proj", max_cycles=3) as opened:
        yield opened


def plant_lock(store: Store, pid: int, host: str, heartbeat_age_s: int = 0) -> None:
    stamp = to_iso(utcnow() - timedelta(seconds=heartbeat_age_s))
    store._db.execute(
        "INSERT OR REPLACE INTO locks (name, owner, pid, host, acquired_at, heartbeat_at)"
        " VALUES ('run', ?, ?, ?, ?, ?)",
        ("other runner", pid, host, stamp, stamp),
    )


def test_pid_alive_is_signal_free(sleeper):
    assert pid_alive(os.getpid())
    assert pid_alive(sleeper.pid)
    assert sleeper.poll() is None, "checking liveness must not terminate the process"
    assert not pid_alive(dead_pid())
    assert not pid_alive(0)
    assert not pid_alive(-5)


def test_acquire_heartbeat_release(store):
    assert store.acquire_run_lock("forge run")
    info = store.lock_info()
    assert info["pid"] == os.getpid() and info["owner"] == "forge run"
    assert store.acquire_run_lock("forge run"), "re-acquiring from the same process is allowed"
    store.heartbeat()
    store.release_run_lock()
    assert store.lock_info() is None
    with pytest.raises(LockLost):
        store.heartbeat()
    kinds = [e["kind"] for e in store.events(kind=None) if e["ticket_id"] is None]
    assert "lock-acquired" in kinds and "lock-released" in kinds


def test_live_lock_on_this_host_blocks_even_with_old_heartbeat(store, sleeper):
    plant_lock(store, sleeper.pid, store._host, heartbeat_age_s=LOCK_STALE_SECONDS * 10)
    assert not store.acquire_run_lock("second runner")
    assert store.lock_info()["pid"] == sleeper.pid


def test_dead_pid_lock_is_taken_over(store):
    pid = dead_pid()
    plant_lock(store, pid, store._host)
    assert store.acquire_run_lock("new runner")
    assert store.lock_info()["pid"] == os.getpid()
    takeover = store.events(kind="lock-takeover")
    assert takeover and takeover[-1]["data"]["previous"]["pid"] == pid


def test_other_host_lock_is_judged_by_heartbeat(store):
    plant_lock(store, 4242, "some-other-host", heartbeat_age_s=10)
    assert not store.acquire_run_lock("runner")
    plant_lock(store, 4242, "some-other-host", heartbeat_age_s=LOCK_STALE_SECONDS + 60)
    assert store.acquire_run_lock("runner")
    assert store.lock_info()["host"] == store._host


def test_second_store_sees_the_lock(tmp_path, sleeper):
    root = tmp_path / "proj"
    with Store(root, max_cycles=3) as first, Store(root, max_cycles=3) as second:
        plant_lock(first, sleeper.pid, first._host)
        assert not second.acquire_run_lock("runner")
        assert second.lock_info()["owner"] == "other runner"


def test_lock_taken_over_elsewhere_is_reported_by_heartbeat(store):
    assert store.acquire_run_lock("runner")
    plant_lock(store, 4242, "some-other-host")
    with pytest.raises(LockLost):
        store.heartbeat()
    store.release_run_lock()
    assert store.lock_info()["host"] == "some-other-host", "release never removes someone else's lock"
