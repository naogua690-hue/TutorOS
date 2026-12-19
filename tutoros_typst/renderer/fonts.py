import os
from pathlib import Path


def discover_font_dirs(bundled_fonts_dir: str | Path | None = None) -> list[Path]:
    candidates = [Path(bundled_fonts_dir)] if bundled_fonts_dir is not None else []
    candidates.append(Path(__file__).resolve().parents[1] / "fonts")
    if os.name == "nt":
        candidates.append(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts")
    else:
        candidates.extend((Path("/mnt/c/Windows/Fonts"), Path("/usr/share/fonts"),
                           Path.home() / ".local/share/fonts"))
    return list(dict.fromkeys(path.resolve() for path in candidates if path.is_dir()))
