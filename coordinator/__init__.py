"""Muse Task Coordinator."""
from .queue import Task, TaskQueue, TaskStatus, normalize_artifacts, merge_artifacts, normalize_capabilities
from .dispatcher import Dispatcher
from .summary import summarize, summary_dict
from .store import SQLiteStore
from .adapters import EchoAdapter, SubagentAdapter, CommandAdapter, HttpAdapter
from .protocol import task_envelope, claim_msg, heartbeat_msg, result_msg, register_msg, apply_message
from .notify import Notifier

__all__ = ["Task", "TaskQueue", "TaskStatus", "Dispatcher", "summarize", "summary_dict",
           "normalize_artifacts", "merge_artifacts", "normalize_capabilities", "SQLiteStore",
           "EchoAdapter", "SubagentAdapter", "CommandAdapter", "HttpAdapter", "Notifier",
           "task_envelope", "claim_msg", "heartbeat_msg", "result_msg", "register_msg", "apply_message"]
__version__ = "0.6.0"
