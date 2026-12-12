import argparse
import json
import os
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


ROOT = Path(__file__).resolve().parent
PORT = int(os.environ.get("FILELAB_DEMO_PORT", "18066"))
URL = f"http://127.0.0.1:{PORT}"
HTTP = build_opener(ProxyHandler({}))


def healthy():
    try:
        with HTTP.open(URL + "/api/health", timeout=1) as response:
            data = json.load(response)
        return data == {"status": "ok", "version": (ROOT / "VERSION").read_text().strip(), "topic": "06"}
    except (OSError, ValueError):
        return False


def main():
    parser = argparse.ArgumentParser(description="FileLab 06 local demonstration")
    parser.add_argument("--check", type=Path, help="Run the acceptance checks, save results and exit")
    parser.add_argument("--no-browser", action="store_true", help="Start locally without opening a browser")
    args = parser.parse_args()
    data_dir = args.check.resolve() / "data" if args.check else ROOT / "var"
    env = os.environ.copy()
    env.update(
        FILELAB_DATA=str(data_dir),
        FILELAB_PORT=str(PORT),
        FILELAB_CONCURRENCY="1",
        FILELAB_TEST_DELAY="0",
        PYTHONUTF8="1",
        PYTHONPATH=str(ROOT / "wheelhouse" / "pypng-0.20220715.0-py3-none-any.whl"),
    )
    if healthy():
        if args.check:
            raise SystemExit(f"Port {PORT} is already in use by FileLab.")
        if not args.no_browser:
            webbrowser.open(URL)
        return
    processes = []
    try:
        for script in ("server.py", "worker.py"):
            processes.append(subprocess.Popen([sys.executable, "-B", str(ROOT / script)], env=env))
        for _ in range(40):
            if any(process.poll() is not None for process in processes):
                raise SystemExit("FileLab API or worker stopped during startup.")
            if healthy():
                break
            time.sleep(0.25)
        else:
            raise SystemExit(f"FileLab did not start on port {PORT}.")
        if args.check:
            subprocess.run(
                [sys.executable, "-B", str(ROOT / "verify.py"), URL,
                 str(args.check.resolve() / "evidence"), "--data-dir", str(data_dir)],
                env=env,
                check=True,
            )
            return
        print(f"FileLab 06 is ready at {URL}. Keep this window open. Ctrl+C stops it.", flush=True)
        if not args.no_browser:
            webbrowser.open(URL)
        while all(process.poll() is None for process in processes):
            time.sleep(1)
        raise SystemExit("FileLab API or worker stopped.")
    except KeyboardInterrupt:
        pass
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            process.wait()


if __name__ == "__main__":
    main()
