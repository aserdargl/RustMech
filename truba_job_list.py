"""Saved TRUBA requests and automatic tracking of background analyses."""
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re

from PySide6.QtCore import QThread, Signal

from truba_jobs import HOST, SLURM_STARTED_STATES, SLURM_TERMINAL_STATES, cancel_remote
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
QUEUED = {'SUBMITTED', 'SUBMITTING', 'PENDING', 'QUEUED', 'CONFIGURING',
          'REQUEUED', 'REQUEUE_HOLD', 'REQUEUE_FED', 'RESV_DEL_HOLD'}
STOPPABLE = QUEUED | SLURM_STARTED_STATES
MONITORED_ANALYSES = {'mechanical', 'fft_solve', 'peridynamic_solve', 'flow_solve', 'thermal_solve', 'mpm_solve',
                      'convergence_level', 'doe_solve', 'learning_train', 'tpt_fem_solve', 'tpt_fem_test'}


def job_state(record):
    state = str(record.get('state', '')).upper().partition('|')[0].split()
    return state[0].rstrip('+') if state else ''


def history_job_key(path, record):
    return str(path), record.get('remote_directory'), str(record['job_id'])


def history_job_state(record):
    state = job_state({'state': record.get('terminal_state') or record.get('state') or ''})
    if state == 'SESSION':
        return 'RUNNING' if record['state'].startswith('session · running') else 'QUEUED'
    return state


def can_cancel_history_job(record):
    return history_job_state(record) in STOPPABLE and not record.get('cancel_requested')


def cancel_history_job(directory, key, auth):
    # The modal confirmation and background refresh can outlive the selected row.
    for path, record in job_history(directory):
        if history_job_key(path, record) != key or not can_cancel_history_job(record):
            continue
        if record.get('kind') == 'rustmech_session':
            from truba_handover import release_job_allocation
            release_job_allocation(record, auth)
        elif record.get('kind') == 'esen':
            from esen_jobs import cancel_esen_job
            cancel_esen_job(path.parent, record['job_id'], auth)
        else:
            cancel_remote(path, auth)
        return True
    return False


def terminal_record(record):
    state = job_state(record)
    return state in TERMINAL


def tracked_analysis(record):
    return bool(record.get('background') or record.get('detached'))


def _read_records(paths):
    for path in paths:
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            yield path, record


def unfinished_records(directory, *, include_background_history=False, include_analysis_history=False):
    paths = sorted((directory / 'jobs').glob('*.json'))
    paths.append(directory / 'resource_session.json')
    return [(path, record) for path, record in _read_records(paths) if record.get('host') == HOST
            and (not terminal_record(record) or (include_background_history and tracked_analysis(record))
                 or (include_analysis_history and record.get('operation') in MONITORED_ANALYSES))]


def job_history(directory):
    """Read confirmed jobs, including terminal records and separate ESEN submissions."""
    result = []
    sessions = {}

    def add_session(path, record):
        if isinstance(record, dict) and record.get('host') == HOST and record.get('job_id'):
            key = record.get('remote_directory') or (record.get('username'), record['job_id'])
            sessions[key] = path, record

    for path, record in _read_records(sorted((directory / 'jobs').glob('*.json'))):
        if record.get('host') == HOST and record.get('job_id'):
            result.append((path, record))
            session = record.get('session')
            # Old analysis records may be the last surviving copy of their allocation.
            if isinstance(session, dict):
                add_session(path, session)
    for path, record in _read_records(sorted((directory / 'resource_history').glob('*.json'))):
        add_session(path, record)
    for path, record in _read_records((directory / 'resource_session.json', directory / 'resource_successor.json')):
        for previous in record.get('previous_sessions') or ():
            add_session(path, previous)
        add_session(path, record)
    result.extend(sessions.values())
    for path, record in _read_records(sorted((directory.parent / 'ESEN' / 'jobs').glob('*/job.json'))):
        if record.get('target') != 'remote' or not record.get('job_id'):
            continue
        record = {**record, 'kind': 'esen', 'local_directory': str(path.parent)}
        result.append((path, record))
        for previous in record.get('previous_jobs') or ():
            if isinstance(previous, dict) and previous.get('job_id'):
                result.append((path, {**record, 'slurm': {}, 'elapsed_seconds': None, **previous}))
    return result


