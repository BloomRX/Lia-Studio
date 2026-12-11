"""Deterministic host signals for the process admission policy."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import resource_admission as admission

GIB = 1024**3


class ResourceAdmissionTest(unittest.TestCase):
    def test_memory_and_cpu_signals_gate_start_not_number_of_workers(self):
        with patch.object(admission, "_sample", return_value=admission.Sample(16 * GIB, 8 * GIB, 20)):
            leases = [admission.reserve("edit") for _ in range(10)]
        try:
            with patch.object(admission, "_sample", return_value=admission.Sample(16 * GIB, 3 * GIB, 20)):
                with self.assertRaisesRegex(admission.Busy, "memória"):
                    admission.reserve("edit")
            with patch.object(admission, "_sample", return_value=admission.Sample(16 * GIB, 8 * GIB, 96)):
                with self.assertRaisesRegex(admission.Busy, "CPU"):
                    admission.reserve("build")
                with admission.reserve("read_only"):
                    self.assertEqual(admission.status()["active_by_kind"], {"edit": 10, "read_only": 1})
        finally:
            for lease in leases:
                lease.release()
        self.assertEqual(admission.status()["active_by_kind"], {})

    def test_low_memory_denial_reports_host_memory_and_minimum_with_reservations(self):
        with (patch.object(admission, "_sample", return_value=admission.Sample(8 * GIB, 4 * GIB, 20)) as sample,
              patch.object(admission, "monotonic", return_value=100),
              admission.reserve("build")):
            sample.return_value = admission.Sample(8 * GIB, 1_240_000_000, 20)
            with self.assertRaises(admission.Busy) as denied:
                admission.check("edit")

            message = str(denied.exception)
            self.assertIn("1,2 GB de memória disponíveis", message)
            self.assertIn("são necessários 2,7 GB livres", message)
            self.assertIn("Feche aplicativos pesados ou aguarde o fim de outra execução do Studio", message)

    def test_settled_processes_are_counted_by_host_memory_and_unknown_is_exposed(self):
        with (patch.object(admission, "_sample", return_value=admission.Sample(16 * GIB, 4 * GIB, 12)),
              patch.object(admission, "monotonic", return_value=100) as clock):
            with admission.reserve("editor") as editor:
                self.assertEqual(editor.memory_budget_bytes, 4 * GIB - 16 * GIB // 12)
                self.assertEqual(admission.status()["memory_startup_reserved_bytes"], 2 * GIB)
                with (patch.object(admission, "_sample", return_value=admission.Sample(16 * GIB, 8 * GIB, 12)),
                      admission.reserve("test") as test):
                    self.assertEqual(test.memory_budget_bytes, 6 * GIB - 16 * GIB // 12)
                clock.return_value += admission.SETTLE_SECONDS
                self.assertEqual(admission.status()["memory_startup_reserved_bytes"], 0)
                with patch.object(admission, "_sample", return_value=admission.Sample()):
                    self.assertIsNone(admission.status()["cpu_busy_percent"])
                    with self.assertRaisesRegex(admission.Busy, "desconhecida"):
                        admission.reserve("test")

    def test_graphics_pressure_only_gates_graphical_operations(self):
        with patch.object(admission, "_sample", return_value=admission.Sample(16 * GIB, 8 * GIB, 20, 99, 100 * admission.MIB)):
            with self.assertRaisesRegex(admission.Busy, "GPU"):
                admission.reserve("editor")
            with admission.reserve("build"):
                self.assertEqual(admission.status()["active_by_kind"], {"build": 1})


if __name__ == "__main__":
    unittest.main()
