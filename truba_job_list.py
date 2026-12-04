"""Saved TRUBA requests and automatic tracking of background analyses."""
import json

from PySide6.QtCore import QThread, Signal

from truba_jobs import HOST, SLURM_TERMINAL_STATES
from truba_remote import sync_background_analysis


OPERATIONS = {
    'probe': 'Runtime capability check', 'prepare': 'Remote runtime setup',
    'preview': 'Mesh preview', 'surface': 'Surface generation',
    'mechanical': 'Mechanical analysis', 'convergence_level': 'Mesh convergence',
    'fft_solve': 'FFT Homogenization',
    'peridynamic_solve': 'Peridynamic TPMS compression',
    'doe_mesh': 'DOE mesh generation', 'doe_solve': 'DOE analysis',
    'flow_export': 'Flow export', 'flow_solve': 'Flow analysis',
    'thermal_export': 'Thermal export', 'thermal_solve': 'Thermal analysis',
    'mpm_solve': 'MPM compression',
    'learning_train': 'Model training',
    'tpt_fem_solve': 'tpt-fem linear elasticity',
    'tpt_fem_test': 'tpt-fem material test',
}
TERMINAL = SLURM_TERMINAL_STATES | {'DOWNLOADED', 'RELEASED', 'ENDED'}
MONITORED_ANALYSES = {'mechanical', 'fft_solve', 'peridynamic_solve', 'flow_solve', 'thermal_solve', 'mpm_solve',
                      'convergence_level', 'doe_solve', 'learning_train', 'tpt_fem_solve', 'tpt_fem_test'}


def terminal_record(record):
    state = str(record.get('state', '')).upper().split('|')[0].split()
    return bool(state and state[0].rstrip('+') in TERMINAL)


def tracked_analysis(record):
    return bool(record.get('background') or record.get('detached'))


def unfinished_records(directory, *, include_background_history=False, include_analysis_history=False):
    paths = sorted((directory / 'jobs').glob('*.json'))
    paths.append(directory / 'resource_session.json')
    result = []
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(record, dict) or record.get('host') != HOST:
                continue
            if (not terminal_record(record) or (include_background_history and tracked_analysis(record))
                    or (include_analysis_history and record.get('operation') in MONITORED_ANALYSES)):
                result.append((path, record))
        except (OSError, ValueError, IndexError):
            continue
    return result


def job_description(record):
    if record.get('kind') == 'rustmech_session':
        context = record.get('context', {})
        return f"Resource session · {context.get('cores', '?')} CPUs · {context.get('memory_mb', '?')} MiB"
    label = OPERATIONS.get(record.get('operation'), record.get('operation') or 'Mechanical analysis (Kratos)')
    if record.get('experiment_count'):
        number = record.get('experiment_index')
        if number and record.get('experiment_batch_size', 1) > 1:
            number = f"{number}–{number + record['experiment_batch_size'] - 1}"
        elif number and record.get('experiment_end', number) > number:
            number = f"{number}–{record['experiment_end']}"
        label = f"DoE {number}/{record['experiment_count']} · {label}" if number else f"DoE · {label}"
    if 'geometry_name' in record:
        geometry = record['geometry_name']
        return f'{label} · {geometry}' if geometry else label
    # Older job records store identifying details only in the original request.
    from pathlib import Path
    try:
        request = json.loads((Path(record['local_directory']) / 'request.json').read_text(encoding='utf-8'))
        settings = request.get('settings', {})
        geometry = settings.get('imported_geometry_name') or settings.get('structure_name')
        if geometry:
            label += ' · ' + str(geometry)
        if request.get('row') is not None:
            label += f" · DOE row {request['row']}"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return label


def background_status(record):
    stage = record.get('state', '')
    state = stage.partition('|')[0].upper().rstrip('+')
    return {
        'PREPARING': 'Uploading analysis inputs…',
        'SUBMITTING': 'Submitting analysis to TRUBA…',
        'SUBMITTED': 'Analysis submitted · waiting for Slurm',
        'PENDING': 'Analysis queued',
        'CONFIGURING': 'Slurm is preparing resources…',
        'RUNNING': 'Analysis started and running',
        'COMPLETING': 'Analysis is finishing…',
        'DOWNLOADING': 'Downloading results…',
        'DOWNLOADED': 'Analysis complete · results downloaded',
    }.get(state, stage or 'Preparing analysis…')


class BackgroundJobSync(QThread):
    updated = Signal(dict, object)

    def __init__(self, records, auth, parent):
        super().__init__(parent)
        self.records, self.auth = records, auth

    def run(self):
        try:
            for path, record in self.records:
                if self.isInterruptionRequested():
                    break
                try:
                    result = sync_background_analysis(record, self.auth)
                except Exception:
                    result = None  # Leave the durable record eligible on the next poll.
                try:
                    current = json.loads(path.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    continue
                if current != record or result is not None:
                    self.updated.emit(current, result)
        finally:
            self.auth = None
