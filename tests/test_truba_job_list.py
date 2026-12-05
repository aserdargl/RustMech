"""Discovery and descriptions of saved TRUBA jobs."""
from datetime import datetime
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from truba_jobs import HOST, write_record
from truba_job_list import (cancel_history_job, history_job_key, job_date, job_description,
                            job_elapsed_seconds, job_history, job_progress, job_walltime, unfinished_records)


class JobListTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def record(self, name, **values):
        record = dict(host=HOST, username='tester', state='PENDING|Resources',
                      job_id=name, operation='mechanical', local_directory=str(self.directory))
        record.update(values)
        path = self.directory / 'jobs' / f'{name}.json'
        write_record(path, record)
        return path, record

    def test_only_unfinished_records_are_loaded(self):
        self.record('1')
        self.record('2', operation='preview', state='RUNNING')
        self.record('3', state='downloaded')
        self.record('4', state='CANCELLED by 123')
        self.record('5', state='interrupted; resume using this job record')
        (self.directory / 'jobs' / 'broken.json').write_text('{')
        write_record(self.directory / 'resource_session.json', dict(
            host=HOST, kind='rustmech_session', username='tester', state='PENDING', job_id='6'))
        self.assertEqual(
            [record['job_id'] for _, record in unfinished_records(self.directory)],
            ['1', '2', '5', '6'],
        )

    def test_purpose_contains_geometry_and_doe_row(self):
        write_record(self.directory / 'request.json', dict(
            settings=dict(structure_name='Gyroid'), row=12))
        _, record = self.record('1', operation='doe_solve')
        self.assertEqual(job_description(record), 'DOE analysis · Gyroid · DOE row 12')

    def test_history_keeps_terminal_jobs_and_recovers_legacy_metadata(self):
        path, record = self.record('1', state='downloaded', operation='preview')
        script = self.directory / 'run.slurm'
        script.write_text('#!/bin/bash\n#SBATCH --time=03:14:00\n', encoding='utf-8')
        os.utime(script, (1700000000, 1700000000))
        self.record('2', state='preparing', job_id='')
        self.assertEqual(job_history(self.directory), [(path, record)])
        self.assertEqual(job_walltime(record), '03:14:00')
        self.assertEqual(job_date(path, record), (datetime.fromtimestamp(1700000000), 'Saved job date'))

    def test_history_includes_resource_allocations_and_molecular_dynamics_segments(self):
        directory = self.directory / 'TRUBA'
        session = dict(host=HOST, kind='rustmech_session', job_id='3', state='released',
                       remote_directory='/arf/scratch/tester/RustMech/' + 'f' * 32,
                       context={'walltime': '04:00:00'})
        write_record(directory / 'resource_history' / 'session.json', session)
        write_record(directory / 'resource_session.json', {**session, 'previous_sessions': [session]})
        md_dir = self.directory / 'ESEN' / 'jobs' / 'test'
        write_record(md_dir / 'job.json', dict(target='remote', job_id='5', state='Running',
                                             name='md.in', walltime='72:00:00',
                                             previous_jobs=[dict(job_id='4', state='TIMEOUT')]))
        records = [record for _, record in job_history(directory)]
        self.assertEqual([record['job_id'] for record in records], ['3', '5', '4'])
        self.assertEqual([job_walltime(record) for record in records], ['04:00:00', '72:00:00', '72:00:00'])

    def test_cancel_history_job_rechecks_the_current_status(self):
        path, pending = self.record('45', state='SUBMITTED')
        key = history_job_key(path, pending)
        auth = object()
        with patch('truba_job_list.cancel_remote') as cancel:
            cancel_history_job(self.directory, key, auth)
            cancel.assert_called_once_with(path, auth)
            write_record(path, dict(pending, state='COMPLETED'))
            cancel_history_job(self.directory, key, auth)
            cancel.assert_called_once()

    def test_elapsed_excludes_queue_time_and_stops_at_completion(self):
        record = dict(submitted_at=10, started_at=70)
        self.assertIsNone(job_elapsed_seconds(record, 'PENDING', 100))
        self.assertEqual(job_elapsed_seconds(record, 'RUNNING', 100), 30)
        self.assertEqual(job_elapsed_seconds(dict(record, finished_at=95), 'DOWNLOADED', 100), 25)
        self.assertIsNone(job_elapsed_seconds(dict(submitted_at=10), 'RUNNING', 100))

    def test_progress_uses_experiment_position_and_parallel_range(self):
        record = dict(experiment_count=3)
        self.assertEqual(job_progress(record, 'PENDING'), '0/3')
        self.assertEqual(job_progress(dict(record, experiment_index=2), 'RUNNING'), '2/3')
        self.assertEqual(job_progress(dict(record, experiment_index=1, experiment_end=2), 'RUNNING'), '1–2/3')
        self.assertEqual(job_progress(record, 'DOWNLOADED'), '3/3')

    def test_jobs_context_menu_targets_clicked_row_after_sorting(self):
        from PySide6.QtCore import QObject, QPoint, QSettings, Qt, Signal
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QWidget
        from truba_jobs_window import TrubaJobsWindow

        class Language(QObject):
            changed = Signal(str)

            def localize_tree(self, widget):
                pass

        class SelectFirstAction(QMenu):
            def exec(self, position):
                return self.actions()[0]

        app = QApplication.instance() or QApplication([])
        parent = QWidget()
        language = Language(parent)
        language.preferences = QSettings(str(self.directory / 'prefs.ini'), QSettings.Format.IniFormat)
        self.addCleanup(parent.close)
        auth = object()
        parent.truba_session = SimpleNamespace(analysis_auth=lambda: auth)
        self.record('200', submitted_at=1700000002)
        self.record('400', submitted_at=1700000003, state='RUNNING|None',
                    started_at=1700000005, experiment_index=2, experiment_count=3)
        self.record('300', submitted_at=1700000001, state='COMPLETED')
        window = TrubaJobsWindow(self.directory, language, parent)
        self.addCleanup(window.close)
        with patch('truba_jobs_window.time', return_value=1700000015):
            window.show()
        app.processEvents()
        window.table.sortItems(4, Qt.SortOrder.AscendingOrder)
        self.assertEqual(window.table.item(2, 5).text(), '00:00:10')
        self.assertEqual(window.table.item(2, 6).text(), '2/3')
        with patch('truba_jobs_window.time', return_value=1700000017):
            window.refresh()
        self.assertEqual(window.table.item(2, 5).text(), '00:00:12')

        header = window.table.horizontalHeader()
        for column in (0, 2):
            point = QPoint(header.sectionViewportPosition(column) + header.sectionSize(column) // 2, 8)
            QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier, point)
        self.assertEqual(header.visualIndex(0), 2)
        self.assertEqual(header.sortIndicatorSection(), 4)
        language.preferences.sync()
        reopened = TrubaJobsWindow(self.directory, language, parent)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.table.horizontalHeader().visualIndex(0), 2)

        window.table.selectRow(2)
        with patch('truba_jobs_window.QMenu', SelectFirstAction), \
                patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes) as confirm, \
                patch('truba_jobs_window.cancel_history_job') as cancel:
            window._job_menu(window.table.visualItemRect(window.table.item(0, 0)).center())
            confirm.assert_not_called()
            window._job_menu(window.table.visualItemRect(window.table.item(1, 0)).center())
            key, future = window.cancellation
            future.result(timeout=2)
            window._poll_cancellation()
            self.assertEqual(key[-1], '200')
            cancel.assert_called_once_with(self.directory, key, auth)


if __name__ == '__main__':
    unittest.main()
