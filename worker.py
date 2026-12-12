import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from filelab import DATA, RESULTS, ROOT, VERSION, connect, job_dir, log, now, prepare_storage

STOP = Event()
TIMEOUT = 120


@contextmanager
def worker_lock():
    with (DATA / "worker.lock").open("a+b") as lockfile:
        lockfile.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lockfile.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def fail(db, job_id, code, message):
    directory = job_dir(job_id)
    for subdir in ("output.tmp", "output"):
        shutil.rmtree(directory / subdir, ignore_errors=True)
    db.execute(
        """UPDATE jobs SET state='failed', finished_at=?, error_code=?, error_message=?
           WHERE id=? AND state='running'""",
        (now(), code, message, job_id),
    )
    log("failed", id=job_id, code=code, message=message)


def claim(db):
    # One atomic SQLite statement selects and updates the oldest queued job.
    row = db.execute(
        """UPDATE jobs SET state='running', started_at=?
           WHERE seq = (SELECT seq FROM jobs WHERE state='queued' ORDER BY seq LIMIT 1)
           RETURNING id""",
        (now(),),
    ).fetchone()
    return row["id"] if row else None


def run_job(job_id, test_delay):
    directory = job_dir(job_id)
    with closing(connect()) as db:
        child = None
        try:
            child = subprocess.Popen(
                [sys.executable, "-B", str(ROOT / "processor.py"), str(directory), str(test_delay)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            log("started", id=job_id, pid=child.pid, test_delay=test_delay)
            deadline = time.monotonic() + TIMEOUT
            while True:
                try:
                    stdout, stderr = child.communicate(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    if STOP.is_set() or time.monotonic() >= deadline:
                        child.kill()
                        child.communicate()
                        if STOP.is_set():
                            fail(db, job_id, "interrupted", "Обработка остановлена. Отправьте файл заново.")
                        else:
                            fail(db, job_id, "timeout", "Превышено время обработки (120 секунд).")
                        return
            if STOP.is_set() and child.returncode != 0:
                fail(db, job_id, "interrupted", "Обработка остановлена. Отправьте файл заново.")
            elif child.returncode == 2:
                error = json.loads(stdout)
                fail(db, job_id, error["code"], error["message"])
            elif child.returncode != 0:
                log("processor_exit", id=job_id, pid=child.pid, status=child.returncode,
                    detail=stderr.decode("utf-8", "replace")[-500:])
                fail(db, job_id, "processing_error", "Обработчик завершился с ошибкой.")
            else:
                summary = json.loads(stdout)
                output = {name: (directory / "output" / name).stat().st_size for name in RESULTS}
                db.execute(
                    """UPDATE jobs SET state='succeeded', finished_at=?, output=?, summary=?
                       WHERE id=? AND state='running'""",
                    (now(), json.dumps(output), json.dumps(summary), job_id),
                )
                log("succeeded", id=job_id, pid=child.pid, **summary)
        except (OSError, ValueError, KeyError) as exc:
            if child is not None and child.poll() is None:
                child.kill()
                child.communicate()
            log("processing_error", id=job_id, detail=str(exc))
            fail(db, job_id, "processing_error", "Не удалось завершить обработку.")


def work(limit, test_delay):
    prepare_storage()
    with worker_lock(), closing(connect()) as db, ThreadPoolExecutor(max_workers=limit) as pool:
        for row in db.execute("SELECT id FROM jobs WHERE state='running'").fetchall():
            fail(db, row["id"], "interrupted", "Обработка прервана. Отправьте файл заново.")
        log("worker_ready", version=VERSION, concurrency=limit, test_delay=test_delay)
        tasks = set()
        while not STOP.is_set():
            completed = {task for task in tasks if task.done()}
            for task in completed:
                task.result()
            tasks -= completed
            try:
                while len(tasks) < limit and not STOP.is_set():
                    job_id = claim(db)
                    if job_id is None:
                        break
                    tasks.add(pool.submit(run_job, job_id, test_delay))
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                log("queue_busy", detail=str(exc))
            STOP.wait(0.1)
        for task in tasks:
            task.result()


if __name__ == "__main__":
    limit = int(os.environ.get("FILELAB_CONCURRENCY", "1"))
    test_delay = float(os.environ.get("FILELAB_TEST_DELAY", "0"))
    if limit not in (1, 2) or not 0 <= test_delay <= 5:
        sys.exit("FILELAB_CONCURRENCY must be 1 or 2 and FILELAB_TEST_DELAY from 0 to 5.")
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    work(limit, test_delay)
