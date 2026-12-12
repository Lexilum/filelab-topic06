import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("FILELAB_DATA", ROOT / "var")).resolve()
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
MAX_UPLOAD = 10 * 1024 * 1024
MAX_REGIONS_FILE = 1024 * 1024
RESULTS = {"report.json": "application/json", "redacted.png": "image/png"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def log(event, **details):
    print(json.dumps({"time": now(), "event": event, **details}, ensure_ascii=True), flush=True)


def connect():
    db = sqlite3.connect(DATA / "jobs.sqlite3", timeout=5, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


def prepare_storage():
    (DATA / "jobs").mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 5
    with closing(connect()) as db:
        while True:
            try:
                # SQLite may report BUSY immediately when both services open a new DB.
                db.execute("PRAGMA journal_mode = WAL").fetchone()
                break
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        db.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                seq INTEGER PRIMARY KEY,
                id TEXT NOT NULL UNIQUE,
                state TEXT NOT NULL CHECK(state IN ('queued','running','succeeded','failed')),
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                params TEXT NOT NULL,
                files TEXT NOT NULL,
                error_code TEXT,
                error_message TEXT,
                output TEXT,
                summary TEXT
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS jobs_state_seq ON jobs(state, seq)")


def job_dir(job_id):
    return DATA / "jobs" / job_id


def describe(row):
    job = {
        "id": row["id"],
        "state": row["state"],
        "createdAt": row["created_at"],
        "startedAt": row["started_at"],
        "finishedAt": row["finished_at"],
        "params": json.loads(row["params"]),
        "files": json.loads(row["files"]),
        "error": None,
        "results": [],
    }
    if row["error_code"]:
        job["error"] = {"code": row["error_code"], "message": row["error_message"]}
    if row["state"] == "succeeded":
        job["results"] = [
            {"name": name, "size": size, "url": f"/api/jobs/{row['id']}/results/{name}"}
            for name, size in json.loads(row["output"]).items()
        ]
        job["summary"] = json.loads(row["summary"])
    return job
