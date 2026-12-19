"""Recover an intact OOXML package whose ZIP central directory was damaged."""

from io import BytesIO
from pathlib import Path
import struct
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile
import zlib
from docx import Document
from docx.opc.exceptions import PackageNotFoundError

LOCAL = struct.Struct("<4s5H3L2H")
MAX_UNPACKED = 256 * 1024 * 1024


def open_document(source):
    try:
        return Document(source), False
    except (BadZipFile, PackageNotFoundError):
        if hasattr(source, "read"):
            source.seek(0)
            raw = source.read()
        else:
            raw = Path(source).read_bytes()
        try:
            recovered = rebuild_directory(raw)
            return Document(recovered), True
        except (
            BadZipFile,
            KeyError,
            ValueError,
            struct.error,
            zlib.error,
            PackageNotFoundError,
        ) as error:
            raise ValueError("Word 文件损坏，无法读取。") from error


def rebuild_directory(raw):
    out = BytesIO()
    offset = total = 0
    names = set()
    with ZipFile(out, "w", ZIP_DEFLATED) as package:
        while raw[offset : offset + 4] == b"PK\x03\x04":
            _, _, flags, method, _, _, crc, compressed, size, nlen, xlen = (
                LOCAL.unpack_from(raw, offset)
            )
            total += size
            if flags & 9 or method not in (0, 8) or total > MAX_UNPACKED:
                raise BadZipFile("unsupported local record")
            start = offset + LOCAL.size
            name = raw[start : start + nlen].decode("utf8" if flags & 2048 else "cp437")
            if name in names:
                raise BadZipFile("duplicate package part")
            names.add(name)
            start += nlen + xlen
            offset = start + compressed
            payload = raw[start:offset]
            if method == 8:
                inflate = zlib.decompressobj(-15)
                data = inflate.decompress(payload, size + 1)
                if not inflate.eof or inflate.unused_data or inflate.unconsumed_tail:
                    raise BadZipFile("incomplete compressed part")
            else:
                data = payload
            if len(data) != size or zlib.crc32(data) != crc:
                raise BadZipFile("incomplete package part")
            package.writestr(name, data)
    if raw[offset : offset + 4] != b"PK\x01\x02" or "word/document.xml" not in names:
        raise BadZipFile("incomplete Word document")
    out.seek(0)
    return out
