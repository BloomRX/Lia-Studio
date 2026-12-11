"""Deterministic WDDM grouping and sampling, without starting graphics workloads."""
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.lia import windows_graphics_pressure as gpu


def counter(pid, adapter=1, physical=0, index=0, engine="3D"):
    return f"pid_{pid}_luid_0x00000000_0x{adapter:08x}_phys_{physical}_eng_{index}_engtype_{engine}"


def memory(adapter=1, physical=0):
    return f"luid_0x00000000_0x{adapter:08x}_phys_{physical}"


class WindowsGraphicsPressureTests(unittest.TestCase):
    def test_busy_groups_processes_by_engine_and_uses_busiest_local_engine(self):
        rows = [(counter(10), 20), (counter(10) + "#1", 18), (counter(11), 30),
                (counter(10, index=1, engine="Copy"), 60), (counter(10, physical=1), 45),
                (counter(10, adapter=2), 99), (counter(12, index=4), float("nan")),
                (counter(12, index=6), -1), ("unknown_instance", 92)]
        sample = gpu._assemble(rows, [], {gpu._luid(0, 1): gpu._Inventory("Fixture DXGI", 8 << 30)}, reason="ausente")
        self.assertEqual(sample.gpu_busy_percent, 60)
        self.assertEqual([(item.physical_index, item.engine_index, item.busy_percent) for item in sample.adapters[0].engines],
                         [(0, 0, 50), (0, 1, 60), (1, 0, 45)])
        self.assertEqual(sample.adapters[1].engines[0].busy_percent, 99)
        self.assertNotIn("pid_", str(sample.as_dict()))

    def test_physical_totals_usage_and_process_budgets_are_separate(self):
        rows = [(memory(), 3 << 30), (memory(physical=1), 0),
                (memory(physical=2), 10), (memory(physical=2) + "#1", 11)]
        adapter = gpu._Inventory("Fixture DXGI", 8 << 30, 6 << 30, 4 << 20)
        sample = gpu._assemble([], rows, {gpu._luid(0, 1): adapter}, reason="sem contador de motores")
        self.assertIsNone(sample.vram_available_bytes)
        self.assertIn("por processo", sample.vram_available_reason)
        self.assertIsNone(sample.gpu_busy_percent)
        self.assertEqual(sample.gpu_busy_reason, "sem contador de motores")
        observed = sample.adapters[0]
        self.assertEqual(observed.dedicated_total_bytes, 8 << 30)
        self.assertEqual(observed.process_local_node0_budget_bytes, 6 << 30)
        self.assertEqual(observed.process_local_node0_usage_bytes, 4 << 20)
        self.assertEqual([(usage.physical_index, usage.dedicated_usage_bytes) for usage in observed.dedicated_usage],
                         [(0, 3 << 30), (1, 0)])

    def test_missing_inventory_or_platform_returns_unknown_without_losing_wddm_samples(self):
        observed = gpu._assemble([(counter(9), 76)], [], {}, reason="ausente")
        self.assertEqual(observed.adapters[0].engines[0].busy_percent, 76)
        self.assertIsNone(observed.gpu_busy_percent)
        self.assertIn("sem correspondência", observed.gpu_busy_reason)
        with patch.object(gpu, "os", types.SimpleNamespace(name="posix")):
            unknown = gpu.sample()
        self.assertIsNone(unknown.gpu_busy_percent)
        self.assertIsNone(unknown.vram_available_bytes)
        self.assertEqual(unknown.adapters, ())

    def test_sampler_returns_warmup_immediately_and_reuses_one_cadence(self):
        with (patch.object(gpu, "os", types.SimpleNamespace(name="nt")),
              patch.object(gpu, "_query", None), patch.object(gpu, "_last_read", None),
              patch.object(gpu, "_previous", gpu.GraphicsSample()), patch.object(gpu.atexit, "register"),
              patch.object(gpu, "_adapter_inventory", return_value={gpu._luid(0, 1): gpu._Inventory("Fixture", 8 << 30)}),
              patch.object(gpu, "monotonic", side_effect=[10, 10.4, 11.1]), patch.object(gpu, "_PdhQuery") as query_type):
            query = query_type.return_value
            query.read.side_effect = [((), (), "coletando segunda amostra"), ([(counter(1), 0)], (), "ausente")]
            warming = gpu.sample()
            self.assertIs(gpu.sample(), warming)
            self.assertIsNone(warming.gpu_busy_percent)
            self.assertEqual(gpu.sample().gpu_busy_percent, 0)
            self.assertEqual(query.read.call_count, 2)
            query_type.assert_called_once()


if __name__ == "__main__":
    unittest.main()
