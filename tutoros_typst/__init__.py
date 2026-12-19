"""TutorOS 跨学科排版数据与离线转换工具。"""


def get_hook_dirs():
    from pathlib import Path
    return [str(Path(__file__).resolve().parent / "hooks")]
