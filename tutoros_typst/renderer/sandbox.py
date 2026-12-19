"""Per-render in-memory files for the future compiler's isolated root."""
from hashlib import sha256
from io import BytesIO

from PIL import Image
from pathlib import Path
from xml.etree import ElementTree


def _extension(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    prefix = data.removeprefix(b"\xef\xbb\xbf").lstrip()
    if prefix.startswith((b"<svg", b"<?xml")):
        try:
            root = ElementTree.fromstring(prefix)
        except (ValueError, LookupError, ElementTree.ParseError):
            return None
        if root.tag in {"svg", "{http://www.w3.org/2000/svg}svg"}:
            return "svg"
    return None


class StagingSandbox:
    def __init__(self, asset_root: str | Path):
        self.asset_root = Path(asset_root).resolve()
        self.assets: dict[str, bytes] = {}
        self.warnings: list[str] = []

    def stage_image(self, asset_path: str | None) -> str | None:
        """Return a relative asset key, or None to request a media placeholder."""
        try:
            if not asset_path:
                raise ValueError
            source = (self.asset_root / asset_path).resolve(strict=True)
            if not source.is_relative_to(self.asset_root) or not source.is_file():
                raise ValueError
            data = source.read_bytes()
            extension = _extension(data)
            if extension in {"jpg", "png"}:
                with Image.open(BytesIO(data), formats=("JPEG", "PNG")) as image:
                    image.verify()
                with Image.open(BytesIO(data), formats=("JPEG", "PNG")) as image:
                    image.load()
            if extension is None:
                raise ValueError
        except (OSError, RuntimeError, ValueError, SyntaxError, Image.DecompressionBombError):
            self.warnings.append("图片缺失、路径不可用或格式无效，使用占位框。")
            return None
        name = f"assets/{sha256(data).hexdigest()[:16]}.{extension}"
        self.assets[name] = data
        return name
