"""Discovery and descriptions of saved TRUBA jobs."""
import tempfile
import unittest
from pathlib import Path

from truba_jobs import HOST, write_record
from truba_job_list import unfinished_records, job_description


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


if __name__ == '__main__':
    unittest.main()
