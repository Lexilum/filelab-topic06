import argparse
import hashlib
import json
import os
from pathlib import Path

from verify import Checks, PRIMARY, command, control, require


def main():
    parser = argparse.ArgumentParser(description="Сравнить очередь и результат до и после перезагрузки Ubuntu")
    parser.add_argument("phase", choices=("before", "after"))
    parser.add_argument("evidence", type=Path, help="Постоянная папка с observations.json")
    options = parser.parse_args()
    require(os.geteuid() == 0, "Запускать внутри выделенной VM через sudo")
    checks = Checks("http://127.0.0.1", options.evidence, Path("/var/lib/filelab"))
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    path = options.evidence / "reboot-preparation.json"
    if options.phase == "before":
        prior = json.loads((options.evidence / "observations.json").read_text(encoding="utf-8"))
        confirmed_id = prior["primary"]["job"]["id"]
        report, picture = checks.results(checks.job(confirmed_id))
        require(report["coveredPixels"] == 4, report)
        control("stop", "filelab-worker")
        try:
            waiting = checks.submit(PRIMARY.read_bytes(), name="queued-before-reboot.png")["id"]
            require(checks.job(waiting)["state"] == "queued", waiting)
            path.write_text(json.dumps({
                "boot_before": boot_id,
                "completed_job": confirmed_id,
                "queued_job": waiting,
                "png_sha256_before": hashlib.sha256(picture).hexdigest(),
            }, indent=2) + "\n", encoding="utf-8")
            print(f"Before reboot: {boot_id}; queued: {waiting}", flush=True)
            control("reboot", "--no-wall")
        except Exception:
            control("start", "filelab-worker")
            raise
        return

    before = json.loads(path.read_text(encoding="utf-8"))
    require(boot_id != before["boot_before"], "Гостевая ОС не перезагрузилась")
    health = checks.wait_api()
    services = control("is-active", "filelab-api", "filelab-worker", "nginx", "ssh.socket").splitlines()
    require(services == ["active"] * 4, services)
    _, picture = checks.results(checks.job(before["completed_job"]))
    digest = hashlib.sha256(picture).hexdigest()
    require(digest == before["png_sha256_before"], "Готовый PNG изменился")
    pending = checks.wait(before["queued_job"])
    require(pending["state"] == "succeeded", pending)
    (options.evidence / "reboot.json").write_text(json.dumps({
        **before, "boot_after": boot_id, "png_sha256_after": digest,
        "health": health, "services": services, "queued_job_after": pending,
        "os": command("lsb_release", "-ds"),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"PASS reboot: {boot_id}; previous PNG verified; queued job completed")


if __name__ == "__main__":
    main()
