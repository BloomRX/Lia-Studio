import sys
from pathlib import Path as _P
sys.path.insert(0, str(_P(__file__).resolve().parents[1]))
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.lia import agent_accounts, agent_runtime as ar


class QueueYieldTest(unittest.TestCase):
    def test_request_waiting_for_its_account_yields_to_the_next(self):
        storage = SimpleNamespace(projects_dir=Path("fila-teste"))
        started, blocked_once = [], threading.Event()

        def head():
            if not blocked_once.is_set():
                blocked_once.set()
                raise agent_accounts.ExecutionBlocked("account_busy", "conta ocupada")
            started.append("head")
            ar._discard_queued(storage, "p", "a")

        def second():
            started.append("second")
            ar._discard_queued(storage, "p", "b")

        with ar._lock:
            ar._queues[storage.projects_dir] = {("p", "a"): ("edit", head), ("p", "b"): ("edit", second)}
        with (patch.object(ar.resource_admission, "check"), patch.object(ar, "ADMISSION_RETRY_SECONDS", 0.01)):
            ar._drain_queue(storage)
        self.assertEqual(started, ["second", "head"])
        self.assertNotIn(storage.projects_dir, ar._queues)


if __name__ == "__main__":
    unittest.main()
