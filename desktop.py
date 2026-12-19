"""Launch TutorOS in a dedicated Edge window and own its background processes."""
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
import ctypes
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
import traceback
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4

from launch import ROOT, find_edge, stop_server
from tutoros.runtime_database import isolated_database, portable_directory


PORTABLE = portable_directory()
RUNTIME = PORTABLE / "data" if PORTABLE else ROOT / ".tmp" / "desktop"
STARTUP_TIMEOUT = 120
ERROR_SHOWN = 2
APP_URL = re.compile(rb"\bhttp://127\.0\.0\.1:([1-9][0-9]{0,4})\b")
LOCAL_HTTP = build_opener(ProxyHandler({}))


@contextmanager
def instance_lock(path):
    import msvcrt

    stream = os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_BINARY), "r+b", buffering=0)
    with stream:
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield None
            return
        try:
            yield stream
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def publish(stream, state):
    stream.seek(0)
    stream.write(b"\0" + json.dumps(state, ensure_ascii=False).encode("utf-8"))
    stream.truncate()


def read_state(path):
    try:
        with path.open("rb") as stream:
            stream.seek(1)
            return json.loads(stream.read())
    except (OSError, ValueError):
        return {}


def show_error(message):
    ctypes.windll.user32.MessageBoxW(None, message, "TutorOS", 0x10)


def browser_command(edge, url, profile):
    return [str(edge), f"--user-data-dir={profile}", f"--app={url}",
            "--disable-background-mode", "--no-first-run", "--no-default-browser-check"]


def edge_window_owner(hwnd):
    user32 = ctypes.windll.user32
    if not user32.IsWindow(wintypes.HWND(hwnd)):
        return None
    klass = ctypes.create_unicode_buffer(100)
    user32.GetClassNameW(wintypes.HWND(hwnd), klass, len(klass))
    if klass.value != "Chrome_WidgetWin_1":
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value or None


def find_window(title):
    user32 = ctypes.windll.user32
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    found = []

    @callback
    def visit(hwnd, _):
        text = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(wintypes.HWND(hwnd), text, len(text))
        if title in text.value and user32.IsWindowVisible(wintypes.HWND(hwnd)):
            if pid := edge_window_owner(hwnd):
                found.append((hwnd, pid))
                return False
        return True

    user32.EnumWindows(visit, 0)
    return next(iter(found), None)


def focus_existing(lock_path):
    deadline = monotonic() + STARTUP_TIMEOUT
    while monotonic() < deadline:
        state = read_state(lock_path)
        if state.get("status") == "failed":
            return ERROR_SHOWN
        if (hwnd := state.get("window")) and edge_window_owner(hwnd) == state.get("browser_pid"):
            user32 = ctypes.windll.user32
            user32.ShowWindow(wintypes.HWND(hwnd), 9)  # SW_RESTORE
            if not user32.SetForegroundWindow(wintypes.HWND(hwnd)):
                user32.FlashWindow(wintypes.HWND(hwnd), True)
            return 0
        sleep(.15)
    return 1


@contextmanager
def splash_page(title, status):
    page = (ROOT / "assets" / "splash.html").read_bytes().replace(b"{{WINDOW_TITLE}}", title.encode())

    class SplashHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/splash.html":
                body, content = page, "text/html; charset=utf-8"
            elif self.path == "/status":
                body, content = json.dumps(status.copy()).encode(), "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), SplashHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/splash.html"
        finally:
            server.shutdown()
            thread.join()


def update_requested():
    if not PORTABLE or os.environ.get("TUTOROS_UPDATE_SUPERVISED") != "1":
        return False
    if (RUNTIME / "pending_restore.json").is_file():
        return True
    try:
        return json.loads((RUNTIME / "pending_update.json").read_bytes()).get("phase") == "staged"
    except FileNotFoundError:
        return False


def streamlit_port(log_path):
    with log_path.open("rb") as log:
        line = APP_URL.search(log.read(65536))
    return int(line[1]) if line else None


def healthy(url):
    try:
        with LOCAL_HTTP.open(url + "/api/v1/system/health", timeout=.8) as response:
            return response.status == 200 and json.load(response).get("status") == "ok"
    except (URLError, OSError):
        return False


def worker_ready(database, pid):
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.1)) as conn:
            row = conn.execute("SELECT pid FROM worker_state WHERE id=1").fetchone()
            return row == (pid,)
    except sqlite3.Error:
        return False


def require_children(server, worker):
    for label, process in (("网页服务", server), ("后台任务", worker)):
        if (code := process.poll()) is not None:
            raise RuntimeError(f"{label}提前退出，退出码 {code}。")


