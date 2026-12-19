"""Portable update supervisor. A packaged copy lives outside app/ and uses only the standard library."""
from contextlib import closing
import ctypes
from hashlib import sha256
from datetime import date
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import sqlite3
import stat
import subprocess
from threading import Thread
from time import monotonic, sleep
from urllib.request import ProxyHandler, build_opener
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

MAX_PATCH = 32 * 1024 * 1024
RUNTIME_VERSION = "3.14.10-r3"
ALLOWED = {"app.py", "desktop.py", "launch.py", "assets", "tutoros", "tutoros_typst", "backend", "web", "docs", "requirements.txt"}


def write_state(path, value):
    temp = path.with_name(path.name + "." + uuid4().hex)
    try:
        with temp.open("x", encoding="utf-8") as file:
            json.dump(value, file, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def version_key(value):
    if not re.fullmatch(r"\d{1,4}\.\d{1,4}\.\d{1,4}(?:-r\d{1,4})?", value):
        raise ValueError("更新版本号格式无效。")
    parts = value.split("-r")
    return (*map(int, parts[0].split(".")), int(parts[1]) if len(parts) == 2 else 0)


def app_version_key(value):
    major, minor, patch, revision = version_key(value)
    return major, minor, patch, "-r" not in value, revision


def backup_scope(database):
    return sha256(database.name.encode()).hexdigest()[:16]


def prune_snapshots(database, *, keep=None):
    folder = database.parent / "backups"
    scope = backup_scope(database)
    automatic = list(folder.glob(f"daily-{scope}-????-??-??.sqlite3"))
    automatic.extend(folder.glob(f"web-migration-{scope}-*.sqlite3"))
    if database.name == "tutoros.sqlite3":
        automatic.extend(p for p in folder.glob("before-update-*.sqlite3")
                         if re.fullmatch(r"before-update-[0-9a-f]{32}\.sqlite3", p.name))
    protected = {keep, folder / f"daily-{scope}-{date.today().isoformat()}.sqlite3"}
    try:
        pending = json.loads((database.parent / "pending_update.json").read_bytes())
        if pending.get("database_backup"):
            protected.add(folder / pending["database_backup"])
    except FileNotFoundError:
        pass
    files = sorted(automatic, key=lambda p: (p in protected, p.stat().st_mtime_ns, p.name), reverse=True)
    for path in files[5:]:
        path.unlink(missing_ok=True)


def current_version(root):
    receipt = root / "data/web-version.json"
    if receipt.is_file():
        return json.loads(receipt.read_bytes())["version"]
    preset = root / "release_preset.json"
    if preset.is_file():
        value = json.loads(preset.read_bytes()).get("version", "")
        if re.fullmatch(r"3\.\d{1,4}\.\d{1,4}(?:-r\d{1,4})?", value):
            return value
    return "3.0.0"


def reserved(part):
    # PureWindowsPath handles Windows device names even in cross-platform protocol tests.
    return PureWindowsPath(part).is_reserved() or part.endswith((" ", "."))


def patch_files(archive):
    files = []
    seen = set()
    total = 0
    for entry in archive.infolist():
        name = entry.filename.removesuffix("/")
        parts = name.split("/")
        if (parts[0] not in ALLOWED or any(p in {"", ".", ".."} or not p.isprintable() or
                any(c in p for c in '\\:<>"|?*') or reserved(p)
                for p in parts) or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG, stat.S_IFDIR)):
            raise ValueError("补丁含越界路径或不支持的文件。")
        if name.casefold() in seen:
            raise ValueError("补丁含重复路径。")
        seen.add(name.casefold())
        total += entry.file_size
        if total > 128 * 1024 * 1024 or len(seen) > 6000:
            raise ValueError("补丁解压大小或文件数超过上限。")
        if not entry.is_dir():
            files.append(entry)
    if not files:
        raise ValueError("补丁没有应用文件。")
    return files


def marker(root):
    return root / "data/pending_update.json"


def stage(root, raw, expected, version, minimum):
    if version_key(minimum) > version_key(RUNTIME_VERSION):
        raise ValueError("此版本需要更新运行时，请使用完整便携包。")
    if app_version_key(version) <= app_version_key(current_version(root)):
        raise ValueError("补丁版本须高于当前版本。")
    if len(raw) > MAX_PATCH or sha256(raw).hexdigest() != expected.lower():
        raise ValueError("补丁校验未通过。")
    if marker(root).exists():
        raise ValueError("已有更新等待重启。")
    from io import BytesIO
    try:
        with ZipFile(BytesIO(raw)) as archive:
            patch_files(archive)
            if archive.testzip():
                raise ValueError("补丁 ZIP 损坏。")
    except (BadZipFile, RuntimeError, NotImplementedError):
        raise ValueError("补丁 ZIP 无法读取。") from None
    # A private, unique payload is fully written before its journal becomes visible.
    name = "web-patch-" + uuid4().hex + ".zip"
    path = root / "data" / name
    path.write_bytes(raw)
    try:
        write_state(marker(root), {"phase": "staged", "file": name, "sha256": expected.lower(), "version": version})
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def retire(root, path):
    history = root / "update-history"
    history.mkdir(exist_ok=True)
    path.rename(history / (path.name + "-" + uuid4().hex))


