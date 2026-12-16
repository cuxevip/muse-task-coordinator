"""Muse Task Coordinator."""
from .queue import (Task, TaskQueue, TaskStatus, normalize_artifacts, merge_artifacts,
                    normalize_capabilities, normalize_depends_on,
                    normalize_lone_surrogates, sanitize_text_value,
                    normalize_json_value, normalize_js_number,
                    dumps_js_json, QUOTA_YIELD_WINDOW_SEC,
                    legacy_capability_labels, LEGACY_CAPABILITY_REASON,
                    UpstreamTooLarge, MAX_UPSTREAM_ENVELOPE_BYTES)
from .dispatcher import Dispatcher
from .summary import summarize, summary_dict
from .store import SQLiteStore
from .adapters import EchoAdapter, SubagentAdapter, CommandAdapter, HttpAdapter
from .protocol import (task_envelope, claim_msg, heartbeat_msg, result_msg, register_msg,
                       apply_message, apply_message_detailed, apply_message_outcome,
                       InvalidTransition, ResultRejected)
from .notify import Notifier

__all__ = ["Task", "TaskQueue", "TaskStatus", "Dispatcher", "summarize", "summary_dict",
           "normalize_artifacts", "merge_artifacts", "normalize_capabilities", "SQLiteStore",
           "EchoAdapter", "SubagentAdapter", "CommandAdapter", "HttpAdapter", "Notifier",
           "normalize_depends_on", "normalize_lone_surrogates",
           "normalize_json_value", "normalize_js_number",
           "dumps_js_json", "QUOTA_YIELD_WINDOW_SEC",
           "legacy_capability_labels", "LEGACY_CAPABILITY_REASON",
           "sanitize_text_value", "task_envelope", "claim_msg", "heartbeat_msg", "result_msg",
           "register_msg", "apply_message", "apply_message_detailed",
           "apply_message_outcome", "InvalidTransition",
           "ResultRejected", "UpstreamTooLarge",
           "MAX_UPSTREAM_ENVELOPE_BYTES"]
__version__ = "0.7.63"
