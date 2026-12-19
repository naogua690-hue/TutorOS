from hashlib import sha256
from pathlib import Path
import os
import re
from tempfile import NamedTemporaryFile


class AssetStore:
    def __init__(self, root="data/exam_assets"):
        self.root = Path(root)

    def put(self, data: bytes) -> str:
        digest = sha256(data).hexdigest()
        self.root.mkdir(parents=True, exist_ok=True)
        dest = self.root / digest
        if not dest.exists():
            with NamedTemporaryFile(dir=self.root, delete=False) as temp:
                temp.write(data)
            try:
                os.replace(temp.name, dest)
            finally:
                Path(temp.name).unlink(missing_ok=True)
        return digest

    def read(self, digest: str) -> bytes:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("图片标识无效")
        return (self.root / digest).read_bytes()
