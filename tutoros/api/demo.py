"""Read-only HTTP access to a disposable, synthetic sample workspace."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from fastapi import APIRouter, Request, Response
from typing import Literal

from tutoros.api.prep import Edition, download
from tutoros.api.workspace import Local
from tutoros.database import _initialize_database
from tutoros.free_documents import standalone_files
from tutoros.math_sample import save_math_sample
from tutoros.subject_packs import enable_official

router = APIRouter(prefix="/demo", tags=["demo"])


class Demo:
    def __init__(self):
        self.lock = Lock()
        self.temp = None

    def sample(self):
        with self.lock:
            if self.temp is None:
                temp = TemporaryDirectory(prefix="TutorOS-demo-")
                try:
                    path = Path(temp.name) / "demo.sqlite3"
                    _initialize_database(path)
                    enable_official(path, "math")
                    material = save_math_sample(path)
                except Exception:
                    temp.cleanup()
                    raise
                self.temp, self.database, self.material = temp, path, material
            return self.database, self.material

    def close(self):
        if self.temp is not None:
            self.temp.cleanup()


@router.get("/paper")
def sample(request: Request, ws: Local):
    _, material = request.app.state.demo.sample()
    return {"workspace_id": "demo", "read_only": True, "material": material}


@router.get("/figure")
def figure(request: Request, ws: Local):
    from tutoros.math_documents import _figure
    database, material = request.app.state.demo.sample()
    payload = material["math_items"][0]["payload"]
    block = next(item for item in payload["content"] if item["type"] == "image")
    return Response(_figure(database, payload, block, subject_id="math"), media_type="image/png")


@router.get("/locked-example")
def locked_example(ws: Local, size: Literal["original", "variant"] = "original"):
    # Two precomputed examples share the exact sample figure. This route never enqueues a live replacement.
    ab, ac = (3, 4) if size == "original" else (6, 8)
    return {"stem": f"如图，∠BAC＝90°，AB＝{ab} cm，AC＝{ac} cm，求斜边 BC。",
            "figure": "/api/v1/demo/figure", "answer": f"BC＝{5 if size == 'original' else 10} cm"}


@router.get("/feedback")
def sample_feedback(ws: Local):
    return {"raw": "第一次漏圈了 only，提醒后自己改对。",
            "text": "今天有一道题漏看了 only。提醒后，孩子自己找到了这个词，也把答案改对了。下次读题可以先圈出这类限定词。"}


@router.get("/word/{audience}")
def word(audience: Edition, request: Request, ws: Local):
    database, material = request.app.state.demo.sample()
    data = standalone_files(database, deepcopy(material), audiences=(audience,))[audience]
    return download(data, f"demo-{audience}.docx")
