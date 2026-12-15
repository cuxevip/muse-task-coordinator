"""GPT audit P1/P2: upload total quota + reserved name case."""
import unittest
from unittest import mock

from coordinator import chatstore
from coordinator.chatstore import ChatStore, FileQuotaExceeded, file_meta, uid
from coordinator.enroll import parse_enroll_params
from coordinator.identity import is_reserved_worker, parse_worker_tokens


def put(store, sender, size):
    body = b"x" * size
    meta = file_meta(uid(), "f.bin", body,
                     "application/octet-stream", sender, "owner")
    store.put_file(meta, body)
    return meta


class FileQuota(unittest.TestCase):
    def test_member_bytes_and_count(self):
        store = ChatStore()
        with mock.patch.object(chatstore, "FILE_QUOTA_MEMBER_BYTES", 10), \
                mock.patch.object(chatstore, "FILE_QUOTA_MEMBER_COUNT", 2):
            put(store, "muse-2", 6)
            with self.assertRaises(FileQuotaExceeded) as cm:
                put(store, "muse-2", 6)
            self.assertEqual(cm.exception.scope, "member_bytes")
            put(store, "muse-3", 6)  # other member unaffected
            put(store, "muse-2", 3)
            with self.assertRaises(FileQuotaExceeded) as cm:
                put(store, "muse-2", 1)
            self.assertEqual(cm.exception.scope, "member_count")

    def test_total_bytes_and_delete_frees(self):
        store = ChatStore()
        with mock.patch.object(chatstore, "FILE_QUOTA_TOTAL_BYTES", 10):
            meta = put(store, "muse-2", 8)
            with self.assertRaises(FileQuotaExceeded) as cm:
                put(store, "muse-3", 8)
            self.assertEqual(cm.exception.scope, "total_bytes")
            store.delete_file(meta["id"])
            put(store, "muse-3", 8)


class ReservedCase(unittest.TestCase):
    def test_case_variants_reserved_everywhere(self):
        for name in ("owner", "Owner", "OWNER", "All", "SYSTEM"):
            self.assertTrue(is_reserved_worker(name), name)
            with self.assertRaises(ValueError):
                parse_enroll_params({"worker": name})
            with self.assertRaises(ValueError):
                parse_worker_tokens({name: "x" * 40})
        self.assertFalse(is_reserved_worker("muse-2"))
        self.assertFalse(is_reserved_worker(None))


if __name__ == "__main__":
    unittest.main()
