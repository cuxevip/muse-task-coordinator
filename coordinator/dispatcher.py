# ===== 配置区（按需修改）=====
MAX_PARALLEL = 4          # 同时并行的子代理数
POLL_INTERVAL_SEC = 0.05  # 队列轮询间隔
# ===== 配置区结束 =====
import threading, time
from concurrent.futures import ThreadPoolExecutor
from .queue import TaskStatus, MAX_RETRIES

class Dispatcher:
    """Dispatch ready tasks to worker callables in parallel.

    worker(task) -> str result. Plug in a Muse subagent spawner,
    an API call, or any callable. Retries failed tasks up to MAX_RETRIES.
    """
    def __init__(self, queue, worker, max_parallel=MAX_PARALLEL, store=None, notifier=None):
        self.queue=queue; self.worker=worker; self.max_parallel=max_parallel; self.store=store; self.notifier=notifier
    def _run_one(self, task):
        task.status=TaskStatus.RUNNING; task.heartbeat_at=time.time()
        try:
            task.result=self.worker(task) or ""
            task.status=TaskStatus.DONE
        except Exception as e:
            task.error=str(e); task.retries+=1
            task.status=TaskStatus.PENDING if task.retries<=MAX_RETRIES else TaskStatus.FAILED
        finally:
            task.finished_at=time.time()
            if self.store: self.store.save(self.queue)
            if self.notifier and task.status in (TaskStatus.DONE, TaskStatus.FAILED):
                self.notifier.task_finished(task)
    def run_all(self, timeout=3600):
        """Run until no pending/running tasks remain. Returns counts."""
        deadline=time.time()+timeout
        with ThreadPoolExecutor(max_workers=self.max_parallel) as pool:
            futures={}
            while time.time()<deadline:
                for t in self.queue.ready():
                    if t.id not in futures:
                        futures[t.id]=pool.submit(self._run_one,t)
                futures={k:v for k,v in futures.items() if not v.done()}
                counts=self.queue.counts()
                if counts["pending"]==0 and counts["running"]==0:
                    break
                # deadlock: pending but nothing ready/running (failed dependency)
                if not futures and counts["running"]==0 and counts["pending"]>0 and not self.queue.ready():
                    for t in self.queue.all():
                        if t.status==TaskStatus.PENDING:
                            t.status=TaskStatus.FAILED; t.error="dependency failed"
                    break
                time.sleep(POLL_INTERVAL_SEC)
        return self.queue.counts()
