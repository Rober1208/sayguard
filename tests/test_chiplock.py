"""The chip lock: only one holder, and the operating system frees it however the holder ends."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from sayguard.chiplock import HELD_ENV, ChipLock, describe, holder

ROOT = Path(__file__).resolve().parents[1]
HOLD = """
import sys, time
sys.path.insert(0, {root!r})
from sayguard.chiplock import ChipLock
lock = ChipLock({path!r})
print("got" if lock.acquire("test job") else "busy", flush=True)
time.sleep(60)
"""


def _hold(path, env=None):
    p = subprocess.Popen([sys.executable, "-c", HOLD.format(root=str(ROOT), path=str(path))],
                         stdout=subprocess.PIPE, text=True, env=env)
    assert p.stdout.readline().strip() == "got"
    return p


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv(HELD_ENV, raising=False)
    monkeypatch.setenv("SAYGUARD_USER", "alice")


def test_free_lock_has_no_holder(tmp_path):
    assert holder(tmp_path / "chip.lock") is None


def test_acquire_shows_the_holder_and_release_frees_it(tmp_path):
    path = tmp_path / "chip.lock"
    lock = ChipLock(path)
    assert lock.acquire("python job.py")
    h = holder(path)
    assert h["who"] == "alice" and h["what"] == "python job.py"
    assert "alice: python job.py" in describe(h)
    lock.release()
    assert holder(path) is None


def test_second_holder_is_refused_until_the_first_is_killed(tmp_path):
    path = tmp_path / "chip.lock"
    p = _hold(path)
    try:
        assert not ChipLock(path).acquire()
        assert holder(path)["what"] == "test job"
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
    for _ in range(50):         # the system lets go a moment after the process is gone
        if holder(path) is None:
            break
        time.sleep(0.1)
    assert holder(path) is None
    lock = ChipLock(path)
    assert lock.acquire()
    lock.release()


def test_a_command_run_by_chip_py_does_not_lock_against_itself(tmp_path, monkeypatch):
    path = tmp_path / "chip.lock"
    p = _hold(path)
    try:
        monkeypatch.setenv(HELD_ENV, "1")
        lock = ChipLock(path)
        assert lock.acquire()
        lock.release()
    finally:
        p.kill()
        p.wait()
        p.stdout.close()


def test_unusable_lock_file_does_not_stop_the_detector(tmp_path):
    (tmp_path / "file").write_text("x")
    lock = ChipLock(tmp_path / "file" / "chip.lock")     # a file where the folder should be
    assert lock.acquire()
    lock.release()


def _chip(args, path, **env):
    return subprocess.run([sys.executable, str(ROOT / "tools" / "chip.py"), *args], capture_output=True, text=True,
                          encoding="utf-8", env={**os.environ, "SAYGUARD_CHIP_LOCK": str(path),
                                                 "PYTHONIOENCODING": "utf-8", **env})


def test_chip_py_run_refuses_when_busy_and_runs_when_free(tmp_path):
    pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    r = _chip(["run", "--", sys.executable, "-c", "import os; print(os.environ['SAYGUARD_CHIP_HELD'])"], path)
    assert r.returncode == 0 and r.stdout.strip() == "1"
    assert holder(path) is None
    p = _hold(path)
    try:
        r = _chip(["run", "--", sys.executable, "-c", "print('should not run')"], path)
        assert r.returncode == 3 and "should not run" not in r.stdout and "test job" in r.stderr
        assert "test job" in _chip(["status"], path).stdout
    finally:
        p.kill()
        p.wait()
        p.stdout.close()


SLEEP = [sys.executable, "-c", "import time; print('hello', flush=True); time.sleep(60)"]


def _until(fn, seconds=15.0):
    end = time.time() + seconds
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.2)
    return False


def test_a_new_task_is_refused_until_the_old_one_is_checked(tmp_path):
    pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    assert _chip(["start", "i1-a", "--", *SLEEP], path).returncode == 0
    try:
        assert _until(lambda: "hello" in _chip(["logs", "i1-a"], path).stdout)
        assert holder(path)["what"].startswith("[i1-a] ")
        jobs = _chip(["jobs"], path).stdout
        assert "[i1-a] alice" in jobs and "執行中" in jobs
        # someone reconnecting after a dropped connection cannot just start again
        again = _chip(["start", "i1-b", "--no-chip", "--", *SLEEP], path)
        assert again.returncode == 4 and "i1-a" in again.stderr and "--also" in again.stderr
        assert _chip(["run", "--no-chip", "--", sys.executable, "-c", "print(1)"], path).returncode == 4
        # another person is not blocked by my task, only by the chip
        other = _chip(["start", "i2-c", "--", *SLEEP], path, SAYGUARD_USER="bob")
        assert other.returncode == 3 and "alice" in other.stderr
        # and cannot stop it
        assert _chip(["stop", "i1-a"], path, SAYGUARD_USER="bob").returncode == 1
        assert "別人的任務不要停" in _chip(["stop", "i1-a"], path, SAYGUARD_USER="bob").stderr
    finally:
        assert _chip(["stop", "i1-a"], path).returncode == 0
    assert _until(lambda: holder(path) is None)
    assert "已停止" in _chip(["jobs"], path).stdout
    r = _chip(["start", "i1-b", "--no-chip", "--", sys.executable, "-c", "print('done')"], path)
    assert r.returncode == 0
    assert _until(lambda: "跑完（exit 0）" in _chip(["jobs"], path).stdout)
    assert "done" in _chip(["logs", "i1-b"], path).stdout


def test_a_task_that_died_shows_as_interrupted_and_does_not_block(tmp_path):
    psutil = pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    assert _chip(["start", "i3-a", "--no-chip", "--", *SLEEP], path).returncode == 0
    assert _until(lambda: "hello" in _chip(["logs", "i3-a"], path).stdout)
    root = psutil.Process(_job_file(tmp_path)["pid"])
    procs = [root, *root.children(recursive=True)]
    for x in procs:
        with contextlib.suppress(psutil.Error):
            x.kill()
    assert _until(lambda: "中斷了" in _chip(["jobs"], path).stdout)
    again = _chip(["start", "i3-b", "--no-chip", "--", sys.executable, "-c", "print(1)"], path)
    assert again.returncode == 0 and "中斷了" in again.stderr       # told, not blocked
    assert _chip(["stop", "i3-a"], path).returncode == 0            # marks it as dealt with
    assert "已處理" in _chip(["jobs"], path).stdout
    assert _until(lambda: "中斷了" not in _chip(["start", "i3-c", "--no-chip", "--also", "--", sys.executable, "-c",
                                                "print(1)"], path).stderr)


NEXT_STEP = """
import subprocess, sys
step = "import time; print('ran-a-step', flush=True); time.sleep(20)"
for _ in range(3):
    subprocess.run([sys.executable, "-c", step])