def _job_input(record, name):
    directory = record.get('local_directory')
    return Path(directory) / name if isinstance(directory, str) and directory else None


def _job_script(record):
    name = record.get('script_name') or 'run.slurm'
    return _job_input(record, Path(name).name) if isinstance(name, str) else None


def job_walltime(record):
    context = record.get('context')
    value = context.get('walltime') if isinstance(context, dict) else record.get('walltime')
    if isinstance(value, str) and value:
        return value
    script = _job_script(record)
    if script is not None:
        try:
            with script.open(encoding='utf-8-sig') as lines:
                for line in lines:
                    match = re.match(r'^\s*#SBATCH\s+(?:--time(?:=|\s+)|-t\s+)([0-9:-]+)(?=\s|$)', line)
                    if match:
                        return match[1]
        except (OSError, UnicodeError):
            pass
    request = _job_input(record, 'request.json')
    if request is not None:
        for _, payload in _read_records((request,)):
            context = payload.get('remote_context')
            if isinstance(context, dict) and isinstance(context.get('walltime'), str):
                return context['walltime']
    return ''


def job_date(path, record):
    """Return local display time, using staging files for older jobs where possible."""
    value = record.get('submitted_at')
    try:
        if type(value) in (float, int):
            return datetime.fromtimestamp(value), 'Submission date'
        if record.get('created'):
            return datetime.fromisoformat(record['created']).astimezone(), 'Job creation date'
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    for candidate in (_job_script(record), _job_input(record, 'request.json'), path):
        if candidate is not None:
            try:
                return datetime.fromtimestamp(candidate.stat().st_mtime), 'Saved job date'
            except (OSError, ValueError, OverflowError):
                continue
    return None, ''


def job_elapsed_seconds(record, state, now):
    if state in QUEUED:
        return None
    start = record.get('started_at')
    end = record.get('finished_at')
    elapsed = record.get('elapsed_seconds')
    if record.get('kind') == 'esen':
        start_text = (record.get('slurm') or {}).get('start')
        if isinstance(start_text, str):
            try:
                start = datetime.fromisoformat(start_text).replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                pass
    if state in SLURM_STARTED_STATES and end is None:
        end = now
    if all(type(timestamp) in (float, int) and math.isfinite(timestamp) for timestamp in (start, end)):
        return max(0, int(end - start))
    return elapsed if type(elapsed) is int and elapsed >= 0 else None


def job_progress(record, state):
    total = record.get('experiment_count')
    if type(total) is not int or total < 1:
        return '—'
    first = record.get('experiment_index')
    if type(first) is not int or not 1 <= first <= total:
        return f'{total if state in {"COMPLETED", "DOWNLOADED"} else 0}/{total}'
    last = record.get('experiment_end')
    batch_size = record.get('experiment_batch_size')
    if type(batch_size) is int and batch_size > 1:
        last = first + batch_size - 1
    number = f'{first}–{last}' if type(last) is int and first < last <= total else str(first)
    return f'{number}/{total}'


def job_description(record, *, include_progress=True):
    if record.get('kind') == 'esen':
        return 'Molecular Dynamics' + (f" · {record['name']}" if record.get('name') else '')
    if record.get('kind') == 'rustmech_session':
        context = record.get('context', {})
        return f"Resource session · {context.get('cores', '?')} CPUs · {context.get('memory_mb', '?')} MiB"
    label = OPERATIONS.get(record.get('operation'), record.get('operation') or 'Mechanical analysis (Kratos)')
    if record.get('experiment_count'):
        progress = job_progress(record, history_job_state(record)) if include_progress and record.get('experiment_index') else ''
        label = f'DoE {progress} · {label}' if progress else f'DoE · {label}'
    if 'geometry_name' in record:
        geometry = record['geometry_name']
        return f'{label} · {geometry}' if geometry else label
    # Older job records store identifying details only in the original request.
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