def finish(root, journal, message):
    write_state(root / "data/last-update.json", {"version": journal["version"], "result": message})
    marker(root).unlink(missing_ok=True)
    name = journal.get("file", "")
    if re.fullmatch(r"web-patch-[0-9a-f]{32}\.zip", name):
        (root / "data" / name).unlink(missing_ok=True)


def rollback(root, journal):
    journal["phase"] = "rolling_back"
    write_state(marker(root), journal)
    app, old = root / "app", root / "app_old"
    if old.exists():
        if app.exists():
            retire(root, app)
        old.rename(app)
    if not app.is_dir():
        raise RuntimeError("原版应用目录缺失，请使用完整便携包。")
    database = root / "data/tutoros.sqlite3"
    snapshot = journal["database_backup"]
    backup = None
    if snapshot is not None:
        if not re.fullmatch(r"before-update-[0-9a-f]{32}\.sqlite3", snapshot):
            raise ValueError("更新前数据库快照编号无效。")
        backup = database.parent / "backups" / snapshot
        if not backup.is_file():
            raise RuntimeError("缺少本次更新前的数据库快照。")
    # Keep the trial's SQLite files, including sidecars, before restoring the original snapshot.
    recovery = database.parent / "backups" / ("trial-" + journal["file"][10:-4])
    recovery.mkdir(parents=True, exist_ok=True)
    for suffix in ("-wal", "-shm", "-journal", ""):
        src = database.with_name(database.name + suffix)
        dest = recovery / src.name
        if src.exists() and not dest.exists():
            src.replace(dest)
    if backup is not None:
        temp = recovery / "restoring.tmp"
        shutil.copyfile(backup, temp)
        temp.replace(database)
    finish(root, journal, "rolled_back")


def switch(root, journal):
    name = journal["file"]
    if not re.fullmatch(r"web-patch-[0-9a-f]{32}\.zip", name):
        raise ValueError("更新记录中的补丁路径无效。")
    path = root / "data" / name
    if sha256(path.read_bytes()).hexdigest() != journal["sha256"]:
        raise ValueError("暂存补丁校验失败。")
    app, new, old = (root / n for n in ("app", "app_new", "app_old"))
    if new.exists():
        retire(root, new)
    # Preserve local files such as imported library materials across app-only patches.
    shutil.copytree(app, new, ignore=shutil.ignore_patterns("__pycache__"))
    with ZipFile(path) as archive:
        for entry in patch_files(archive):
            target = new / entry.filename
            if not target.resolve().is_relative_to(new.resolve()):
                raise ValueError("补丁目标越界。")
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, target.open("wb") as destination:
                shutil.copyfileobj(source, destination)
    database = root / "data/tutoros.sqlite3"
    journal["database_backup"] = None
    if database.exists():
        backups = database.parent / "backups"
        backups.mkdir(exist_ok=True)
        name = "before-update-" + uuid4().hex + ".sqlite3"
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as source, closing(
                sqlite3.connect(backups / name)) as destination:
            source.backup(destination)
        journal["database_backup"] = name
        prune_snapshots(database, keep=backups / name)
    if old.exists():
        retire(root, old)
    journal["phase"] = "switching"
    write_state(marker(root), journal)
    app.rename(old)
    new.rename(app)
    journal["phase"] = "trial"
    write_state(marker(root), journal)


