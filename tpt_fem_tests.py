"""Prepare Model specimens and run the tpt-fem mechanical test executable."""
import base64
from concurrent.futures import CancelledError
import csv
from dataclasses import asdict, dataclass
import gzip
import json
from math import isfinite
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from tpt_fem import executable


TEST_PROGRAM = 'rustmech-tpt-fem-tests'
TEST_VERSION = '0.2.0'
FORCE_CURVE = 'force_displacement.csv'
STRESS_CURVE = 'stress_strain.csv'
PLATEN_FILES = ('bottom_platen.stl', 'top_platen_deformed.stl')
MODES = {'compression': 'Bonded compression', 'tension': 'Tension', 'platens': 'Platen compression'}


def platen_friction(settings):
    """Resolve the effective lower and upper coefficients from Model."""
    types = settings.bottom_platen_contact, settings.top_platen_contact
    if any(mode not in ('frictional', 'frictionless') for mode in types):
        raise ValueError('Select frictional or frictionless contact for both platens in Model.')
    coefficients = settings.bottom_platen_friction_coeff, settings.top_platen_friction_coeff
    effective = tuple(mu if mode == 'frictional' else 0. for mu, mode in zip(coefficients, types))
    if any(not isfinite(mu) or not 0. <= mu <= 2. for mu in effective):
        raise ValueError('Lower and upper platen friction coefficients must be between 0 and 2.')
    return effective


@dataclass(frozen=True)
class TestOptions:
    mode: str
    travel_mm: float
    steps: int
    young_mpa: float
    poisson: float
    area_mm2: float = 0.0

    def validate(self, settings):
        if self.mode not in MODES:
            raise ValueError('Choose a supported tpt-fem test.')
        if settings.test_profile == 'iso178_preferred':
            raise ValueError('Choose a Model specimen for compression or tension. Three-point flexure uses different fixtures.')
        if self.mode != 'tension' and settings.test_profile == 'astm_e8_subsize':
            raise ValueError('Select tension for the ASTM tensile specimen.')
        if self.mode == 'tension' and settings.test_profile == 'iso13314_cube':
            raise ValueError('Select a compression test for the ISO compression specimen.')
        if self.mode == 'platens':
            if settings.mesh_type not in {'HEX8', 'TET4'}:
                raise ValueError('Select HEX8 or TET4 in Model for platen contact.')
            platen_friction(settings)
        if settings.mesh_type not in {'HEX8', 'TET4', 'HEX20', 'TET10'}:
            raise ValueError('tpt-fem tests support HEX8, HEX20, TET4 and TET10.')
        if not (isfinite(self.travel_mm) and self.travel_mm > 0
                and (self.mode == 'tension' or self.travel_mm < settings.size)
                and type(self.steps) is int and 1 <= self.steps <= 200
                and isfinite(self.young_mpa) and self.young_mpa > 0
                and -1 < self.poisson < .5
                and isfinite(self.area_mm2) and self.area_mm2 >= 0):
            raise ValueError('Check the test travel, increments, elastic properties and reference area.')


def test_executable():
    return executable().parent / TEST_VERSION / (TEST_PROGRAM + ('.exe' if os.name == 'nt' else ''))


