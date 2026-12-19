"""单进程后台任务入口。"""
import time

from tutoros.database import initialize_database
from tutoros.jobs import mark_worker_heartbeat, recover_stale, run_next, worker_lock
from tutoros.runtime_database import isolated_database


def run(db_path) -> None:
    from backend.app.routers import paper_engine
    from tutoros import language_review
    db_path = isolated_database(db_path)
    from tutoros import after_class, exam_scan, free_prep, free_slot_swap, library_jobs, math_swap, pack_draft, question_quality, reports  # 注册业务任务

    with worker_lock(db_path) as acquired:
        if not acquired:
            print("该数据库已有一个后台任务进程。", flush=True)
            return
        initialize_database(db_path)
        recover_stale(db_path)
        exam_scan.cleanup_interrupted_scans(db_path)
        next_heartbeat = 0.0
        while True:
            now = time.monotonic()
            if now >= next_heartbeat:
                mark_worker_heartbeat(db_path)
                # 启动时刚中断的任务可能还没到 60 秒，在进程空闲时继续检查。
                if recover_stale(db_path):
                    exam_scan.cleanup_interrupted_scans(db_path)
                next_heartbeat = now + 2
            if not run_next(db_path):
                time.sleep(1)


if __name__ == "__main__":
    try:
        run(isolated_database())
    except KeyboardInterrupt:
        pass
