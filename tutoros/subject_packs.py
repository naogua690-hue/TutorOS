"""Read and install versioned, data-only subject packs."""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from lzma import LZMAError
from pathlib import PurePosixPath
import re
import stat
import unicodedata
from zipfile import BadZipFile, ZipFile
from zlib import error as DeflateError

from tutoros.database import connection
from tutoros.subjects import ENGLISH, ENGLISH_PACK, MATH, enroll_matching_profiles, ensure_subject, require_subject, subject_key


MAX_PACK_BYTES = 24 * 1024 * 1024
MAX_MEMBERS = 500
PACK_ID = re.compile(r"[a-z][a-z0-9-]{1,63}\Z")
VERSION = re.compile(r"[0-9][a-zA-Z0-9.+-]{0,39}\Z")
CARD_ID = re.compile(r"[A-Z]{1,3}[0-9]{2,4}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
FILE_TYPES = {".json", ".md", ".txt", ".png", ".jpg", ".jpeg"}
STAGES = {"draft", "verify", "swap", "session", "export"}


@dataclass(frozen=True)
class Pack:
    manifest: dict
    digest: str
    archive: bytes | None

    def read(self, path):
        if self.archive is None or path not in self.manifest["files"]:
            raise ValueError("学科包没有该资源。")
        with ZipFile(BytesIO(self.archive)) as bundle:
            body = bundle.read(path)
        if sha256(body).hexdigest() != self.manifest["files"][path]:
            raise ValueError("学科包资源与清单哈希不一致。")
        return body

    def section(self, key, fallback):
        value = self.manifest.get(key, fallback)
        return _json(self.read(value)) if isinstance(value, str) else value


def _json(body):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("JSON 含重复字段。")
            result[key] = value
        return result

    try:
        return json.loads(body, object_pairs_hook=unique, parse_constant=lambda value: int(value))
    except (ValueError, RecursionError) as exc:
        raise ValueError("学科包 JSON 无效。") from exc


def _path(value):
    if (not isinstance(value, str) or not value
            or any(char in value for char in "\\:\x00?#") or not value.isprintable()
            or any(part in {"", ".", ".."} or part.endswith((" ", ".")) for part in value.split("/"))):
        raise ValueError("学科包路径必须是包内相对路径。")
    return value


def _valid_names(items):
    names = set()
    for entry in items:
        path = _path(entry.filename.rstrip("/") if entry.is_dir() else entry.filename)
        key = unicodedata.normalize("NFC", path).casefold()
        mode = stat.S_IFMT(entry.external_attr >> 16)
        if key in names or mode not in {0, stat.S_IFREG, stat.S_IFDIR} or entry.flag_bits & 1:
            raise ValueError("学科包包含重复、链接或加密文件。")
        names.add(key)


def _references(value, files, assets):
    if isinstance(value, list):
        for item in value:
            _references(item, files, assets)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in {"path", "src", "image_path", "figure_path"}:
                if _path(item) not in files:
                    raise ValueError("学科包引用了未登记的文件。")
            if key in {"url", "href", "external_url"}:
                raise ValueError("学科包不能从外部地址读取资源。")
            if key == "asset_id" and (not isinstance(item, str) or item not in assets):
                raise ValueError("学科包引用了未知的图形资产。")
            _references(item, files, assets)


def validate_pack(data):
    if not isinstance(data, bytes) or len(data) > MAX_PACK_BYTES:
        raise ValueError("学科包大小不能超过 24 MB。")
    try:
        with ZipFile(BytesIO(data)) as bundle:
            entries = bundle.infolist()
            if len(entries) > MAX_MEMBERS or sum(entry.file_size for entry in entries) > MAX_PACK_BYTES:
                raise ValueError("学科包解包体量超限。")
            _valid_names(entries)
            names = {entry.filename for entry in entries if not entry.is_dir()}
            if "manifest.json" not in names:
                from tutoros.math_pack import LEGACY_ROOT, normalize_math_pack

                if LEGACY_ROOT + "manifest.json" in names:
                    return validate_pack(normalize_math_pack(bundle, names, sha256(data).hexdigest()))
                raise ValueError("学科包根目录缺少 manifest.json。")
            raw = bundle.read("manifest.json")
            manifest = _json(raw)
            if not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
                raise ValueError("学科包清单版本不受支持。")
            for key, rule in (("id", PACK_ID), ("subject_id", PACK_ID), ("version", VERSION)):
                if not isinstance(manifest.get(key), str) or not rule.fullmatch(manifest[key]):
                    raise ValueError(f"学科包清单字段 {key} 无效。")
            if (manifest["id"], manifest["version"]) == ENGLISH_PACK:
                raise ValueError("此编号与版本保留给内置英语包。")
            if not isinstance(manifest.get("subject_name"), str) or not manifest["subject_name"].strip():
                raise ValueError("学科包清单缺少学科名称。")
            reserved = subject_key(manifest["subject_name"])
            if (reserved in (ENGLISH, MATH) or manifest["subject_id"] in (ENGLISH, MATH)) and reserved != manifest["subject_id"]:
                raise ValueError("内置学科的名称和编号须一致。")
            files = manifest.get("files")
            if not isinstance(files, dict) or set(files) != names - {"manifest.json"}:
                raise ValueError("学科包文件与清单不一致。")
            parsed = {}
            for path, digest in files.items():
                suffix = PurePosixPath(_path(path)).suffix.lower()
                if suffix not in FILE_TYPES or not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                    raise ValueError("学科包只支持登记了 SHA-256 的数据文件。")
                body = bundle.read(path)
                if sha256(body).hexdigest() != digest:
                    raise ValueError(f"学科包文件哈希不匹配：{path}")
                if suffix == ".json":
                    parsed[path] = _json(body)
    except (BadZipFile, OSError, NotImplementedError, RuntimeError, EOFError, DeflateError, LZMAError) as exc:
        raise ValueError("无法读取学科包 ZIP。") from exc
    cards, routes, assets = (manifest.get(key, {}) for key in ("cards", "routes", "assets"))
    if not all(isinstance(value, dict) for value in (cards, routes, assets)):
        raise ValueError("学科包的卡片、路由或资产索引无效。")
    for asset in assets.values():
        if not isinstance(asset, dict) or PurePosixPath(_path(asset.get("path"))).suffix.lower() not in {".png", ".jpg", ".jpeg"}:
            raise ValueError("学科包配图须为登记的 PNG 或 JPEG。")
    for ident, path in cards.items():
        if not CARD_ID.fullmatch(ident) or _path(path) not in parsed or not isinstance(parsed[path], dict) or parsed[path].get("id") != ident:
            raise ValueError("学科包方法卡编号与清单不匹配。")
    for stage, mapping in routes.items():
        if stage not in STAGES or not isinstance(mapping, dict) or any(
            not isinstance(ids, list) or len(ids) > 3 or not all(isinstance(c, str) and c in cards for c in ids)
            for ids in mapping.values()
        ):
            raise ValueError("学科包选卡路由引用不存在的卡片或超过三张。")
    for key in ("catalog", "assessments"):
        value = manifest.get(key, {})
        if isinstance(value, str):
            value = parsed.get(_path(value))
        if not isinstance(value, dict):
            raise ValueError("学科包教材或卷型索引无效。")
        if key == "catalog":
            modules = value.get("modules", [])
            if not isinstance(modules, list) or any(
                not _catalog_entry(module) or not isinstance(module.get("points", []), list)
                or any(not _catalog_entry(point) for point in module.get("points", [])) for module in modules
            ):
                raise ValueError("学科包知识树必须包含模块和知识点的编号、名称。")
        elif any(not isinstance(preset, dict) or not isinstance(preset.get("aliases", []), list)
                 or not all(isinstance(alias, str) for alias in preset.get("aliases", [])) for preset in value.values()):
            raise ValueError("学科包卷型条目必须是结构化对象。")
    try:
        for value in [manifest, *parsed.values()]:
            _references(value, files, assets)
    except RecursionError as exc:
        raise ValueError("学科包引用层级过深。") from exc
    return Pack(manifest, sha256(raw).hexdigest(), data)


def _catalog_entry(value):
    return isinstance(value, dict) and all(isinstance(value.get(key), str) and value[key].strip()
                                          for key in ("id", "name"))


def import_pack(db_path, data, *, activate=True, previous=None, initial_cards=()):
    subject, created, _ = install_pack_with_cards(db_path, data, activate=activate, previous=previous,
                                                 initial_cards=initial_cards)
    return subject, created


def install_pack_with_cards(db_path, data, *, activate=True, previous=None, initial_cards=()):
    pack = validate_pack(data)
    manifest = pack.manifest
    subject, ident, version = (manifest[key] for key in ("subject_id", "id", "version"))
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_subject(conn, manifest["subject_name"], subject_id=subject, enable_english=False)
        if previous is not None:
            current = conn.execute("SELECT pack_id,pack_version FROM subjects WHERE id=?", (subject,)).fetchone()
            if list(current) != previous:
                from tutoros.teaching import RecordConflictError
                raise RecordConflictError("学科包已更新，请刷新后再保存。")
        enroll_matching_profiles(conn, subject, manifest["subject_name"].strip())
        old = conn.execute("SELECT manifest_sha256,subject_id,retired FROM subject_packs WHERE id=? AND version=?",
                           (ident, version)).fetchone()
        if old:
            if (old["manifest_sha256"], old["subject_id"]) != (pack.digest, subject):
                raise ValueError("学科包同版本的内容发生变化，请使用新的版本号。")
        else:
            conn.execute("""INSERT INTO subject_packs(id,version,subject_id,manifest_sha256,manifest,archive)
                            VALUES (?,?,?,?,?,?)""",
                         (ident, version, subject, pack.digest, json.dumps(manifest, ensure_ascii=False), pack.archive))
        if old and old["retired"]:
            conn.execute("UPDATE subject_packs SET retired=0 WHERE id=? AND version=?", (ident, version))
        if activate and (not old or old["retired"] or initial_cards or previous is not None):
            conn.execute("UPDATE subjects SET pack_id=?,pack_version=? WHERE id=?", (ident, version, subject))
        added_cards = 0
        if initial_cards:
            from tutoros.knowledge import insert_card
            from tutoros.students import timestamp
            now = timestamp()
            for module_id, body in initial_cards:
                added_cards += insert_card(conn, module_id, json.dumps(body, ensure_ascii=False), "draft", "ai_draft", "", now)
    return subject, old is None, added_cards


def installed_packs(db_path):
    with connection(db_path) as conn:
        return [dict(row) for row in conn.execute("""
            SELECT p.id,p.version,p.subject_id,s.name,
                   (p.id=s.pack_id AND p.version=s.pack_version) AS active
            FROM subject_packs p JOIN subjects s ON s.id=p.subject_id
            WHERE p.retired=0
            ORDER BY s.name,active DESC,p.version DESC
        """)]


def activate_pack(db_path, subject, ident, version):
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE subject_packs SET retired=0 WHERE subject_id=? AND id=? AND version=?", (subject,ident,version))
        changed = conn.execute("""UPDATE subjects SET pack_id=?,pack_version=? WHERE id=? AND EXISTS (
            SELECT 1 FROM subject_packs WHERE subject_id=? AND id=? AND version=?
        )""", (ident, version, subject, subject, ident, version)).rowcount
    if not changed:
        raise ValueError("找不到此学科包版本。")


def retire_pack(db_path, subject, ident, version):
    with connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("UPDATE subject_packs SET retired=1 WHERE subject_id=? AND id=? AND version=?",
                            (subject, ident, version)).rowcount:
            raise ValueError("找不到此学科包版本。")
        conn.execute("UPDATE subjects SET pack_id=NULL,pack_version=NULL WHERE id=? AND pack_id=? AND pack_version=?",
                     (subject, ident, version))


OFFICIAL = {ENGLISH: "温州初中英语 v1.8", MATH: "温州浙教版初中数学 v1.0"}


def enable_official(db_path, subject):
    from pathlib import Path
    from tutoros.subjects import add_subject

    if subject == ENGLISH:
        add_subject(db_path, "英语")
        activate_pack(db_path, ENGLISH, *ENGLISH_PACK)
        return ENGLISH
    if subject == MATH:
        path = Path(__file__).parent / "resources" / "math" / "wenzhou-v1.0.zip"
        pack = validate_pack(path.read_bytes())
        import_pack(db_path, pack.archive)
        activate_pack(db_path, MATH, pack.manifest["id"], pack.manifest["version"])
        return MATH
    raise ValueError("该学科没有官方精选包。")


def active_pack(db_path, subject_id, *, reference=None, allow_unregistered=False):
    if reference is not None and (not isinstance(reference, (list, tuple)) or len(reference) != 3
                                  or not all(isinstance(value, str) for value in reference)):
        raise ValueError("学科包版本引用无效。")
    with connection(db_path) as conn:
        if allow_unregistered and reference is None:
            subject = conn.execute("SELECT * FROM subjects WHERE id=?", (subject_id,)).fetchone()
            if subject is None:
                return None
        else:
            subject = require_subject(conn, subject_id)
        pair = (subject["pack_id"], subject["pack_version"]) if reference is None else tuple(reference[:2])
        if pair[0] is None:
            return None
        row = conn.execute("""SELECT manifest_sha256,manifest,archive FROM subject_packs
                              WHERE subject_id=? AND id=? AND version=?""", (subject_id, *pair)).fetchone()
    if row is None or (reference is not None and row["manifest_sha256"] != reference[2]):
        raise ValueError("找不到该任务原先使用的学科包版本。")
    return Pack(json.loads(row["manifest"]), row["manifest_sha256"], row["archive"])