def start_child(args, log):
    return subprocess.Popen(args, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                            creationflags=subprocess.CREATE_NO_WINDOW)


def run_desktop(lock, logs):
    server = worker = browser = window = None
    problem = None
    state = {"status": "starting", "launcher_pid": os.getpid(), "port": None}
    status = {"phase": "starting"}
    publish(lock, state)
    title = f"TutorOS · 正在启动 {uuid4().hex[:10]}"
    try:
        database = isolated_database()
        python = str(Path(sys.executable).with_name("python.exe"))
        deadline = monotonic() + STARTUP_TIMEOUT
        with (logs / "server.log").open("wb") as server_log, (logs / "worker.log").open("wb") as worker_log, \
                splash_page(title, status) as splash_url:
            browser = subprocess.Popen(browser_command(find_edge(), splash_url, RUNTIME / "edge-profile"), cwd=ROOT,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            state.update(splash_url=splash_url, edge_start_pid=browser.pid)
            publish(lock, state)
            command = [python, "-B", "-X", "utf8", "-m", "tutoros.api", "--server.port=0"]
            server = start_child(command, server_log)
            worker = start_child([python, "-B", "-X", "utf8", "-m", "tutoros.worker"], worker_log)
            state.update(server_pid=server.pid, worker_pid=worker.pid, database=str(database))
            publish(lock, state)
            port = None
            window_lost_at = None
            while monotonic() < deadline:
                require_children(server, worker)
                if window and edge_window_owner(window[0]) != window[1]:
                    window = None
                    window_lost_at = monotonic()
                    state.pop("window", None)
                    state.pop("browser_pid", None)
                    publish(lock, state)
                if window is None and (window := find_window(title)):
                    window_lost_at = None
                    state.update(window=window[0], browser_pid=window[1])
                    publish(lock, state)
                if window_lost_at is not None and monotonic() - window_lost_at > 1:
                    return 0
                if port is None and (port := streamlit_port(logs / "server.log")):
                    state.update(port=port, url=f"http://127.0.0.1:{port}")
                    publish(lock, state)
                if window and port and healthy(state["url"]) and worker_ready(database, worker.pid):
                    require_children(server, worker)
                    status.update(phase="ready", url=state["url"])
                    state["status"] = "running"
                    publish(lock, state)
                    break
                sleep(.12)
            else:
                missing = [name for name, ready in (("网页服务", port and healthy(state["url"])),
                           ("后台任务", worker_ready(database, worker.pid)), ("专用窗口", window)) if not ready]
                raise RuntimeError(f"{STARTUP_TIMEOUT} 秒内尚未就绪："+"、".join(missing))
            print(f"Ready: {state['url']}; window PID {window[1]}", flush=True)
            # Edge's first process can forward. Keep the server for the actual app window.
            while edge_window_owner(window[0]) == window[1]:
                if update_requested():
                    ctypes.windll.user32.PostMessageW(wintypes.HWND(window[0]), 0x10, 0, 0)
                    break
                require_children(server, worker)
                sleep(.2)
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        problem = exc
        state["status"] = "failed"
        publish(lock, state)
        traceback.print_exc()
        if window and edge_window_owner(window[0]) == window[1]:
            ctypes.windll.user32.PostMessageW(wintypes.HWND(window[0]), 0x10, 0, 0)
    finally:
        for process in (worker, server, browser):
            if process is not None:
                stop_server(process)
        if state["status"] != "failed":
            state["status"] = "stopped"
        publish(lock, state)
    show_error(f"TutorOS 未能继续运行。\n{problem}\n\n启动日志：{logs / 'startup.log'}")
    return ERROR_SHOWN


def main():
    try:
        if PORTABLE:
            os.environ["TUTOROS_DB_PATH"] = str(PORTABLE / "data" / "tutoros.sqlite3")
            os.environ.pop("DEEPSEEK_API_KEY", None)
        logs = RUNTIME / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        lock_path = RUNTIME / "runtime.lock"
        with instance_lock(lock_path) as lock:
            if lock is None:
                return focus_existing(lock_path)
            with (logs / "startup.log").open("a", encoding="utf-8", buffering=1) as log, \
                    redirect_stdout(log), redirect_stderr(log):
                print(f"Starting TutorOS launcher PID {os.getpid()}")
                return run_desktop(lock, logs)
    except OSError as exc:
        show_error(f"无法启动 TutorOS：{exc}\n请检查 {RUNTIME / 'logs' / 'startup.log'}")
        return ERROR_SHOWN


if __name__ == "__main__":
    raise SystemExit(main())
