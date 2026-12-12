"""Muse Task Coordinator."""
from .queue import Task, TaskQueue, TaskStatus
from .dispatcher import Dispatcher
from .summary import summarize
from .store import SQLiteStore
from .adapters import EchoAdapter, SubagentAdapter, CommandAdapter, HttpAdapter
from .protocol import task_envelope, claim_msg, heartbeat_msg, result_msg, apply_message

__all__ = ["Task", "TaskQueue", "TaskStatus", "Dispatcher", "summarize", "SQLiteStore",
           "EchoAdapter", "SubagentAdapter", "CommandAdapter", "HttpAdapter",
           "task_envelope", "claim_msg", "heartbeat_msg", "result_msg", "apply_message"]
__version__ = "0.2.0"
