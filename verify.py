import argparse
import hashlib
import io
import json
import os
import platform
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import png

ROOT = Path(__file__).resolve().parent
PRIMARY = ROOT / "fixtures/06/source.png"
REGIONS = ROOT / "fixtures/06/regions.json"
EXPECT = ROOT / "cases/06/expected.json"
WORKER = "filelab-worker"
API = "filelab-api"
DROP_IN = Path("/run/systemd/system/filelab-worker.service.d/90-osbs-verification.conf")
TEST_ENV = Path("/run/filelab-osbs-verification.env")


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def rgb(rows, depth=8):
    buffer = io.BytesIO()
    png.Writer(len(rows[0]) // 3, len(rows), greyscale=False, bitdepth=depth).write(buffer, rows)
    return buffer.getvalue()


def command(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT).strip()


def control(*args):
    return command("systemctl", *args)


def utc_seconds(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


class Checks:
    def __init__(self, base, out, data_dir):
        self.data_dir = data_dir
        self.base = base.rstrip("/")
        self.out = out
        out.mkdir(parents=True, exist_ok=True)
        self.records = {}

    def request(self, path, status=200, **options):
        try:
            response = urlopen(Request(self.base + path, **options), timeout=12)
        except HTTPError as exc:
            response = exc
        with response:
            data = response.read()
            require(response.code == status, (path, response.code, data[:400]))
            require(int(response.headers.get("Content-Length", len(data))) == len(data), path)
            return data

    def get(self, path, status=200):
        return json.loads(self.request(path, status))

    def submit(self, content, regions=None, *, params=b"{}", status=202, file_count=2, name="source.png"):
        boundary = uuid.uuid4().hex.encode("ascii")
        files = (
            (name, b"image/png", content),
            ("regions.json", b"application/json", REGIONS.read_bytes() if regions is None else regions),
            ("extra.json", b"application/json", b"[]"),
        )
        body = b"".join(
            b"--" + boundary + b'\r\nContent-Disposition: form-data; name="files"; filename="'
            + filename.encode("utf-8") + b'"\r\nContent-Type: ' + mime + b'\r\n\r\n' + data + b'\r\n'
            for filename, mime, data in files[:file_count]
        )
        body += (b"--" + boundary + b'\r\nContent-Disposition: form-data; name="params"\r\n\r\n'
                 + params + b"\r\n--" + boundary + b"--\r\n")
        return json.loads(self.request("/api/jobs", status, data=body, headers={
            "Content-Type": "multipart/form-data; boundary=" + boundary.decode(),
        }))

    def job(self, job_id):
        return self.get(f"/api/jobs/{job_id}")

    def wait(self, job_id, states=("succeeded", "failed")):
        end = time.monotonic() + 30
        while time.monotonic() < end:
            job = self.job(job_id)
            if job["state"] in states:
                return job
            time.sleep(.1)
        raise AssertionError(f"{job_id}: expected {states}, last job {job}")

    def wait_api(self):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            try:
                return self.get("/api/health")
            except (AssertionError, OSError):
                time.sleep(.1)
        return self.get("/api/health")

    def results(self, job, name=None):
        require(job["state"] == "succeeded", job)
        downloads = {item["name"]: self.request(item["url"]) for item in job["results"]}
        require(set(downloads) == {"report.json", "redacted.png"}, job)
        for item in job["results"]:
            require(item["size"] == len(downloads[item["name"]]), item)
        if name:
            for filename, data in downloads.items():
                (self.out / f"{name}-{filename}").write_bytes(data)
        return json.loads(downloads["report.json"]), downloads["redacted.png"]

    def verify_inputs(self, job, source, regions):
        if self.data_dir is None:
            return
        directory = self.data_dir / "jobs" / job["id"]
        require((directory / "input.png").read_bytes() == source, "Source PNG changed")
        require((directory / "regions.json").read_bytes() == regions, "Source JSON changed")
        if job["state"] == "failed":
            require(not (directory / "output").exists(), "Failed job published output")

    def check_case(self, source, rectangles, expected_area, label):
        regions = json.dumps(rectangles).encode()
        accepted = self.submit(source, regions, name=label + ".png")
        require(accepted["state"] == "queued", accepted)
        job = self.wait(accepted["id"])
        report, picture = self.results(job, label)
        self.verify_inputs(job, source, regions)
        width, height, rows, info = png.Reader(bytes=picture).read()
        in_width, in_height, in_rows, in_info = png.Reader(bytes=source).read()
        require((width, height) == (in_width, in_height), "Image size changed")
        require(info["bitdepth"] == in_info["bitdepth"], "Channel depth changed")
        expected = {"regionCount": len(rectangles), "coveredPixels": expected_area,
                    "unchangedPixels": width * height - expected_area, "width": width, "height": height}
        require(report == expected and job["summary"] == report, job)
        covered = set()
        for rect in rectangles:
            covered.update(
                (x, y)
                for x in range(rect["x"], rect["x"] + rect["width"])
                for y in range(rect["y"], rect["y"] + rect["height"])
            )
        require(len(covered) == expected_area, f"bad estimate for {label}")
        for y, (result_row, original_row) in enumerate(zip(rows, in_rows, strict=True)):
            for x in range(width):
                offset = 3 * x
                wanted = (0, 0, 0) if (x, y) in covered else tuple(original_row[offset:offset + 3])
                require(tuple(result_row[offset:offset + 3]) == wanted, (label, x, y))
        self.records[label] = {"job": job, "report": report, "png_sha256": hashlib.sha256(picture).hexdigest(),
                               "inputs_verified": self.data_dir is not None}
        print(f"PASS {label}: {job['id']}, covered={expected_area}", flush=True)

    def functional(self):
        version = (ROOT / "VERSION").read_text().strip()
        self.records["runtime"] = {"platform": platform.platform(), "python": platform.python_version(),
                                   "url": self.base, "date": datetime.now().astimezone().isoformat()}
        self.records["health"] = self.get("/api/health")
        require(self.records["health"] == {"topic": "06", "status": "ok", "version": version}, "health")
        require(b'<form id="upload">' in self.request("/"), "HTML entry point")
        self.request("/app.js")
        self.request("/style.css")
        facts = json.loads(EXPECT.read_text(encoding="utf-8"))["facts"]
        source = PRIMARY.read_bytes()
        original = json.loads(REGIONS.read_bytes())
        self.check_case(source, original, 4, "primary")
        require(all(self.records["primary"]["report"][key] == value for key, value in facts.items()), facts)
        self.check_case(source, original * 2, 4, "duplicate")
        self.check_case(source, original + [{"x": 2, "y": 2, "width": 2, "height": 2}], 7, "overlap")
        self.check_case(source, [{"x": 0, "y": 0, "width": 4, "height": 4}], 16, "whole_image")
        self.check_case(source, [], 0, "empty_regions")
        source16 = rgb([[0, 0, 0, 147, 37123, 65534]], depth=16)
        self.check_case(source16, [{"x": 0, "y": 0, "width": 1, "height": 1}], 1, "rgb16_already_black")

        errors = [
            ("out_of_bounds", source, json.dumps(original + [{"x": 3, "y": 1, "width": 2, "height": 2}]).encode(),
             "region_out_of_bounds"),
            ("negative_x", source, b'[{"x":-1,"y":0,"width":1,"height":1}]', "region_out_of_bounds"),
            ("zero_width", source, b'[{"x":0,"y":0,"width":0,"height":1}]', "invalid_region"),
            ("boolean_x", source, b'[{"x":true,"y":0,"width":1,"height":1}]', "invalid_region"),
            ("fractional_y", source, b'[{"x":0,"y":0.5,"width":1,"height":1}]', "invalid_region"),
            ("bad_json", source, b"{", "invalid_regions"),
            ("duplicate_json_key", source, b'[{"x":1,"x":2,"y":0,"width":1,"height":1}]', "invalid_regions"),
            ("wrong_format", b"not png", REGIONS.read_bytes(), "invalid_image"),
            ("damaged_png", source[:38], REGIONS.read_bytes(), "invalid_image"),
        ]
        for label, image, regions, code in errors:
            job = self.wait(self.submit(image, regions, name=label + ".png")["id"])
            require(job["state"] == "failed" and job["error"]["code"] == code and not job["results"], job)
            self.get(f"/api/jobs/{job['id']}/results/redacted.png", 409)
            self.verify_inputs(job, image, regions)
            self.records[label] = job
            print(f"PASS {label}: {job['id']}", flush=True)

        before = self.get("/api/jobs")
        self.records["bad_parameter"] = self.submit(source, params=b'{"force":true}', status=400)
        require(self.records["bad_parameter"]["error"]["code"] == "invalid_params", self.records["bad_parameter"])
        self.submit(source, status=400, file_count=1)
        self.submit(source, status=400, file_count=3)
        self.records["upload_limit"] = self.submit(source, b" " * (1024 * 1024 + 1), status=413)
        self.get("/api/jobs/unknown", 404)
        self.get(f"/api/jobs/{self.records['primary']['job']['id']}/results/other.txt", 404)
        require(before == self.get("/api/jobs"), "Rejected requests changed the queue")
        self.check_case(source, original, 4, "after_invalid")

    def series(self, limit):
        TEST_ENV.write_text(f"FILELAB_CONCURRENCY={limit}\nFILELAB_TEST_DELAY=2.5\n")
        control("restart", WORKER)
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = [job["id"] for job in pool.map(lambda _: self.submit(PRIMARY.read_bytes()), range(4))]
        counts = []
        end = time.monotonic() + 25
        while time.monotonic() < end:
            # One GET takes a single database snapshot across jobs.
            jobs = [job for job in self.get("/api/jobs")["jobs"] if job["id"] in ids]
            counts.append(sum(job["state"] == "running" for job in jobs))
            if len(jobs) == 4 and all(job["state"] == "succeeded" for job in jobs):
                break
            time.sleep(.1)
        require(len(jobs) == 4 and all(job["state"] == "succeeded" for job in jobs), jobs)
        require(max(counts) == limit, (limit, counts))
        ordered = list(reversed(jobs))
        require([job["startedAt"] for job in ordered] == sorted(job["startedAt"] for job in ordered), ordered)
        self.records[f"series_{limit}"] = {"limit": limit, "peak_running": max(counts), "jobs": [
            {"id": job["id"], "queue_seconds": round(utc_seconds(job["startedAt"]) - utc_seconds(job["createdAt"]), 3),
             "run_seconds": round(utc_seconds(job["finishedAt"]) - utc_seconds(job["startedAt"]), 3),
             "job": job} for job in ordered
        ]}
        print(f"PASS series {limit}: peak={max(counts)}, all 4 succeeded", flush=True)

    def linux(self):
        require(os.geteuid() == 0, "Start Linux checks with sudo")
        since = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        require(not DROP_IN.exists() and not TEST_ENV.exists(), "A previous verification is active")
        DROP_IN.parent.mkdir(parents=True, exist_ok=True)
        DROP_IN.write_text(f"[Service]\nEnvironmentFile={TEST_ENV}\n")
        try:
            TEST_ENV.write_text("FILELAB_CONCURRENCY=1\nFILELAB_TEST_DELAY=2.5\n")
            control("daemon-reload")
            self.series(1)
            self.series(2)
            control("stop", WORKER)
            paused = self.submit(PRIMARY.read_bytes())["id"]
            require(self.job(paused)["state"] == "queued", paused)
            self.get(f"/api/jobs/{paused}/results/report.json", 409)
            time.sleep(.6)
            require(self.job(paused)["state"] == "queued", paused)
            TEST_ENV.write_text("FILELAB_CONCURRENCY=1\nFILELAB_TEST_DELAY=4\n")
            control("start", WORKER)
            require(self.wait(paused)["state"] == "succeeded", paused)
            self.records["paused_worker"] = self.job(paused)
            print(f"PASS stop and start worker: {paused}", flush=True)

            active = self.submit(PRIMARY.read_bytes())["id"]
            self.wait(active, ("running",))
            pid = control("show", "-p", "MainPID", "--value", WORKER)
            control("restart", API)
            self.wait_api()
            require(control("show", "-p", "MainPID", "--value", WORKER) == pid, "worker restarted with API")
            job = self.wait(active)
            require(job["state"] == "succeeded", job)
            self.results(self.job(paused))
            self.records["api_restart"] = {"worker_pid": pid, "job": job, "old_result_id": paused}
            print(f"PASS restart API: worker PID {pid}; job {active}", flush=True)

            crashed = self.submit(PRIMARY.read_bytes())["id"]
            self.wait(crashed, ("running",))
            pending = self.submit(PRIMARY.read_bytes())["id"]
            require(self.job(pending)["state"] == "queued", pending)
            children_path = Path(f"/proc/{pid}/task/{pid}/children")
            child_pids = children_path.read_text().split()
            # Worker launches from a thread, so inspect the cgroup via a PPID query as well.
            if not child_pids:
                child_pids = command("pgrep", "-P", pid).split()
            control("kill", "--kill-whom=main", "--signal=KILL", WORKER)
            failed = self.wait(crashed)
            require(failed["state"] == "failed" and failed["error"]["code"] == "interrupted", failed)
            self.get(f"/api/jobs/{crashed}/results/redacted.png", 409)
            require(all(not Path(f"/proc/{child}").exists() for child in child_pids), child_pids)
            require(self.wait(pending)["state"] == "succeeded", pending)
            self.records["worker_crash"] = {"killed_worker_pid": pid, "exited_child_pids": child_pids,
                                            "failed_job": failed, "continued_job": self.job(pending)}
            print(f"PASS crash worker: {crashed}; next job {pending}", flush=True)
        finally:
            DROP_IN.unlink(missing_ok=True)
            TEST_ENV.unlink(missing_ok=True)
            control("daemon-reload")
            control("restart", WORKER)
        self.records["services"] = command("systemctl", "show", API, WORKER, "-p", "User", "-p", "MainPID",
                                           "-p", "UnitFileState", "-p", "ActiveState", "-p", "KillMode")
        self.records["ports"] = command("ss", "-ltnp")
        self.records["ownership"] = command("stat", "-c", "%U:%G %a %n", "/opt/filelab",
                                            "/etc/filelab/filelab.env", "/var/lib/filelab",
                                            "/var/lib/filelab/jobs.sqlite3")
        self.records["hashes"] = subprocess.check_output(
            ["sha256sum", "--check", "CODE-SHA256.txt"], cwd="/opt/filelab", text=True)
        self.records["boot_before"] = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        journal = command("journalctl", "-u", API, "-u", WORKER, "--since", since, "-o", "short-iso", "--no-pager")
        (self.out / "journal.txt").write_text(journal + "\n", encoding="utf-8")

    def save(self):
        (self.out / "observations.json").write_text(
            json.dumps(self.records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Проверка FileLab 06 и сохранение фактических результатов")
    parser.add_argument("url")
    parser.add_argument("output", type=Path)
    parser.add_argument("--linux", action="store_true", help="проверить systemd на отдельной учебной VM")
    parser.add_argument("--data-dir", type=Path, help="Проверить сохранённые исходные файлы")
    arguments = parser.parse_args()
    checks = Checks(arguments.url, arguments.output, arguments.data_dir)
    try:
        checks.functional()
        if arguments.linux:
            checks.linux()
    finally:
        checks.save()
