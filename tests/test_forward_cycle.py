import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from evaluation import forward_cycle as cycle
from evaluation import forward_observations as journal


class CycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.db = sqlite3.connect(self.directory / "direction-v2.sqlite3")
        self.addCleanup(self.db.close)
        self.db.executescript(journal.SCHEMA)

    def test_open_intraday_and_after_collection(self):
        def decision(day):
            return cycle.collection_plan(self.db, datetime.fromisoformat(day).astimezone(timezone.utc))[0]
        self.assertEqual(decision("2026-12-08T13:00:00+00:00"), "capture")
        self.assertEqual(decision("2026-12-08T15:01:00+00:00"), "awaiting_completed_session")
        self.assertEqual(decision("2026-12-08T21:32:00+00:00"), "capture")
        self.assertEqual(decision("2027-06-02T08:00:00+00:00"), "collection_finished")

    def test_capture_failure_cannot_prevent_settlement_and_blind_progress(self):
        result = {"phase": "collecting", "coverage": {"planned_slots": 720, "verified_captures": 5, "verified_20d_outcomes": 0}}
        now = datetime(2026, 12, 8, 13, tzinfo=timezone.utc)
        with (patch.object(cycle, 'datetime') as clock,
              patch.object(cycle, 'capture_if_needed', side_effect=ValueError('fingerprint')),
              patch.object(cycle, 'run_json', side_effect=[(0, {'score_hit_rate': 0.2}), (0, result)]) as runner):
            clock.now.return_value = now
            summary = cycle.cycle(self.directory, Path('unused'))
        self.assertEqual(runner.call_count, 2)
        self.assertEqual(summary['errors']['capture'], 'fingerprint')
        latest = (self.directory / 'forward-latest.json').read_text()
        self.assertNotIn('hit_rate', latest)
        self.assertEqual(json.loads(latest)['coverage'], result['coverage'])

    def test_single_final_is_retained_and_later_runs_skip_network(self):
        now = datetime(2027, 7, 8, 12, tzinfo=timezone.utc)
        report = {'phase': 'terminal', 'protocol': cycle.review.PROTOCOL, 'coverage': {'planned_slots': 720, 'verified_captures': 5, 'verified_20d_outcomes': 0}, 'decision': 'insufficient_evidence'}
        with patch.object(cycle, 'datetime') as clock, patch.object(cycle, 'run_json', return_value=(0, report)) as runner:
            clock.now.return_value = now
            self.assertEqual(cycle.cycle(self.directory, Path('unused'))['phase'], 'terminal')
            receipt = self.directory / 'reviews' / f'{cycle.review.PROTOCOL}.json'
            receipt.parent.mkdir()
            receipt.write_text(json.dumps({'result': report, 'sha256': journal.digest(journal.canonical(report).encode())}))
            (self.directory / 'forward-final.json').write_text('corrupt export')
            self.assertEqual(cycle.cycle(self.directory, Path('unused'))['state'], 'finished')
        runner.assert_called_once()
        self.assertEqual(json.loads((self.directory / 'forward-final.json').read_text()), report)