class TrialProcess:
    """Assign the suspended launcher to a Windows job before any child can start."""
    def __init__(self, root):
        import _winapi
        from ctypes import wintypes as w

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
        api.CreateJobObjectW.restype = w.HANDLE
        api.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        api.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
        api.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p]
        api.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
        api.ResumeThread.argtypes = [w.HANDLE]
        api.ResumeThread.restype = w.DWORD
        self.api = api
        self.job = api.CreateJobObjectW(None, None)
        if not self.job:
            raise ctypes.WinError(ctypes.get_last_error())
        class Basic(ctypes.Structure):
            _fields_ = [("user_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", w.DWORD),
                        ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t), ("processes", w.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", w.DWORD), ("schedule", w.DWORD)]
        class Extended(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]
        limits = Extended()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        self.handle = thread = None
        try:
            if not api.SetInformationJobObject(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            args = [str(root / "runtime/pythonw.exe"), "-B", "-X", "utf8", str(root / "app/desktop.py")]
            self.handle, thread, self.pid, _ = _winapi.CreateProcess(
                args[0], subprocess.list2cmdline(args), None, None, False, subprocess.CREATE_NO_WINDOW | 4,
                None, str(root / "app"), subprocess.STARTUPINFO())
            if not api.AssignProcessToJobObject(self.job, self.handle) or api.ResumeThread(thread) == 0xffffffff:
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            if self.handle is not None:
                _winapi.TerminateProcess(self.handle, 1)
                _winapi.CloseHandle(self.handle)
            _winapi.CloseHandle(self.job)
            raise
        finally:
            if thread is not None:
                _winapi.CloseHandle(thread)

    def poll(self):
        import _winapi
        if _winapi.WaitForSingleObject(self.handle, 0) == 0:
            return _winapi.GetExitCodeProcess(self.handle)
        return None

    def stop(self):
        from ctypes import wintypes as w
        class Accounting(ctypes.Structure):
            _fields_ = [("times", ctypes.c_int64 * 4), ("faults", w.DWORD), ("total", w.DWORD),
                        ("active", w.DWORD), ("terminated", w.DWORD)]
        if not self.api.TerminateJobObject(self.job, 1):
            raise ctypes.WinError(ctypes.get_last_error())
        info = Accounting()
        deadline = monotonic() + 8
        while monotonic() < deadline:
            if not self.api.QueryInformationJobObject(self.job, 1, ctypes.byref(info), ctypes.sizeof(info), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if info.active == 0:
                self.wait()
                return
            sleep(.05)
        raise RuntimeError("新版子进程尚未退出，请重新启动 TutorOS 以恢复。")

    def wait(self):
        import _winapi
        _winapi.WaitForSingleObject(self.handle, _winapi.INFINITE)
        result = _winapi.GetExitCodeProcess(self.handle)
        _winapi.CloseHandle(self.handle)
        _winapi.CloseHandle(self.job)
        return result


def ready(root, child, timeout=45):
    http = build_opener(ProxyHandler({}))
    deadline = monotonic() + timeout
    while child.poll() is None and monotonic() < deadline:
        try:
            with (root / "data/runtime.lock").open("rb") as file:
                file.seek(1)
                state = json.load(file)
            if state.get("launcher_pid") == child.pid:
                if state["status"] == "failed":
                    return False
                if state["status"] == "running":
                    url = f"http://127.0.0.1:{int(state['port'])}/api/v1/system/health"
                    with http.open(url, timeout=.5) as response:
                        if json.load(response).get("status") == "ok":
                            return True
        except (OSError, ValueError, KeyError):
            pass
        sleep(.12)
    return False


def notify_rollback():
    ctypes.windll.user32.MessageBoxW(None, "更新已安全回滚。已恢复原版应用，教学数据库保留在 data 目录。",
                                   "TutorOS", 0x40)


def supervise(root):
    os.environ["TUTOROS_WEB_CORE"] = "1"
    os.environ["TUTOROS_UPDATE_SUPERVISED"] = "1"
    while True:
        child = None
        if (root / "data/pending_restore.json").exists():
            subprocess.run([str(root / "runtime/python.exe"), "-B", "-m", "tutoros.data_transfer"],
                           cwd=root / "app", check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if marker(root).exists():
            journal = json.loads(marker(root).read_bytes())
            if journal["phase"] == "accepted":
                write_state(root / "data/web-version.json", {"version": journal["version"]})
                finish(root, journal, "updated")
            elif journal["phase"] in ("switching", "trial", "rolling_back"):
                rollback(root, journal)
                Thread(target=notify_rollback, daemon=True).start()
            elif journal["phase"] == "staged":
                try:
                    switch(root, journal)
                    child = TrialProcess(root)
                    if not ready(root, child):
                        raise RuntimeError("新版启动失败。")
                except (OSError, ValueError, RuntimeError, BadZipFile, sqlite3.Error):
                    if child is not None:
                        child.stop()
                        child = None
                    if journal["phase"] in ("switching", "trial"):
                        rollback(root, journal)
                    else:
                        finish(root, journal, "not_applied")
                    Thread(target=notify_rollback, daemon=True).start()
                else:
                    journal["phase"] = "accepted"
                    write_state(marker(root), journal)
                    write_state(root / "data/web-version.json", {"version": journal["version"]})
                    finish(root, journal, "updated")
            else:
                raise ValueError("更新记录状态无效。")
        result = (child or TrialProcess(root)).wait()
        if not marker(root).exists() and not (root / "data/pending_restore.json").exists():
            return result


def main():
    import msvcrt
    root = Path(__file__).resolve().parents[1]
    with (root / "data/web-supervisor.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            from desktop import focus_existing
            return focus_existing(root / "data/runtime.lock")
        return supervise(root)


if __name__ == "__main__":
    raise SystemExit(main())