def check_test_binary(binary=None):
    binary = test_executable() if binary is None else Path(binary)
    if not binary.is_file():
        raise RuntimeError(f'The tpt-fem test executable is missing at {binary}.')
    completed = subprocess.run([str(binary.resolve()), '--version'], check=True, capture_output=True,
                               text=True, timeout=10, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if completed.stdout.strip() != f'{TEST_PROGRAM} {TEST_VERSION}':
        raise RuntimeError(f'This test requires {TEST_PROGRAM} {TEST_VERSION}.')


def prepare_test(settings, options, *, on_progress=None):
    from mesh_engine import generate_volume_mesh

    options.validate(settings)
    mesh = generate_volume_mesh(settings, on_progress=on_progress)
    if mesh.solve_errors:
        raise ValueError('\n'.join(mesh.solve_errors))
    return prepare_mesh(settings, options, mesh.grid)


def prepare_mesh(settings, options, grid):
    import numpy as np
    from pyvista import CellType

    from standard_tests import profile

    options.validate(settings)
    cell_types = {'HEX8': CellType.HEXAHEDRON, 'HEX20': CellType.QUADRATIC_HEXAHEDRON,
                  'TET4': CellType.TETRA, 'TET10': CellType.QUADRATIC_TETRA}
    cells = grid.cells_dict.get(cell_types[settings.mesh_type])
    if cells is None or len(cells) != grid.n_cells or not grid.n_cells:
        raise ValueError('The solid mesh does not match the selected tpt-fem element type.')
    points = np.array(grid.points, dtype=np.float64, copy=True)
    tolerance = max(settings.size * 1e-6, 1e-8)
    for plane in (0., settings.size):
        close = np.abs(points[:, 2] - plane) <= tolerance
        points[close, 2] = plane
    nominal = profile(settings)
    width, depth = np.ptp(points[:, :2], axis=0)
    area = options.area_mm2
    area_basis = 'user reference area'
    if not area:
        if nominal and nominal.kind == 'tension':
            area = nominal.gauge_width * nominal.dimensions[1]
            area_basis = 'nominal gauge cross-section'
        else:
            area = float(width * depth)
            area_basis = 'initial specimen bounding cross-section'

    parameters = {**asdict(options), 'area_mm2': area, 'planes_mm': [0., settings.size],
                  'element': settings.mesh_type}
    if options.mode == 'platens':
        parameters['platen_friction'] = platen_friction(settings)
    statement = {**parameters, 'reference_area_basis': area_basis,
                 'strain_basis': 'signed fixture displacement / initial fixture separation',
                 'fixture': 'rigid unilateral contact with Coulomb friction' if options.mode == 'platens' else 'bonded end faces',
                 'material': 'small-strain isotropic linear elasticity', 'material_name': settings.material_name,
                 'force_sign': 'positive for tension'}
    if options.mode == 'platens':
        lower, upper = parameters['platen_friction']
        statement['platen_friction'] = dict(lower=lower, upper=upper)
    data = json.dumps({**parameters, 'points': points.tolist(), 'cells': cells.tolist()},
                      separators=(',', ':'), allow_nan=False).encode('utf-8')
    fixture_data = {}
    if options.mode == 'platens':
        from mechanical_results import make_compression_platens

        bottom, top = make_compression_platens(settings.size, -options.travel_mm, grid.bounds[:4])
        with TemporaryDirectory(prefix='rustmech-platens-') as scratch:
            for file, surface in zip(PLATEN_FILES, (bottom, top)):
                path = Path(scratch) / file
                surface.save(path)
                fixture_data[file] = base64.b64encode(path.read_bytes()).decode('ascii')
    return dict(native_case=base64.b64encode(gzip.compress(data, compresslevel=3)).decode('ascii'),
                statement=statement, fixtures=fixture_data)


def solve_case(prepared, output, *, on_progress=None):
    binary = test_executable()
    check_test_binary(binary)
    case = Path(output).resolve() / 'tpt-fem'
    case.mkdir(parents=True)
    statement = prepared['statement']
    (case / 'analysis.json').write_text(json.dumps(statement, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    encoded = base64.b64decode(prepared['native_case'], validate=True)
    (case / 'case.json').write_bytes(gzip.decompress(encoded))
    if on_progress:
        on_progress(f"Running tpt-fem {MODES[statement['mode']].lower()}")
    log = case / 'solver.log'
    with log.open('wb') as stream:
        completed = subprocess.run([str(binary.resolve()), 'case.json'], cwd=case, stdout=stream,
                                   stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    files = ('displacement.vtk', FORCE_CURVE, STRESS_CURVE)
    if completed.returncode or any(not (case / file).is_file() for file in files):
        tail = log.read_text(encoding='utf-8', errors='replace')[-2000:].strip()
        raise RuntimeError(f'tpt-fem test failed (exit {completed.returncode}). {tail}')
    if statement['mode'] == 'platens':
        for file in PLATEN_FILES:
            (case / file).write_bytes(base64.b64decode(prepared['fixtures'][file], validate=True))
    return dict(tpt_fem_vtk='tpt-fem/displacement.vtk', tpt_fem_log='tpt-fem/solver.log',
                force_displacement=f'tpt-fem/{FORCE_CURVE}', stress_strain=f'tpt-fem/{STRESS_CURVE}',
                test_summary='tpt-fem/analysis.json')


def run_test(settings, options, output):
    return solve_case(prepare_test(settings, options), output)


def run_remote_test(settings, options, context, remote_auth=None, job_marker=None, *, directory):
    from truba_remote import run_remote_operation

    def check_cancelled(stage):
        if job_marker and Path(job_marker).with_suffix('.cancel').exists():
            raise CancelledError('Stopped preparing the specimen mesh.')

    check_cancelled('')
    prepared = prepare_test(settings, options, on_progress=check_cancelled)
    check_cancelled('')
    request = dict(operation='tpt_fem_test', test_case=prepared)
    return run_remote_operation(request, context, remote_auth, job_marker, directory=directory)


run_remote_test.remote_job_target = True


def read_curve(path, x_column, y_column):
    with Path(path).open(encoding='utf-8', newline='') as stream:
        rows = list(csv.DictReader(stream))
    return ([float(row[x_column]) for row in rows], [float(row[y_column]) for row in rows])
