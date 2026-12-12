"""Task dispatch protocol: JSON envelopes for collaborating workers.

Any Muse / subagent / script can collaborate by speaking this protocol:
  coordinator -> worker : {"type":"task","task":{...envelope...}}
  worker -> coordinator : {"type":"claim","task_id":..,"worker":..}
                          {"type":"heartbeat","task_id":..,"worker":..}
                          {"type":"result","task_id":..,"worker":..,"ok":true,"result":".."}
                          {"type":"result","task_id":..,"worker":..,"ok":false,"error":".."}
"""
import json, time
from .queue import Task, TaskStatus

PROTOCOL_VERSION = 1

def task_envelope(task):
    return {"protocol": PROTOCOL_VERSION, "type": "task", "task": {
        "id": task.id, "title": task.title, "prompt": task.prompt,
        "depends_on": list(task.depends_on), "created_at": task.created_at,
        "context": getattr(task, "context", ""), "priority": getattr(task, "priority", 0)}}

def encode(msg): return json.dumps(msg, ensure_ascii=False)
def decode(raw):
    msg = json.loads(raw)
    if not isinstance(msg, dict) or "type" not in msg:
        raise ValueError("invalid protocol message")
    return msg

def claim_msg(task_id, worker): return {"protocol": PROTOCOL_VERSION, "type": "claim", "task_id": task_id, "worker": worker, "ts": time.time()}
def register_msg(worker, capabilities=None): return {"protocol": PROTOCOL_VERSION, "type": "register", "worker": worker, "capabilities": list(capabilities or []), "ts": time.time()}
def heartbeat_msg(task_id, worker): return {"protocol": PROTOCOL_VERSION, "type": "heartbeat", "task_id": task_id, "worker": worker, "ts": time.time()}
def result_msg(task_id, worker, ok, result="", error=""):
    return {"protocol": PROTOCOL_VERSION, "type": "result", "task_id": task_id, "worker": worker,
            "ok": bool(ok), "result": result, "error": error, "ts": time.time()}

def apply_message(queue, msg):
    """Apply a worker message to the queue. Returns affected task or None."""
    if msg.get("type") == "register":
        queue.register_worker(msg.get("worker","anon"), msg.get("capabilities")); return None
    queue.touch_worker(msg.get("worker",""))
    t = queue.get(msg.get("task_id", ""))
    if t is None: return None
    typ = msg.get("type")
    if typ == "claim":
        if t.status == TaskStatus.PENDING:
            t.status = TaskStatus.RUNNING; t.claimed_by = msg.get("worker", ""); t.heartbeat_at = time.time()
    elif typ == "heartbeat":
        t.heartbeat_at = time.time()
    elif typ == "result":
        if msg.get("ok"):
            t.status = TaskStatus.DONE; t.result = msg.get("result", ""); t.error = ""
        else:
            t.error = msg.get("error", "worker failed"); t.retries += 1
            from .queue import MAX_RETRIES
            t.status = TaskStatus.PENDING if t.retries <= MAX_RETRIES else TaskStatus.FAILED
        t.finished_at = time.time()
        w=queue._workers.get(msg.get("worker",""))
        if w: w["tasks_done" if t.status==TaskStatus.DONE else "tasks_failed"]=w.get("tasks_done" if t.status==TaskStatus.DONE else "tasks_failed",0)+1
    else:
        raise ValueError(f"unknown message type: {typ}")
    return t
