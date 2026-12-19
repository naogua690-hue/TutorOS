"""A separate, explicitly enabled listener exposes only the phone notepad."""
from io import BytesIO
from ipaddress import IPv4Address
from pathlib import Path
import secrets
import socket
from threading import Lock, Thread
from time import monotonic, sleep

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
import qrcode
import uvicorn

from tutoros.api.feedback import Note
from tutoros.api.workspace import DataChanges, Local
from tutoros.parent_feedback import capture_parent_feedback
from tutoros.runtime_database import WORKTREE
from tutoros.students import list_students
from tutoros.subjects import list_subjects, students_for_subject

router = APIRouter(prefix="/system/mobile", tags=["system"])


class Pin(BaseModel):
    pin: str = Field(pattern=r"^[0-9]{4}$")


def lan_addresses():
    ips = {info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    return sorted(ip for ip in ips if IPv4Address(ip).is_private and not IPv4Address(ip).is_loopback
                  and not IPv4Address(ip).is_link_local)


class PhoneSession:
    def __init__(self):
        self.lock = Lock()
        self.pin = f"{secrets.randbelow(10000):04d}"
        self.expires = monotonic() + 600
        self.attempts = 0
        self.tokens = {}
        self.closed = False

    def unlock(self, code):
        with self.lock:
            if self.closed or monotonic() >= self.expires or self.attempts >= 5:
                raise HTTPException(403, "PIN 已失效，请在电脑上重新开启。")
            if not secrets.compare_digest(self.pin, code):
                self.attempts += 1
                raise HTTPException(401, "PIN 不正确。")
            token = secrets.token_urlsafe(32)
            self.tokens[token] = monotonic() + 1800
            return token

    def authorize(self, authorization: str = Header(default="")):
        scheme, _, token = authorization.partition(" ")
        with self.lock:
            if self.closed or scheme != "Bearer" or monotonic() >= self.tokens.get(token, 0):
                raise HTTPException(401, "连接已过期，请重新输入 PIN。")

    def revoke(self):
        with self.lock:
            self.closed = True
            self.tokens.clear()


def phone_app(database, session, host, changes=None):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    auth = [Depends(session.authorize)]
    changes = changes if changes is not None else DataChanges()

    @app.middleware("http")
    async def same_origin(request, call_next):
        origin = request.headers.get("origin")
        actual = request.headers.get("host")
        if actual != host or (origin and origin != "http://" + host):
            return JSONResponse({"detail": "请使用电脑显示的扫码地址。"}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.get("/", response_class=HTMLResponse)
    def page():
        return Path(__file__).with_name("phone.html").read_text(encoding="utf-8")

    @app.get("/phone.js")
    def phone_script():
        return FileResponse(WORKTREE / "web/dist/phone.js", media_type="text/javascript")

    @app.get("/favicon.ico")
    def favicon():
        return FileResponse(WORKTREE / "assets/tutoros.ico")

    @app.post("/login")
    def login(body: Pin):
        return {"token": session.unlock(body.pin)}

    @app.get("/directory", dependencies=auth)
    def directory():
        students = list_students(database)
        return [{"id": subject["id"], "name": subject["name"], "students": [
            {"id": row["id"], "name": row["name"]} for row in students_for_subject(database, students, subject["id"])
        ]} for subject in list_subjects(database)]

    @app.post("/notes", dependencies=auth)
    def note(body: Note):
        with changes.admit() as allowed:
            if not allowed:
                raise HTTPException(409, "电脑正在恢复数据，请稍后重试。")
            try:
                report, warning = capture_parent_feedback(database, **body.model_dump(exclude={"session_id"}))
            except (ValueError, LookupError) as exc:
                raise HTTPException(422, str(exc)) from exc
        return {"text": report.get("final") or report["draft"], "warning": warning}

    return app


class MobileListener:
    def __init__(self, database, changes=None):
        self.database = database
        self.changes = changes
        self.lock = Lock()
        self.session = self.server = self.thread = None
        self.url = None

    def start(self, address):
        with self.lock:
            if self.session:
                return self.info()
            session = PhoneSession()
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.bind((address, 0))
                host = f"{address}:{sock.getsockname()[1]}"
                server = uvicorn.Server(uvicorn.Config(phone_app(self.database, session, host, self.changes),
                                        access_log=False, proxy_headers=False, log_level="warning",
                                        timeout_graceful_shutdown=2))
                thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
                thread.start()
                deadline = monotonic() + 4
                while thread.is_alive() and not server.started and monotonic() < deadline:
                    sleep(.02)
                if not server.started:
                    server.should_exit = True
                    raise ValueError("手机服务启动失败，请核对本机网络地址。")
            except BaseException:
                session.revoke()
                sock.close()
                raise
            self.session, self.server, self.thread, self.url = session, server, thread, "http://" + host
            return self.info()

    def info(self):
        return {"enabled": bool(self.session), "url": self.url,
                "pin": self.session.pin if self.session else None}

    def stop(self):
        with self.lock:
            if self.session:
                self.session.revoke()
                self.server.should_exit = True
                self.thread.join(timeout=4)
                self.session = self.server = self.thread = self.url = None


class Enable(BaseModel):
    address: str | None = None


@router.get("")
def state(ws: Local, request: Request):
    return {**request.app.state.mobile.info(), "addresses": lan_addresses()}


@router.post("")
def enable(body: Enable, ws: Local, request: Request):
    addresses = lan_addresses()
    address = body.address or next(iter(addresses), None)
    if address not in addresses:
        raise ValueError("请先连接 Wi-Fi，并选择本机的局域网地址。")
    return request.app.state.mobile.start(address)


@router.delete("")
def disable(ws: Local, request: Request):
    request.app.state.mobile.stop()
    return {"enabled": False}


@router.get("/qr")
def qr(ws: Local, request: Request):
    url = request.app.state.mobile.url
    if not url:
        raise HTTPException(409, "请先开启手机连入。")
    image = BytesIO()
    qrcode.make(url).save(image, format="PNG")
    return Response(image.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})
