#!/usr/bin/env python3
"""Demo: queue tasks, dispatch in parallel, print summary."""
from coordinator import TaskQueue, Dispatcher, summarize

def echo_worker(task):
    return f"[{task.title}] 已处理: {task.prompt}"

if __name__ == "__main__":
    q = TaskQueue()
    a = q.add("调研", "查资料 A")
    b = q.add("调研", "查资料 B")
    q.add("汇总", "合并 A+B", depends_on=[a.id, b.id])
    print(Dispatcher(q, echo_worker).run_all())
    print(summarize(q))
