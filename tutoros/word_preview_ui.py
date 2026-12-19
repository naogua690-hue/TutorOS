"""在本机用 Word 将下载所用的文件分页预览。"""
from pathlib import Path
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import os
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import pypdfium2 as pdfium
import streamlit as st

RENDERER = Path(__file__).with_name("word_preview.ps1")


def render_pdf(docx):
    digest = sha256()
    with ZipFile(BytesIO(docx)) as package:
        for name in package.namelist():
            digest.update(sha256(package.read(name)).digest())
    return _render_pdf(digest.hexdigest(), docx)


@st.cache_data(max_entries=16, show_spinner=False)
def _render_pdf(content_hash, _docx):
    if os.name != "nt":
        raise ValueError("当前系统没有可用的 Word 分页预览。")
    with TemporaryDirectory(prefix="tutoros-preview-") as folder:
        source = Path(folder) / "preview.docx"
        target = source.with_suffix(".pdf")
        source.write_bytes(_docx)
        try:
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(RENDERER),
                            str(source), str(target)], capture_output=True, check=True, timeout=40,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            return target.read_bytes()
        except (OSError, subprocess.SubprocessError):
            raise ValueError("当前无法调用本机 Microsoft Word 生成分页预览。") from None


def show_word_preview(docx, key, filename):
    try:
        with st.spinner("正在按 Word 打印版式分页…"):
            pdf_data = render_pdf(docx)
    except ValueError as exc:
        st.warning(str(exc))
        st.download_button("在 Word 中检查版式", docx, filename, key=key + "_fallback", on_click="ignore")
        return
    with pdfium.PdfDocument(pdf_data) as pdf:
        page = int(st.number_input(f"页码（共 {len(pdf)} 页）", 1, len(pdf), key=f"{key}_page_{len(pdf)}"))
        with closing(pdf[page - 1]) as sheet:
            with closing(sheet.render(scale=1.7)) as bitmap:
                st.image(bitmap.to_pil().copy(), width="stretch")
