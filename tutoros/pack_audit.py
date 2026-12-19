"""Private local pack call journal. Run python -m tutoros.pack_audit DATABASE JOB on the teacher computer."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
from hashlib import sha256
import base64
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from tutoros.job_progress import current_job_id, check_cancelled
from tutoros.llm import LLMError, LLMReply

_wire = ContextVar("pack_response_capture", default=None)
_direct_job = ContextVar("pack_direct_job", default=None)
_last_call = ContextVar("pack_last_call", default=None)


def pack_operation(function):
    @wraps(function)
    def run(*args, **kwargs):
        if _direct_job.get():
            return function(*args, **kwargs)
        token = _direct_job.set(str(current_job_id() or "direct-"+uuid4().hex))
        call_token = _last_call.set(None)
        try:
            return function(*args, **kwargs)
        except Exception as exc:
            last = _last_call.get()
            if last and last.ident:
                last.reason({"operation":function.__name__,"error":str(exc)})
            raise
        finally:
            _last_call.reset(call_token)
            _direct_job.reset(token)
    return run


def capture_http(body):
    callback = _wire.get()
    if callback is not None:
        callback(body)


def capture_http_error(error):
    if _wire.get() is not None and error.fp is not None:
        capture_http(error.read())


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class CallUncertain(LLMError):
    """The original request was reserved and has no reusable completed reply."""


def directory(db):
    from tutoros.runtime_database import portable_directory

    state = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_STATE_HOME")
    root = Path(state) if state else Path.home()/".local"/"state"
    database = Path(db).resolve()
    ident = digest(os.path.normcase(str(database)))
    legacy = root / "TutorOS" / "private-pack-receipts" / ident
    if (portable := portable_directory()) is not None and database.parent == portable / "data":
        local = database.parent / "private-pack-receipts"
        return legacy if not (local / "calls.sqlite3").is_file() and (legacy / "calls.sqlite3").is_file() else local
    return legacy


@contextmanager
def journal(db):
    path = directory(db)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path / "calls.sqlite3", timeout=15)) as conn, conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS calls(id TEXT PRIMARY KEY, job TEXT, unit TEXT,
                     purpose TEXT, cache TEXT UNIQUE, phase TEXT, targets TEXT, payload BLOB)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS failure_log(
                     call_id TEXT NOT NULL, recorded_at TEXT NOT NULL, payload BLOB NOT NULL)""")
        yield conn


def encode(data):
    payload = json.dumps(data, ensure_ascii=True).encode()
    if os.name == "nt":
        from tutoros.local_api import _protect
        return _protect(payload)
    return payload


def unpack(data):
    if os.name == "nt":
        from tutoros.local_api import _protect
        data = _protect(data, decrypt=True)
    return json.loads(data)


class Pairs(list):
    pass


def key_inventory(text):
    """Preserve repeated keys and paths. For damaged JSON report only lexical key tokens."""
    if text is None:
        return {"scope": "no_response", "keys": []}
    decoder = json.JSONDecoder(object_pairs_hook=Pairs)
    start = re.search(r"[{\[]", text)
    try:
        if start is None:
            raise ValueError
        parsed, _ = decoder.raw_decode(text, start.start())
    except ValueError:
        keys = []
        for match in re.finditer(r'"(?:\\.|[^"\\])*"', text):
            if text[match.end():].lstrip().startswith(":"):
                try:
                    keys.append(json.loads(match[0]))
                except ValueError:
                    pass
        return {"scope": "recoverable_key_tokens_only", "keys": keys}
    keys = []
    def visit(value, path):
        if isinstance(value, Pairs):
            keys.append({"path": path, "keys": [key for key, _ in value]})
            for key, child in value:
                visit(child, [*path, key])
        elif isinstance(value, list):
            for i, child in enumerate(value):
                visit(child, [*path, i])
    visit(parsed, [])
    return {"scope": "decoded_object_paths", "keys": keys}


