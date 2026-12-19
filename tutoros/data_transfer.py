"""Transfer only a consistent database and its teaching assets. Restore while the desktop is stopped."""
from contextlib import closing
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from tutoros.database import backup_database, verify_backup
from tutoros.portable_update import reserved, write_state
from tutoros.runtime_database import portable_directory

DATABASE = "data/tutoros.sqlite3"
MAX_BYTES = 2 * 1024**3
IMAGES = {".png", ".jpg", ".jpeg", ".webp"}


def digest(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def asset_path(name, directory, library):
    parts = name.split("/")
    if (len(parts) < 3 or parts[0] != "data" or any(p in ("", ".", "..") or not p.isprintable()
            or any(c in p for c in '\\:<>"|?*') or reserved(p) for p in parts)):
        raise ValueError("迁移包中的资产路径无效。")
    if parts[1] == "assets" and Path(parts[-1]).suffix.lower() in IMAGES:
        base, rest = directory / "assets", parts[2:]
    elif len(parts) == 3 and parts[1] == "exam_assets" and re.fullmatch("[0-9a-f]{64}", parts[2]):
        base, rest = directory / "exam_assets", parts[2:]
    elif len(parts) == 4 and parts[1:3] == ["library", "inbox"] and parts[3].lower().endswith(".pdf"):
        base, rest = library / "inbox", parts[3:]
    elif (len(parts) == 5 and parts[1:3] == ["library", "pages"] and re.fullmatch("[a-f0-9]{16}", parts[3])
          and re.fullmatch(r"p[0-9]+\.jpg", parts[4])):
        base, rest = library / "pages", parts[3:]
    else:
        raise ValueError("迁移包只接收业务库和教学图片、资料。")
    target = base.joinpath(*rest)
    if base.is_symlink() or base.is_junction() or target.resolve() != target.absolute():
        raise ValueError("教学资产目录含重定向路径。")
    return target


def export_data(database, library, output):
    with TemporaryDirectory(dir=output.parent) as temp:
        snapshot = Path(temp) / "archive.sqlite3"
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(snapshot)) as dst:
            src.backup(dst)
            materials = list(dst.execute("SELECT DISTINCT file_hash,file_name FROM materials"))
        files = {}
        for key, filename in materials:
            if not re.fullmatch("[0-9a-f]{64}", key or ""):
                continue
            if filename and Path(filename).name == filename and filename.lower().endswith(".pdf"):
                name = "data/library/inbox/" + filename
                file = asset_path(name, database.parent, library)
                if file.is_file() and digest(file) == key:
                    files[name] = file
            folder = library / "pages" / key[:16]
            for file in folder.glob("p*.jpg"):
                name = f"data/library/pages/{key[:16]}/{file.name}"
                files[name] = asset_path(name, database.parent, library)
        for file in (database.parent / "assets").rglob("*"):
            if file.is_file() and file.suffix.lower() in IMAGES:
                name = "data/" + file.relative_to(database.parent).as_posix()
                files[name] = asset_path(name, database.parent, library)
        for file in (database.parent / "exam_assets").glob("*"):
            if file.is_file() and re.fullmatch("[0-9a-f]{64}", file.name):
                name = "data/exam_assets/" + file.name
                path = asset_path(name, database.parent, library)
                if digest(path) != file.name:
                    raise ValueError("试卷资产内容与指纹不一致。")
                files[name] = path
        with ZipFile(output, "w", ZIP_DEFLATED) as archive:
            archive.write(snapshot, DATABASE)
            for name, path in files.items():
                archive.write(path, name)


def unpack(archive_path, staging):
    seen = set()
    size = 0
    try:
        with ZipFile(archive_path) as archive:
            for entry in archive.infolist():
                name = entry.filename
                size += entry.file_size
                if (name.casefold() in seen or len(seen) >= 30000 or size > MAX_BYTES or entry.is_dir()
                        or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)):
                    raise ValueError("迁移包内容重复、过大或含非普通文件。")
                seen.add(name.casefold())
                path = staging / "tutoros.sqlite3" if name == DATABASE else asset_path(name, staging, staging / "library")
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as src, path.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                if name.startswith("data/exam_assets/") and digest(path) != path.name:
                    raise ValueError("试卷资产内容与指纹不一致。")
    except (BadZipFile, RuntimeError, NotImplementedError, FileExistsError):
        raise ValueError("迁移 ZIP 无法读取。") from None
    if DATABASE not in seen or not (staging / "tutoros.sqlite3").is_file():
        raise ValueError("迁移包缺少 TutorOS 数据库。")
    try:
        return verify_backup(staging / "tutoros.sqlite3", staging)
    except sqlite3.DatabaseError:
        raise ValueError("迁移包中的数据库损坏，无法恢复。") from None


def restore(database, library, archive):
    with TemporaryDirectory(prefix="restore-teaching-", dir=database.parent) as temp:
        staging = Path(temp)
        info = unpack(archive, staging)
        incoming = staging / "tutoros.sqlite3"
        # Keep the source job history while preventing imported tasks from running twice.
        with closing(sqlite3.connect(incoming)) as db, db:
            if info["version"] >= 8:
                db.execute("""UPDATE jobs SET error='迁移时任务仍为 ' || status || '，请核对后重新发起。',
                              status='failed',finished_at=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
                              WHERE status IN ('queued','running')""")
                db.execute("DELETE FROM worker_state")
        targets = []
        for file in staging.rglob("*"):
            if not file.is_file() or file == incoming:
                continue
            dest = asset_path("data/" + file.relative_to(staging).as_posix(), database.parent, library)
            if dest.is_file():
                if digest(dest) != digest(file):
                    raise ValueError("同名教学资产内容不同，请在空白便携包中恢复以保留两份原件。")
            else:
                targets.append((file, dest))
        if database.is_file():
            backup_database(database, prefix="before-restore")
        for file, dest in targets:
            dest.parent.mkdir(parents=True, exist_ok=True)
            file.replace(dest)
        journal = database.parent / (database.name + ".progress")
        if journal.is_dir():
            history = database.parent / "backups"
            history.mkdir(exist_ok=True)
            journal.rename(history / ("before-restore-events-" + uuid4().hex))
        # SQLite backup commits the entire database, including embedded picture blobs, in one transaction.
        with closing(sqlite3.connect(incoming.as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(database)) as dst:
            src.backup(dst)
        return info


def restore_pending(root):
    from tutoros.runtime_database import workspace_library

    path = root / "data/pending_restore.json"
    pending = json.loads(path.read_bytes())
    token = pending.get("token", "")
    if not re.fullmatch("[0-9a-f]{32}", token):
        raise ValueError("恢复凭据无效。")
    archive = root / "data" / ("restore-" + token + ".zip")
    try:
        if digest(archive) != pending["sha256"]:
            raise ValueError("迁移包在确认后已变化。")
        database = root / "data/tutoros.sqlite3"
        restore(database, workspace_library(database, portable=root), archive)
    except (ValueError, OSError, sqlite3.Error) as exc:
        write_state(root / "data/last-restore.json", {"restored": False, "message": str(exc)})
    else:
        write_state(root / "data/last-restore.json", {"restored": True})
        archive.unlink(missing_ok=True)
    path.unlink(missing_ok=True)


if __name__ == "__main__":
    root = portable_directory()
    if not root or os.environ.get("TUTOROS_UPDATE_SUPERVISED") != "1":
        raise SystemExit("请从 v3 便携启动器恢复。")
    restore_pending(root)