"""


def test_stop_does_not_let_a_task_start_its_next_step(tmp_path):
    pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    assert _chip(["start", "i12", "--no-chip", "--", sys.executable, "-c", NEXT_STEP], path).returncode == 0
    assert _until(lambda: "ran-a-step" in _chip(["logs", "i12"], path).stdout)
    assert _chip(["stop", "i12"], path).returncode == 0
    time.sleep(2)       # long enough for a next step to start and print
    assert Path(_job_file(tmp_path, "i12")["log"]).read_text(encoding="utf-8").count("ran-a-step") == 1


def test_an_interrupted_task_must_be_dealt_with_before_its_tag_is_used_again(tmp_path):
    psutil = pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    assert _chip(["start", "i13", "--no-chip", "--", *SLEEP], path).returncode == 0
    assert _until(lambda: "hello" in _chip(["logs", "i13"], path).stdout)
    root = psutil.Process(_job_file(tmp_path, "i13")["pid"])
    _kill_quietly(root, *root.children(recursive=True))
    assert _until(lambda: "中斷了" in _chip(["jobs"], path).stdout)
    again = _chip(["start", "i13", "--no-chip", "--", sys.executable, "-c", "print('new')"], path)
    assert again.returncode == 4 and "stop i13" in again.stderr     # otherwise stop and logs would act on the new one
    run = _chip(["run", "--tag", "i13", "--no-chip", "--", sys.executable, "-c", "print('new')"], path)
    assert run.returncode == 4 and "new" not in run.stdout
    assert "已經停了" in _chip(["stop", "i13"], path).stdout
    assert _chip(["start", "i13", "--no-chip", "--", sys.executable, "-c", "print('new')"], path).returncode == 0


def test_a_task_that_exits_with_3_is_not_reported_as_chip_busy(tmp_path):
    pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    r = _chip(["start", "i14", "--", sys.executable, "-c", "raise SystemExit(3)"], path)
    assert r.returncode == 0 and "已開任務" in r.stdout
    assert _until(lambda: "跑完（exit 3）" in _chip(["jobs"], path).stdout)


def _visible_windows_of(pids):
    import ctypes
    from ctypes import wintypes as w
    user32 = ctypes.WinDLL("user32")
    user32.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    user32.IsWindowVisible.argtypes = [w.HWND]
    found = []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def visit(hwnd, _):
        pid = w.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            found.append(pid.value)
        return True

    user32.EnumWindows(visit, 0)
    return found


@pytest.mark.skipif(os.name != "nt", reason="about Windows console windows")
def test_a_task_opens_no_window_on_the_desktop(tmp_path):
    """A venv's python.exe is a launcher: started with no console at all, the interpreter it starts opens a window."""
    psutil = pytest.importorskip("psutil")
    if sys.prefix == sys.base_prefix:
        pytest.skip("only a venv's launcher shows the problem, so this would pass whatever the flags are")
    path = tmp_path / "chip.lock"
    assert _chip(["start", "i9", "--no-chip", "--", *SLEEP], path).returncode == 0
    try:
        assert _until(lambda: "hello" in _chip(["logs", "i9"], path).stdout)
        root = psutil.Process(_job_file(tmp_path, "i9")["pid"])
        pids = {root.pid, *(p.pid for p in root.children(recursive=True))}
        assert not _until(lambda: _visible_windows_of(pids), seconds=1.5)
    finally:
        assert _chip(["stop", "i9"], path).returncode == 0


