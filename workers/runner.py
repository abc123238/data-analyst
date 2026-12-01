# 独立任务消费进程：从 SQLite 队列原子领取 queued 任务执行，支持多进程横向扩展。
# 用法：
#   $env:TASK_MODE="queue"; uvicorn api.app:app ...   # API 只入队
#   python -m workers.runner                          # 起一个 worker（可起多个进程并行消费）
#   python -m workers.runner once                     # 只处理一条（自测/一次性清队列）
# 崩溃恢复：启动时与运行中周期性调用 requeue_stale，把心跳超时的 running 任务回收重跑。
import os
import sys
import time

from api import jobs


def _log(*a):
    print(*a, flush=True)


def process_one(store: jobs.JobStore, worker_id: str) -> str | None:
    """领取并执行一条任务；无任务返回 None。"""
    job = store.claim_next(worker_id)
    if not job:
        return None
    jobs._execute(store, job["id"], job["question"], job["auto_approve"])
    return job["id"]


def main():
    store = jobs.JobStore()
    worker_id = f"w-{os.getpid()}"
    stale = int(os.environ.get("WORKER_STALE_SEC", "120"))
    poll = float(os.environ.get("WORKER_POLL_SEC", "1.0"))
    _log(f"[worker] 启动 {worker_id}，stale 阈值 {stale}s，轮询 {poll}s")
    n = store.requeue_stale(stale)
    if n:
        _log(f"[worker] 启动回收 {n} 个卡死任务")
    last_reap = time.time()
    while True:
        if time.time() - last_reap > 30:          # 周期性回收其他崩溃 worker 的任务
            r = store.requeue_stale(stale)
            if r:
                _log(f"[worker] 回收 {r} 个卡死任务")
            last_reap = time.time()
        jid = process_one(store, worker_id)
        if jid:
            _log(f"[worker] 完成 {jid}")
        else:
            time.sleep(poll)


def once():
    store = jobs.JobStore()
    store.requeue_stale(int(os.environ.get("WORKER_STALE_SEC", "120")))
    return process_one(store, "worker-once")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "once":
        print(once())
        raise SystemExit(0)
    main()