class PackCall:
    def __init__(self, db, client, unit, *, phase="", targets=(), unit_info=None):
        self.db, self.client, self.unit = db, client, unit
        self.phase, self.targets = phase, list(targets)
        self.ident = None
        self.payload = {}
        self.job = str(current_job_id() or _direct_job.get() or "direct")
        self.unit_info = unit_info
        self.secret = getattr(getattr(client, "settings", None), "api_key", None)

    def __getattr__(self, name):
        return getattr(self.client, name)

    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        if exc is not None:
            self.reason(str(exc))

    def clean(self, text):
        if isinstance(self.secret, str) and self.secret:
            return text.replace(self.secret, "[凭据已移除]")
        return text

    def save(self, **fields):
        self.payload.update(fields)
        blob = encode(self.payload)
        with journal(self.db) as conn:
            conn.execute("UPDATE calls SET payload=? WHERE id=?", (blob, self.ident))
            if "reasons" in fields:
                conn.execute("INSERT INTO failure_log VALUES(?,?,?)",
                             (self.ident,datetime.now(timezone.utc).isoformat(),blob))

    def reason(self, details):
        if self.ident:
            text = self.clean(json.dumps(details, ensure_ascii=False, default=str))
            self.save(reasons=[*self.payload.get("reasons", []), text])

    def wire(self, data):
        if isinstance(self.secret, str) and self.secret:
            data = data.replace(self.secret.encode(), "[凭据已移除]".encode())
        self.save(http_body_base64=base64.b64encode(data).decode("ascii"),
                  http_keys=key_inventory(data.decode("utf-8",errors="replace")), status="http_received",
                  response_state="http_body_only")
        try:
            choice=json.loads(data)["choices"][0]
            content=choice["message"]["content"]
            if isinstance(content,str):
                content=self.clean(content)
                self.save(response=content,finish_reason=choice.get("finish_reason") or "",keys=key_inventory(content),
                          response_state="model_content_received")
        except (KeyError,IndexError,ValueError,TypeError):
            pass

    def chat(self, messages, *, purpose, **kwargs):
        check_cancelled()
        _last_call.set(self)
        cache = (digest([self.unit,self.phase,self.targets]) if self.phase else
                 digest([self.unit,purpose,messages,kwargs]))
        self.ident = uuid4().hex
        self.payload = dict(time=datetime.now(timezone.utc).isoformat(), location=self.unit_info,response=None,
                            response_state="not_received",status="reserved", keys=key_inventory(None), reasons=[])
        previous = None
        with journal(self.db) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if cache:
                previous = conn.execute("SELECT id,payload FROM calls WHERE cache=?", (cache,)).fetchone()
            if previous:
                self.payload = unpack(previous[1])
                self.payload["replay_of"] = previous[0]
            conn.execute("INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)",
                         (self.ident,self.job,self.unit,purpose,None if previous else cache,
                          self.phase,json.dumps(self.targets),encode(self.payload)))
        if previous:
            if self.payload.get("response") is None or self.payload.get("status") != "received":
                raise CallUncertain("已有调用留痕且没有可重放的响应，已停止再次付费。")
            return LLMReply(self.payload["response"], self.payload["finish_reason"], 0, 0)
        token = _wire.set(self.wire)
        try:
            reply = self.client.chat(messages,purpose=purpose,**kwargs)
            raw = self.clean(reply.content)
            self.save(response=raw, finish_reason=reply.finish_reason, keys=key_inventory(raw), status="received",
                      response_state="model_content_received")
            return reply
        except Exception as exc:
            self.reason(str(exc))
            self.save(status="request_failed")
            raise
        finally:
            _wire.reset(token)

    def covered(self, phase="repair"):
        with journal(self.db) as conn:
            rows = conn.execute("SELECT targets FROM calls WHERE unit=? AND phase=? AND cache IS NOT NULL",
                                (self.unit,phase))
            return any(set(self.targets) < set(json.loads(row[0])) for row in rows)

    def attempted_repair(self):
        with journal(self.db) as conn:
            return bool(conn.execute("SELECT 1 FROM calls WHERE cache=?", (digest([self.unit,"repair",self.targets]),)).fetchone())


def read_private(db, job=None, *, log=False):
    path = directory(db)/"calls.sqlite3"
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as conn:
        if job is None:
            return [row[0] for row in conn.execute("SELECT DISTINCT job FROM calls ORDER BY rowid DESC")]
        if log:
            return [dict(call_id=i,recorded_at=t,**unpack(b)) for i,t,b in conn.execute(
                "SELECT l.call_id,l.recorded_at,l.payload FROM failure_log l JOIN calls c ON l.call_id=c.id "
                "WHERE c.job=? ORDER BY l.rowid",(str(job),))]
        rows = conn.execute("SELECT id,unit,purpose,phase,targets,payload FROM calls WHERE job=? ORDER BY rowid",(str(job),))
        return [dict(call_id=i, unit=u, purpose=p, phase=h, targets=json.loads(t), **unpack(b)) for i,u,p,h,t,b in rows]


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="仅限本机教师查看建包调用原文")
    parser.add_argument("database")
    parser.add_argument("job",nargs="?")
    parser.add_argument("--log",action="store_true")
    args = parser.parse_args()
    print(json.dumps(read_private(args.database,args.job,log=args.log),ensure_ascii=False,indent=2))