def _job_file(tmp_path, tag="i3-a"):
    for f in (tmp_path / "chip_jobs").glob("*.json"):
        job = json.loads(f.read_text(encoding="utf-8"))
        if job["tag"] == tag:
            return job
    raise AssertionError(tag)


def _kill_quietly(*procs):
    import psutil
    for x in procs:
        with contextlib.suppress(psutil.Error):
            x.kill()


def test_a_queued_run_has_a_record_so_a_dropped_connection_cannot_hide_it(tmp_path):
    psutil = pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    p = _hold(path)
    run = subprocess.Popen([sys.executable, str(ROOT / "tools" / "chip.py"), "run", "--wait", "--tag", "i7", "--",
                            sys.executable, "-c", "print(1)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env={**os.environ, "SAYGUARD_CHIP_LOCK": str(path), "PYTHONIOENCODING": "utf-8"})
    try:
        assert _until(lambda: "排隊等晶片" in _chip(["jobs"], path).stdout)
        assert _chip(["start", "i8", "--no-chip", "--", *SLEEP], path).returncode == 4
        assert _chip(["stop", "i7"], path).returncode == 0
    finally:
        _kill_quietly(psutil.Process(run.pid)) if run.poll() is None else None
        run.wait()
        p.kill()
        p.wait()
        p.stdout.close()


def test_a_task_that_outlives_its_supervisor_still_counts_and_can_be_stopped(tmp_path):
    psutil = pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    assert _chip(["start", "i9", "--", *SLEEP], path).returncode == 0
    assert _until(lambda: "hello" in _chip(["logs", "i9"], path).stdout)
    job = _job_file(tmp_path, "i9")
    task = psutil.Process(job["child_pid"])
    top = psutil.Process(job["pid"])
    keep = {task.pid, *(c.pid for c in task.children(recursive=True)), *(x.pid for x in task.parents() if x.name() == task.name() and x.cmdline() == task.cmdline())}
    # kill only the supervising processes, leaving the task (and its venv launcher pair) running
    _kill_quietly(*[x for x in [top, *top.children(recursive=True)] if x.pid not in keep])
    try:
        assert _until(lambda: "晶片鎖已失效" in _chip(["jobs"], path).stdout)
        assert "alice" in _chip(["status"], path).stdout                            # not reported as free
        assert _chip(["start", "i10", "--no-chip", "--", *SLEEP], path).returncode == 4
        assert _chip(["start", "i11", "--", *SLEEP], path, SAYGUARD_USER="bob").returncode == 3
        assert _chip(["stop", "i9"], path).returncode == 0
        assert not task.is_running() or task.status() == psutil.STATUS_ZOMBIE
    finally:
        _kill_quietly(task)


def test_no_chip_task_does_not_get_the_lock_bypass(tmp_path):
    pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    show = [sys.executable, "-c", "import os; print('held=' + str(os.environ.get('SAYGUARD_CHIP_HELD')))"]
    assert "held=None" in _chip(["run", "--no-chip", "--", *show], path, SAYGUARD_CHIP_HELD="1").stdout
    assert "held=1" in _chip(["run", "--", *show], path).stdout


def test_commands_refuse_to_answer_without_a_name(tmp_path):
    path = tmp_path / "chip.lock"
    env = {k: v for k, v in os.environ.items() if k != "SAYGUARD_USER"}
    for args in (["jobs"], ["status"], ["logs", "x"], ["stop", "x"]):
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "chip.py"), *args], capture_output=True, text=True,
                           encoding="utf-8", env={**env, "SAYGUARD_CHIP_LOCK": str(path), "PYTHONIOENCODING": "utf-8"})
        assert r.returncode == 4 and "env.ps1" in r.stderr


