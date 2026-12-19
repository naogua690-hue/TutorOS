"""启动本地服务，确认就绪后用 Microsoft Edge 打开 TutorOS。"""

import argparse
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


ROOT = Path(__file__).resolve().parent


def find_edge() -> Path:
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        if base := os.environ.get(variable):
            candidate = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if candidate.is_file():
                return candidate
    if executable := shutil.which("msedge.exe"):
        return Path(executable)
    raise RuntimeError("未找到 Microsoft Edge。请安装 Edge 后重新打开 TutorOS。")


def choose_port(preferred: int) -> int:
    if not 1 <= preferred <= 65526:
        raise ValueError("起始端口必须在 1 到 65526 之间。")
    for port in range(preferred, preferred + 10):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("没有可用的本地端口。请关闭不再使用的 TutorOS 窗口后重试。")


def wait_until_ready(server: subprocess.Popen, url: str, timeout: float = 30) -> None:
    # 本地请求不经过系统代理；不依赖固定延时猜测服务何时可用。
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError("TutorOS 服务启动失败，请查看上方错误信息。")
        try:
            with opener.open(url + "/healthz", timeout=1) as response:
                if response.status == 200 and response.read().strip() == b"ok":
                    if server.poll() is None:
                        return
        except (URLError, OSError):
            pass
        time.sleep(0.25)
    raise RuntimeError("服务未能在 30 秒内就绪。请查看终端错误信息后重试。")


def stop_server(server: subprocess.Popen) -> None:
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def start_worker(python: str, runtime: Path) -> subprocess.Popen | None:
    try:
        runtime.mkdir(parents=True, exist_ok=True)
        with (runtime / "worker.log").open("w", encoding="utf-8") as log:
            return subprocess.Popen([python, "-X", "utf8", "-m", "tutoros.worker"], cwd=ROOT,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        print("后台任务未能启动。TutorOS 仍可打开，请检查后台日志。", file=sys.stderr, flush=True)
        return None


def main(preferred_port: int = 8501) -> int:
    server = worker = None
    try:
        from tutoros.runtime_database import isolated_database

        database = isolated_database()
        edge = find_edge()
        port = choose_port(preferred_port)
        url = f"http://127.0.0.1:{port}"
        print("正在启动 TutorOS，请稍候……", flush=True)
        server = subprocess.Popen([
            sys.executable, "-m", "tutoros.api", "--port", str(port),
        ], cwd=ROOT)
        wait_until_ready(server, url)
        worker = start_worker(sys.executable, database.parent)
        subprocess.Popen([str(edge), url])
        print(f"已通过 Microsoft Edge 打开：{url}", flush=True)
        print("使用期间请保持此窗口打开。停止 TutorOS 请按 Ctrl+C。", flush=True)
        return server.wait()
    except KeyboardInterrupt:
        print("\n正在停止 TutorOS……", flush=True)
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        if worker is not None:
            stop_server(worker)
        if server is not None:
            stop_server(server)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="启动 TutorOS 并用 Edge 打开网页")
    parser.add_argument("--port", type=int, default=8501, help="优先使用的本地端口")
    raise SystemExit(main(parser.parse_args().port))

