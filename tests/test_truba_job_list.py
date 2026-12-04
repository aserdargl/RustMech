"""Discovery and descriptions of saved TRUBA jobs."""
from datetime import datetime
import os
import tempfile
import unittest
from pathlib import Path

from truba_jobs import HOST, write_record
from truba_job_list import job_date, job_description, job_history, job_walltime, unfinished_records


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


if __name__ == '__main__':
    unittest.main()
