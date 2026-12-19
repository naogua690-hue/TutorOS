"""Bound symbolic verification time independently from interpreter startup."""
import atexit
from multiprocessing import get_context
from threading import Lock


def _serve(pipe):
    from tutoros.math_calculation import verify_key
    verify_key({"kind":"arithmetic","expression":"2+3"},["5"])
    pipe.send(True)
    while True:
        try:
            spec, values = pipe.recv()
        except EOFError:
            return
        try:
            result = verify_key(spec, values)
        except (ValueError, ArithmeticError, TypeError, SyntaxError):
            result = {"status":"unsupported","message":"当前结构无法验算。"}
        pipe.send(result)


_process = _pipe = None
_lock = Lock()


def _close():
    global _process, _pipe
    if _pipe is not None:
        _pipe.close()
        _pipe = None
    if _process is not None:
        _process.terminate()
        _process.join()
        _process.close()
        _process = None


atexit.register(_close)


def bounded_verify(spec, values):
    global _process, _pipe
    with _lock:
        if _process is None or not _process.is_alive():
            _close()
            context = get_context("spawn")
            _pipe, child = context.Pipe()
            _process = context.Process(target=_serve, args=(child,), daemon=True)
            _process.start()
            child.close()
            if not _pipe.poll(10):
                _close()
                return {"status":"unsupported","message":"本地验算器未能启动。"}
            _pipe.recv()
        try:
            _pipe.send((spec,values))
            if _pipe.poll(.05):
                return _pipe.recv()
        except (EOFError, BrokenPipeError, OSError):
            pass
        _close()
        return {"status":"unsupported","message":"本次验算未在 50 ms 内完成。"}