def test_names_match_whatever_the_case(tmp_path):
    pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    assert _chip(["start", "i12", "--no-chip", "--", *SLEEP], path, SAYGUARD_USER="Lead").returncode == 0
    try:
        assert _chip(["start", "i13", "--no-chip", "--", *SLEEP], path, SAYGUARD_USER="lead").returncode == 4
    finally:
        assert _chip(["stop", "i12"], path, SAYGUARD_USER="LEAD").returncode == 0


def test_the_queue_is_first_come(tmp_path):
    pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    p = _hold(path)
    first = [sys.executable, "-c", "import time; print('first', flush=True); time.sleep(30)"]
    try:
        assert _chip(["start", "q1", "--wait", "--", *first], path, SAYGUARD_USER="ann").returncode == 0
        time.sleep(1.1)
        assert _chip(["start", "q2", "--wait", "--", *SLEEP], path, SAYGUARD_USER="ben").returncode == 0
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
    assert _until(lambda: "first" in _chip(["logs", "q1"], path, SAYGUARD_USER="ann").stdout, 25)
    assert "排隊等晶片" in _chip(["jobs"], path, SAYGUARD_USER="ben").stdout
    # a plain start cannot jump the queue either
    assert _chip(["start", "q3", "--", *SLEEP], path, SAYGUARD_USER="cid").returncode == 3
    assert _chip(["stop", "q2"], path, SAYGUARD_USER="ben").returncode == 0
    assert _chip(["stop", "q1"], path, SAYGUARD_USER="ann").returncode == 0


def test_two_parallel_starts_cannot_both_pass_the_check(tmp_path):
    pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    args = [sys.executable, str(ROOT / "tools" / "chip.py"), "start"]
    env = {**os.environ, "SAYGUARD_CHIP_LOCK": str(path), "PYTHONIOENCODING": "utf-8"}
    procs = [subprocess.Popen([*args, f"p{i}", "--no-chip", "--", *SLEEP], env=env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) for i in range(2)]
    codes = sorted(p.wait() for p in procs)
    try:
        assert codes == [0, 4]
    finally:
        for tag in ("p0", "p1"):
            _chip(["stop", tag], path)


def test_a_task_uses_the_python_on_path_not_the_one_beside_the_interpreter(tmp_path):
    pytest.importorskip("psutil")
    path = tmp_path / "chip.lock"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if sys.platform == "win32":
        (bin_dir / "mytool.cmd").write_text("@echo from-path\r\n")
    else:
        tool = bin_dir / "mytool"
        tool.write_text("#!/bin/sh\necho from-path\n")
        tool.chmod(0o755)
    env = {"PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}
    assert _chip(["start", "i5", "--no-chip", "--", "mytool"], path, **env).returncode == 0
    assert _until(lambda: "from-path" in _chip(["logs", "i5"], path).stdout)


def test_tasks_need_an_owner_and_a_clean_tag(tmp_path):
    path = tmp_path / "chip.lock"
    assert _chip(["start", "bad tag", "--", *SLEEP], path).returncode == 2
    env = {k: v for k, v in os.environ.items() if k != "SAYGUARD_USER"}
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "chip.py"), "start", "i4", "--", *SLEEP], capture_output=True,
                       text=True, encoding="utf-8", env={**env, "SAYGUARD_CHIP_LOCK": str(path), "PYTHONIOENCODING": "utf-8"})
    assert r.returncode == 4 and "SAYGUARD_USER" in r.stderr
