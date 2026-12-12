import json
import os
import re
import shutil
import sqlite3
import uuid
from contextlib import closing
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore
from urllib.parse import urlsplit

from filelab import MAX_REGIONS_FILE, MAX_UPLOAD, RESULTS, ROOT, VERSION, connect, describe, job_dir, log, now, prepare_storage

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
JOB_PATH = re.compile(r"/api/jobs/([A-Za-z0-9_-]{1,128})(?:/results/([a-z.]+))?")
UPLOADS = (("input.png", MAX_UPLOAD), ("regions.json", MAX_REGIONS_FILE))
MAX_BODY = MAX_UPLOAD + MAX_REGIONS_FILE + 64 * 1024


class RequestError(Exception):
    def __init__(self, status, code, message):
        self.status = status
        self.code = code
        self.message = message


def parse_upload(content_type, body):
    if not content_type.lower().startswith("multipart/form-data;"):
        raise RequestError(400, "invalid_form", "Используйте multipart/form-data.")
    content_type = content_type.encode("ascii", errors="ignore")
    form = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + content_type + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
    )
    if not form.is_multipart() or form.defects:
        raise RequestError(400, "invalid_form", "Не удалось прочитать поля формы.")

    files = []
    params_seen = False
    for part in form.iter_parts():
        field = part.get_param("name", header="content-disposition")
        if part.get_content_disposition() != "form-data" or part.is_multipart() or part.defects:
            raise RequestError(400, "invalid_form", "Некорректная часть формы.")
        if part.get("Content-Transfer-Encoding") not in (None, "binary", "8bit", "7bit"):
            raise RequestError(400, "invalid_form", "Форма должна передавать исходные байты.")
        if field == "files":
            if len(files) == len(UPLOADS) or not part.get_filename():
                raise RequestError(400, "invalid_file_count", "Выберите PNG и regions.json.")
            storage_name, limit = UPLOADS[len(files)]
            data = part.get_payload(decode=True)
            if len(data) > limit:
                raise RequestError(413, "file_too_large", "Лимит PNG — 10 МиБ, JSON — 1 МиБ.")
            original_name = part.get_filename().replace("\\", "/").rsplit("/", 1)[-1][:255]
            files.append((storage_name, original_name, data))
        elif field == "params" and not params_seen:
            params_seen = True
            try:
                raw = part.get_payload(decode=True)
                if len(raw) > 1024 or json.loads(raw.decode("utf-8")) != {}:
                    raise ValueError
            except ValueError:
                raise RequestError(400, "invalid_params", "Для темы 06 параметры задаются пустым объектом {}.")
        else:
            raise RequestError(400, "invalid_form", "Допустимые поля формы — files и params.")
    if len(files) != len(UPLOADS):
        raise RequestError(400, "invalid_file_count", "Выберите PNG и regions.json.")
    return files


class Server(ThreadingHTTPServer):
    def __init__(self, address):
        self.slots = BoundedSemaphore(8)
        super().__init__(address, Handler)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(15)
        return connection, address

    def process_request(self, connection, address):
        if self.slots.acquire(blocking=False):
            super().process_request(connection, address)
        else:
            self.shutdown_request(connection)

    def process_request_thread(self, connection, address):
        try:
            super().process_request_thread(connection, address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "FileLab"

    def log_message(self, format, *args):
        pass

    def response_headers(self, status, mime, size, attachment=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(size))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
        self.end_headers()

    def reply(self, status, response):
        payload = json.dumps(response, ensure_ascii=False).encode("utf-8")
        self.response_headers(status, "application/json; charset=utf-8", len(payload))
        self.wfile.write(payload)

    def error(self, status, code, message):
        self.reply(status, {"error": {"code": code, "message": message}})

    def send_file(self, path, mime, attachment=None):
        with path.open("rb") as source:
            self.response_headers(200, mime, path.stat().st_size, attachment)
            shutil.copyfileobj(source, self.wfile, length=64 * 1024)

    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if path in STATIC:
                name, mime = STATIC[path]
                self.send_file(ROOT / "public" / name, mime)
                return
            if path == "/api/health":
                with closing(connect()) as db:
                    db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone()
                self.reply(200, {"status": "ok", "version": VERSION, "topic": "06"})
                return
            if path == "/api/jobs":
                with closing(connect()) as db:
                    jobs = db.execute("SELECT * FROM jobs ORDER BY seq DESC LIMIT 100").fetchall()
                self.reply(200, {"jobs": [describe(row) for row in jobs]})
                return
            match = JOB_PATH.fullmatch(path)
            if match:
                job_id, name = match.groups()
                with closing(connect()) as db:
                    row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    self.error(404, "job_not_found", "Задание не найдено.")
                elif name is None:
                    self.reply(200, describe(row))
                elif row["state"] != "succeeded":
                    self.error(409, "result_not_ready", "Готовый результат отсутствует.")
                elif name in RESULTS:
                    attachment = name if name == "report.json" else None
                    self.send_file(job_dir(job_id) / "output" / name, RESULTS[name], attachment)
                else:
                    self.error(404, "result_not_found", "Файл результата не найден.")
                return
            self.error(404, "not_found", "Страница не найдена.")
        except FileNotFoundError:
            self.error(404, "result_not_found", "Файл не найден.")
        except sqlite3.Error as exc:
            log("database_error", error=str(exc))
            self.error(503, "database_unavailable", "Хранилище временно недоступно.")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def do_POST(self):
        if urlsplit(self.path).path != "/api/jobs":
            self.error(404, "not_found", "Страница не найдена.")
            return
        try:
            length = self.headers.get("Content-Length", "")
            if not length.isascii() or not length.isdecimal() or len(length) > 10:
                raise RequestError(400, "invalid_length", "Укажите корректный Content-Length.")
            length = int(length)
            if length > MAX_BODY:
                raise RequestError(413, "file_too_large", "Лимит PNG — 10 МиБ, JSON — 1 МиБ.")
            body = self.rfile.read(length)
            if len(body) != length:
                raise RequestError(400, "invalid_length", "Форма получена не полностью.")
            uploads = parse_upload(self.headers.get("Content-Type", ""), body)
            job_id = str(uuid.uuid4())
            directory = job_dir(job_id)
            directory.mkdir()
            try:
                files = []
                for storage_name, original_name, data in uploads:
                    (directory / storage_name).write_bytes(data)
                    files.append({"name": original_name, "size": len(data)})
                with closing(connect()) as db:
                    db.execute(
                        """INSERT INTO jobs(id,state,created_at,params,files)
                           VALUES (?, 'queued', ?, '{}', ?)""",
                        (job_id, now(), json.dumps(files)),
                    )
            except (OSError, sqlite3.Error):
                shutil.rmtree(directory, ignore_errors=True)
                raise
            log("accepted", id=job_id, size=sum(file["size"] for file in files))
            self.reply(202, {"id": job_id, "state": "queued"})
        except RequestError as exc:
            self.error(exc.status, exc.code, exc.message)
        except TimeoutError:
            self.error(408, "upload_timeout", "Истекло время приёма файла.")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, sqlite3.Error) as exc:
            log("storage_error", error=str(exc))
            self.error(503, "storage_unavailable", "Не удалось сохранить задание.")


if __name__ == "__main__":
    prepare_storage()
    port = int(os.environ.get("FILELAB_PORT", "3000"))
    with Server(("127.0.0.1", port)) as server:
        log("api_ready", version=VERSION, port=port)
        server.serve_forever()
