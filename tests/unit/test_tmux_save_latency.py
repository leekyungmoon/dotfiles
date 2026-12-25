"""Unit tests for bin/tmux-save-latency (statistics and save windows)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import math
import stat
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "bin/tmux-save-latency"
UNIT = "tmux-resurrect-autosave.service"


def load():
    loader = importlib.machinery.SourceFileLoader("tmux_save_latency", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # no __pycache__ in the checkout's bin/
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


MODULE = load()


def entry(seconds, result=None, unit=UNIT, job="start"):
    data = {"__REALTIME_TIMESTAMP": str(int(seconds * 1e6)), "USER_UNIT": unit,
            "JOB_TYPE": job}
    if result is not None:
        data["JOB_RESULT"] = result
    return data


class StatisticsTests(unittest.TestCase):
    def test_percentile_is_nearest_rank(self):
        values = [float(v) for v in range(1, 101)]
        self.assertEqual(MODULE.percentile(values, 0.50), 50.0)
        self.assertEqual(MODULE.percentile(values, 0.99), 99.0)
        self.assertEqual(MODULE.percentile(values[::-1], 0.95), 95.0)
        self.assertEqual(MODULE.percentile([7.0], 0.99), 7.0)
        self.assertEqual(MODULE.percentile([], 0.99), 0.0)
        self.assertEqual(MODULE.summary([1.0, 9.0])["max"], 9.0)
        self.assertEqual(MODULE.summary([])["n"], 0)

    def test_verdict_absolute_then_relative(self):
        quiet = MODULE.summary([4.0] * 99 + [12.0])
        ok, why = MODULE.verdict(MODULE.summary([5.0] * 99 + [150.0]), quiet)
        self.assertTrue(ok)
        self.assertIn("absolute", why)
        # Over the absolute limits, but no worse than the server is anyway.
        busy = MODULE.summary([60.0] * 98 + [70.0, 400.0])
        loaded = MODULE.summary([55.0] * 98 + [65.0, 300.0])
        ok, why = MODULE.verdict(busy, loaded)
        self.assertTrue(ok)
        self.assertIn("relative", why)
        # A stall that only saves show.
        ok, _ = MODULE.verdict(MODULE.summary([5.0] * 99 + [8000.0]), quiet)
        self.assertFalse(ok)
        ok, _ = MODULE.verdict(MODULE.summary([80.0] * 100), quiet)
        self.assertFalse(ok)
        self.assertFalse(MODULE.verdict(MODULE.summary([]), quiet)[0])


class WindowTests(unittest.TestCase):
    def test_runs_are_paired_and_open_ends_marked(self):
        windows = MODULE.save_windows([
            entry(95.0, "done"),                    # started before the journal slice
            entry(100.0), entry(104.5, "done"),
            entry(160.0), entry(161.0, "failed"),
            entry(170.0, unit="other.service"), entry(171.0, "done", unit="other.service"),
            entry(180.0, job="stop"),
            entry(220.0),                           # still running
        ], UNIT)
        self.assertEqual(windows, [
            (-math.inf, 95.0, "done"),
            (100.0, 104.5, "done"),
            (160.0, 161.0, "failed"),
            (220.0, math.inf, ""),
        ])

    def test_samples_are_split_by_save_windows(self):
        windows = [(-math.inf, 95.0, "done"), (100.0, 105.0, "done"),
                   (160.0, 165.0, "done"), (220.0, math.inf, "")]
        samples = [
            (94.0, 900.0),    # inside a save that began before the probe
            (97.0, 3.0),      # between
            (99.9, 4.0),      # within the margin of the next save: in neither
            (101.0, 40.0), (104.0, 50.0),          # first complete save
            (130.0, 5.0),
            (162.0, 60.0),                         # second complete save
            (221.0, 700.0),   # a save that had not ended: in neither
        ]
        during, between, per_save = MODULE.split(samples, windows, first=90.0, last=225.0)
        self.assertEqual(during, [40.0, 50.0, 60.0])
        self.assertEqual(between, [3.0, 5.0])
        self.assertEqual([(item["n"], item["max"]) for item in per_save],
                         [(2, 50.0), (1, 60.0)])
        self.assertEqual(per_save[0]["seconds"], 5.0)

    def test_script_is_executable_and_names_no_home(self):
        self.assertTrue(SCRIPT.stat().st_mode & stat.S_IXUSR)
        self.assertNotRegex(SCRIPT.read_text(encoding="utf-8"), r"/home/[A-Za-z0-9_.-]+")


if __name__ == "__main__":
    unittest.main()
