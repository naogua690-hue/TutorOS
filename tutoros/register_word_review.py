"""Stage downloaded Word files for review, optionally holding the key until after blind work."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile

DEFAULT_ROOT = Path(__file__).resolve().parent.parent / ".tmp" / "reviewer-word"


def _review_id(review_id):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", review_id):
        raise ValueError("验收编号只能使用小写字母、数字和连字符。")


def _document_bytes(path):
    if path.suffix.lower() != ".docx" or not 0 < path.stat().st_size <= 30 * 1024 * 1024:
        raise ValueError("请提供有效的 DOCX。")
    with ZipFile(path) as package:
        if "word/document.xml" not in package.namelist():
            raise ValueError("验收文件缺少 Word 正文。")
    return path.read_bytes()


def register(root: Path, review_id: str, version: str, student: Path, teacher: Path | None = None) -> dict:
    _review_id(review_id)
    version = version.strip()
    if not 0 < len(version) <= 120:
        raise ValueError("请提供已下载的卷版号。")
    files = {"student": _document_bytes(student)}
    if teacher is not None:
        files["teacher"] = _document_bytes(teacher)
    manifest = {"version": version, **{role: hashlib.sha256(data).hexdigest() for role, data in files.items()}}
    if manifest["student"] == manifest.get("teacher"):
        raise ValueError("师生件必须分别登记。")
    root.mkdir(parents=True, exist_ok=True)
    review = root.resolve() / review_id
    review.mkdir()
    try:
        for role, data in files.items():
            (review / f"{role}.docx").write_bytes(data)
        (review / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    except OSError:
        for name in ("student.docx", "teacher.docx", "manifest.json"):
            (review / name).unlink(missing_ok=True)
        review.rmdir()
        raise
    return {"review_id": review_id, **manifest}


def reveal_teacher(root: Path, review_id: str, student_sha256: str, teacher: Path) -> dict:
    _review_id(review_id)
    review = root.resolve() / review_id
    if review.resolve() != review:
        raise ValueError("验收资料目录含重定向。")
    manifest_path = review / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (manifest["student"] != student_sha256
            or hashlib.sha256((review / "student.docx").read_bytes()).hexdigest() != student_sha256):
        raise ValueError("盲解记录与学生件版本不一致。")
    data = _document_bytes(teacher)
    digest = hashlib.sha256(data).hexdigest()
    if digest == student_sha256:
        raise ValueError("师生件必须分别登记。")
    destination = review / "teacher.docx"
    if "teacher" in manifest:
        if manifest["teacher"] != digest or hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise ValueError("本轮已登记其他教师件。")
        return {"review_id": review_id, **manifest}
    updated = {**manifest, "teacher": digest}
    with TemporaryDirectory(dir=review) as scratch:
        staged = Path(scratch)
        teacher_copy = staged / "teacher.docx"
        teacher_copy.write_bytes(data)
        try:
            os.link(teacher_copy, destination)
        except FileExistsError:
            if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
                raise ValueError("本轮已登记其他教师件。") from None
        pending = staged / "manifest.json"
        pending.write_text(json.dumps(updated, ensure_ascii=False), encoding="utf-8")
        pending.replace(manifest_path)
    return {"review_id": review_id, **updated}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review_id")
    parser.add_argument("version")
    parser.add_argument("student", type=Path)
    parser.add_argument("teacher", type=Path, nargs="?")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args()
    print(json.dumps(register(args.root, args.review_id, args.version, args.student, args.teacher), ensure_ascii=False))
