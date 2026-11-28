"""Run control and saved state for the analysis queue."""
import dataclasses
import time
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

from analysis_queue import AnalysisQueueWidget
from model import Settings
from tests import test_doe_window as helpers


class Hanging:
    """A solve that never finishes; remembers that it was force-stopped."""

    def __init__(self):
        self.stopped = False

    def done(self):
        return False

    def force_stop(self):
        self.stopped = True


def scripted(outcomes, calls):
    """AnalysisProcess stand-in: each call consumes one outcome (dict, Exception or Hanging)."""
    def process(target, index, snapshot, *args, **kwargs):
        calls.append((index, snapshot))
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, Hanging):
            return outcome
        future = Future()
        future.set_result(dict(r_idx=index, **outcome))
        return future
    return process


class DoERunControlTests(unittest.TestCase):
    setUpClass = classmethod(helpers.DoEWindowTests.setUpClass.__func__)
    tearDown = helpers.DoEWindowTests.tearDown

    def setUp(self):
        helpers.DoEWindowTests.setUp(self)
    def studio(self, rows=3, provider=Settings):
        studio = AnalysisQueueWidget(provider, lambda _: None, lambda settings, mesh: {},
                                     queue_path=Path(self.temp.name) / "queue.json")
        self.addCleanup(studio.dispose)
        for _ in range(rows):
            studio.add_snapshot(Settings())
        self.assertEqual(len(studio._rows), rows)
        return studio

    def run_queue(self, studio, outcomes):
        calls = []
        with patch("doe_studio.AnalysisProcess", side_effect=scripted(outcomes, calls)):
            studio.start_batch_solve()
            for _ in range(60):
                if studio._active_mode is None:
                    break
                studio._poll_worker()
                time.sleep(0.002)
        self.assertIsNone(studio._active_mode, "queue did not finish")
        return calls

    def statuses(self, studio):
        return [row.status for row in studio._rows]

    def test_run_selects_checked_unfinished_rows(self):
        studio = self.studio(rows=5)
        for row, status in zip(studio._rows, ("completed_with_force_balance_warning", "Failed: x", "partial_solution",
                                              "Mesh Disconnected", "Pending")):
            row.status = status
        studio._rows[4].enabled = False
        self.assertEqual(studio.rows_to_run(), [1, 2, 3])

    def test_settings_are_frozen_for_the_whole_run(self):
        live = [Settings(cores=2)]
        studio = self.studio(provider=lambda: live[0])
        studio._begin_run()
        live[0] = Settings(cores=16)
        self.assertEqual(studio._run_base().cores, 2)
        studio._frozen_base = None
        self.assertEqual(studio._run_base().cores, 16)

    def test_run_releases_the_frozen_settings_when_it_ends(self):
        studio = self.studio(rows=1)
        self.run_queue(studio, [dict(status="Completed")])
        self.assertIsNone(studio._frozen_base)

    def test_start_failure_no_longer_drops_the_rest_of_the_queue(self):
        studio = self.studio(rows=3)
        self.run_queue(studio, [RuntimeError("no license"), dict(status="Completed"),
                                dict(status="Completed")])
        self.assertTrue(studio.rows[0].status.startswith("Failed to start"))
        self.assertEqual(self.statuses(studio)[1:], ["Completed", "Completed"])

    def test_queue_runs_every_row_despite_failures(self):
        studio = self.studio(rows=3)
        calls = self.run_queue(studio, [dict(status="Failed: a"), dict(status="partial_solution"),
                                        dict(status="Completed")])
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.statuses(studio), ["Failed: a", "partial_solution", "Completed"])

    def test_running_row_remains_active_until_stopped(self):
        studio = self.studio(rows=1)
        calls = []
        stuck = Hanging()
        with patch("doe_studio.AnalysisProcess", side_effect=scripted([stuck], calls)):
            studio.start_batch_solve()
            studio._poll_worker()
        self.assertFalse(stuck.stopped)
        self.assertEqual(studio.rows[0].status, "Solving (ANSYS)...")
        studio.stop_active_queue()
        self.assertTrue(stuck.stopped)

    def test_invalid_rows_are_marked_before_the_run_and_the_rest_still_solve(self):
        studio = self.studio(rows=3)
        studio._rows[1].design_settings = dataclasses.replace(Settings(), applied_force=-5.0)
        calls = self.run_queue(studio, [dict(status="Completed"), dict(status="Completed")])
        self.assertEqual(len(calls), 2)
        self.assertTrue(studio.rows[1].status.startswith("Invalid:"))
        self.assertEqual((studio.rows[0].status, studio.rows[2].status), ("Completed", "Completed"))

    def test_queue_keeps_timings_and_attempts(self):
        studio = self.studio(rows=1)
        row = studio.rows[0]
        row.started_at, row.duration_s, row.attempts = "2026-11-16T22:00:00", 12.5, 2
        studio.save_queue()
        again = studio.store.load()[0]
        self.assertEqual((again.started_at, again.duration_s, again.attempts),
                         ("2026-11-16T22:00:00", 12.5, 2))

    def test_eta_uses_the_average_completed_duration(self):
        studio = self.studio(rows=1)
        self.assertEqual(studio._eta_text(), "")
        studio._durations = [60.0, 120.0]
        studio._queue = [0, 0, 0, 0]
        self.assertEqual(studio._eta_text(), "ETA ~6m 00s")
        studio._queue = []


if __name__ == "__main__":
    unittest.main()
