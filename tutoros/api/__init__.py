"""Local TutorOS v3 HTTP entry point. Importing the module never opens a database."""
from contextlib import asynccontextmanager
from pathlib import Path

from backend.core.jobs import router as jobs_router
from tutoros.api.paper_preferences import router as paper_router
from backend.app.services.paper_store import migrate as migrate_paper_engine
from backend.app.services.dedup_service import BankIndexes
from tutoros import __version__
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from tutoros.ai_task import AITaskError
from tutoros.database import initialize_database
from tutoros.llm import LLMError
from tutoros.parent_feedback import QuickFeedbackPending
from tutoros.runtime_database import WORKTREE, isolated_database, sandbox_mode
from tutoros.students import StudentConflictError, StudentNotFoundError
from tutoros.teaching import RecordConflictError
from . import catalog, cloud, demo, events, feedback, mobile, prep, students, system, transfer, updates
from . import teacher, teaching_tools, coursework, bank_tools, classroom_tools
from .workspace import DATA_CHANGES, Workspace


def create_app(database=None, *, dist=None):
    ws = Workspace(isolated_database(database))

    @asynccontextmanager
    async def lifespan(app):
        initialize_database(ws.database)
        migrate_paper_engine(ws.database)
        app.state.paper_indexes = BankIndexes(ws.database)
        from tutoros.runtime_database import release_preset
        preset = release_preset()
        if not sandbox_mode() and preset in {"english", "math"}:
            from tutoros import subjects, subject_packs
            if not subjects.list_subjects(ws.database):
                subject_packs.enable_official(ws.database, preset)
        system.daily_snapshot(ws.database)
        app.state.demo = demo.Demo()
        app.state.mobile = mobile.MobileListener(ws.database, ws.changes)
        from threading import Thread
        from tutoros.runtime_database import portable_directory
        if portable_directory() is not None:
            def check_release():
                try:
                    app.state.latest_version = cloud.release(ws).version
                except (ValueError, cloud.HTTPException):
                    pass
            Thread(target=check_release, daemon=True).start()
        try:
            async with jobs_router.job_service(app, ws.database):
                yield
        finally:
            app.state.mobile.stop()
            app.state.demo.close()

    app = FastAPI(title="TutorOS 本地服务", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url="/api/v1/openapi.json")
    from backend.exam_engine.router import router as exam_engine_router
    from .preview_tasks import install as install_preview_tasks
    install_preview_tasks(app)
    from .pdf_export import router as pdf_export_router
    app.include_router(exam_engine_router)
    app.include_router(paper_router)
    app.include_router(pdf_export_router)
    jobs_router.install(app)
    from . import writing
    writing.install(app, ws.database)
    app.state.workspace = ws
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        origin = request.headers.get("origin")
        host = request.headers.get("host", "")
        if ((origin and origin != f"http://{host}") or request.headers.get("sec-fetch-site") == "cross-site"):
            return JSONResponse({"detail": "请从本机 TutorOS 窗口访问。"}, 403)
        path = request.url.path.rstrip("/")
        if (request.method in ("GET", "HEAD", "OPTIONS")
                or (path == "/api/v1/system/sandbox/reset" and not sandbox_mode())):
            return await call_next(request)
        with ws.changes.admit(path in DATA_CHANGES) as allowed:
            if not allowed:
                return JSONResponse({"detail": "请等当前数据操作结束后重试。"}, 409)
            return await call_next(request)

    async def domain_error(request, exc):
        if isinstance(exc, (StudentConflictError, RecordConflictError, QuickFeedbackPending)):
            code = 409
        elif isinstance(exc, StudentNotFoundError):
            code = 404
        elif isinstance(exc, (LLMError, AITaskError)):
            code = 502
        else:
            code = 422
        return JSONResponse({"detail": str(exc)}, code)

    for error in (ValueError, StudentNotFoundError, AITaskError, LLMError):
        app.add_exception_handler(error, domain_error)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        fields = [".".join(map(str, error["loc"])) for error in exc.errors()]
        return JSONResponse({"detail": "请核对请求字段。", "fields": fields}, 422)

    from tutoros.api import subject_rules
    for routes in (subject_rules, teacher, teaching_tools, coursework, bank_tools, classroom_tools, system, students, events, catalog, cloud, demo, feedback, mobile, prep, transfer, updates):
        app.include_router(routes.router, prefix="/api/v1")

    from fastapi.responses import PlainTextResponse

    @app.get("/healthz", response_class=PlainTextResponse, include_in_schema=False)
    def ready():
        return "ok"

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return FileResponse(WORKTREE / "assets/tutoros.ico")

    static = Path(dist) if dist is not None else WORKTREE / "web" / "dist"
    if (static / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static, html=True), name="web")
    else:
        @app.get("/", response_class=HTMLResponse, include_in_schema=False)
        def index():
            return Path(__file__).with_name("ready.html").read_text(encoding="utf-8")
    return app
