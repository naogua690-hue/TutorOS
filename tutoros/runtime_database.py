"""Keep developer databases isolated and bind portable builds to their own data."""
import json
import os
from pathlib import Path


WORKTREE = Path(__file__).resolve().parents[1]


def portable_directory():
    root = WORKTREE.parent
    if (WORKTREE.name == "app" and (root / "release_preset.json").is_file()
            and (root / "runtime" / "pythonw.exe").is_file()):
        return root
    return None


def workspace_library(database, *, portable=None):
    """Keep uploaded material with the selected workspace, including portable restores."""
    library = Path(database).parent / "library"
    root = portable or portable_directory()
    if root is not None:
        legacy = root / "app" / "library"
        if not library.exists() and legacy.is_dir():
            return legacy
    return library


def release_preset():
    root = portable_directory()
    if root is None:
        return "blank"
    preset = json.loads((root / "release_preset.json").read_text(encoding="utf-8")).get("preset")
    if preset not in {"blank", "math", "english"}:
        raise RuntimeError("发行包的学科预设不受支持。")
    return preset


def sandbox_mode():
    if os.environ.get("TUTOROS_SANDBOX") == "1":
        return True
    root = portable_directory() or WORKTREE
    try:
        config = json.loads((root / "release_preset.json").read_bytes())
        return isinstance(config, dict) and config.get("sandbox") is True
    except (OSError, ValueError):
        return False


def isolated_database(value=None):
    configured = value if value is not None else os.environ.get("TUTOROS_DB_PATH")
    if not configured:
        raise RuntimeError("请设置 TUTOROS_DB_PATH，应用与后台必须使用同一个工作树外的临时数据库。")
    path = Path(configured)
    if not path.is_absolute():
        raise RuntimeError("TUTOROS_DB_PATH 必须是工作树外的绝对路径。")
    path = path.resolve()
    portable = portable_directory()
    if portable is not None:
        if path != portable / "data" / "tutoros.sqlite3":
            raise RuntimeError("便携版只打开自身 data 目录中的数据库。")
    else:
        roots = [WORKTREE, *WORKTREE.parents]
        pointer = WORKTREE / ".git"
        if pointer.is_file():
            _, sep, gitdir = pointer.read_text(encoding="utf-8").strip().partition("gitdir: ")
            if sep:
                gitdir = (WORKTREE / gitdir).resolve()
                common = gitdir / "commondir"
                if common.is_file():
                    roots.append((gitdir / common.read_text(encoding="utf-8").strip()).resolve().parent)
        if path.is_relative_to(WORKTREE) or any(path.is_relative_to(root / "data") for root in roots):
            raise RuntimeError("请使用工作树外的独立临时数据库，正式数据目录不可用于通用版开发。")
    if path.is_file():
        # A differently named hard link can still point back into the teaching database.
        if path.stat().st_nlink > 1:
            raise RuntimeError("请使用临时数据库副本。数据库路径不能是硬链接。")
    return path
