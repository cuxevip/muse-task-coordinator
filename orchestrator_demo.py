#!/usr/bin/env python3
"""Orchestrator demo: lead Muse posts a dependent DAG to a hub.

  MUSE_HUB_URL=http://127.0.0.1:9529 COORDINATOR_OWNER_TOKEN=T \\
      python3 orchestrator_demo.py [--wait] [--timeout 600]

Tasks carry idempotency_keys, so re-running the demo never duplicates the
DAG; required_capabilities route each task to a capable collaborator
(worker_client.py --caps research / --caps coding / --caps review).
--wait polls /api/state until all tasks finish, then prints a report
for this DAG. Bounded reads are paginated (Worker hub: one page by
count AND body bytes, next_offset at the first unreturned task), so
--wait follows next_offset until it has found all three tasks or read
the whole queue -- a busy queue's first page is never mistaken for
the DAG, and neither is the /api/summary first page used as its
report. Creating tasks / reading state are owner routes: the token
is read from COORDINATOR_OWNER_TOKEN (falling back to
COORDINATOR_TOKEN for hubs without a separate owner token). Hub must
be https or loopback.
"""
import argparse, json, os, sys, time, urllib.request

HUB = os.getenv("MUSE_HUB_URL", "http://127.0.0.1:9529").rstrip("/")
TOKEN = os.getenv("COORDINATOR_OWNER_TOKEN") or os.getenv("COORDINATOR_TOKEN", "")

def call(method, path, payload=None):
    from coordinator.netguard import check_url, urlopen
    check_url(HUB)
    req = urllib.request.Request(
        HUB + path, method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {TOKEN}"} if TOKEN else {})})
    with urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode() or "{}")

def post_task(key, title, prompt, context, priority, caps, depends_on=()):
    env = call("POST", "/api/tasks", {
        "title": title, "prompt": prompt, "context": context,
        "depends_on": list(depends_on), "priority": priority,
        "required_capabilities": caps, "idempotency_key": f"demo:{key}"})
    return env["task"]["id"], env.get("deduplicated", False)

def fetch_tasks(task_ids):
    """Find task_ids in /api/state, following next_offset pages.

    Stops as soon as every id is found or the queue is exhausted.
    A hub without pagination (Python hub, older Worker) returns the
    whole task map with no next_offset, which ends the walk after
    the first response. A next_offset that does not advance is a
    broken hub: stop instead of looping forever.
    """
    wanted = list(task_ids)
    found = {}
    offset = 0
    while len(found) < len(wanted):
        state = call("GET", f"/api/state?limit=200&offset={offset}")
        tasks = state.get("tasks") or {}
        for tid in wanted:
            if tid in tasks:
                found[tid] = tasks[tid]
        nxt = state.get("next_offset")
        if nxt is None or not isinstance(nxt, int) or nxt <= offset:
            break
        offset = nxt
    return found

def print_report(task_ids, found):
    """Report for this DAG only, from the tasks actually fetched.

    Never the /api/summary first page: on a busy queue that page
    holds other tasks, and this batch may not be on it at all.
    """
    counts = {"done": 0, "failed": 0, "pending": 0,
              "input_required": 0, "canceled": 0}
    for tid in task_ids:
        status = (found.get(tid) or {}).get("status", "")
        if status in counts:
            counts[status] += 1
    print("# 任务汇总 done={done} failed={failed} pending={pending} "
          "input_required={input_required} canceled={canceled}"
          .format(**counts))
    for tid in task_ids:
        task = found.get(tid) or {}
        status = task.get("status", "missing")
        mark = {"done": "✅", "failed": "❌", "canceled": "🚫",
                "input_required": "⏸"}.get(status, "⏳")
        print(f"\n## {mark} {task.get('title', tid)} ({tid})")
        print(task.get("result") if status == "done"
              else task.get("error") or status)
        for artifact in task.get("artifacts") or []:
            if isinstance(artifact, dict):
                name = artifact.get("name", "")
                url = artifact.get("url", "")
                print(f"- 产物: {name}" + (f" ({url})" if url else ""))
            else:
                print(f"- 产物: {artifact}")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait", action="store_true", help="poll until DAG finishes")
    ap.add_argument("--timeout", type=float, default=600)
    a = ap.parse_args()
    arch, d1 = post_task(
        "t_arch", "设计 API 协议与数据表结构",
        "输出 REST API 端点规范与 SQLite/DO 存储 Schema。",
        "系统需支持任务依赖、优先级队列与心跳超时重派。验收标准：包含完整字段类型与状态机流转。",
        10, ["research"])
    ui, d2 = post_task(
        "t_ui", "编写单文件 Web 看板原型",
        "设计实时监控页面，展示在线协作者、任务状态与事件流。",
        "零外部前端框架依赖，纯原生 HTML/CSS/JS，轮询 /api/state，支持导出 Markdown。",
        8, ["coding"])
    integ, d3 = post_task(
        "t_integrate", "集成测试与最终 Markdown 汇总报告",
        "校验上游输出的设计与看板代码，生成最终部署验收文档。",
        "直接读取 upstream_results 中的上游产出进行审查汇总，产物以 artifacts 引用回传。",
        5, ["review"], depends_on=[arch, ui])
    dag = [arch, ui, integ]
    print("已下发 DAG 协作任务流:", dag,
          "(已存在, 去重)" if (d1 and d2 and d3) else "")
    if not a.wait:
        return 0
    deadline = time.time() + a.timeout
    while time.time() < deadline:
        found = fetch_tasks(dag)
        statuses = [found[t]["status"] for t in dag if t in found]
        # canceled is terminal too: an owner-cancelled DAG must print
        # its summary and exit 1 promptly, not wait for the timeout.
        if len(statuses) == 3 and all(
                s in ("done", "failed", "canceled") for s in statuses):
            print_report(dag, found)
            return 0 if all(s == "done" for s in statuses) else 1
        time.sleep(3)
    print("等待超时, 当前状态见 /api/state", file=sys.stderr)
    return 2

if __name__ == "__main__":
    sys.exit(main())
