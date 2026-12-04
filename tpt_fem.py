"""Run the pinned tpt-fem CLI against a portable linear-elasticity case."""
import base64
import os
from pathlib import Path
import re
import subprocess


REVISION = '366512b3cf1dd4a59dcb2f3a1ed6874eb3e72eb3'
VERSION = 'tpt-fem 0.2.0'
INSTALL_DIR = f'.local/share/RustMech/tpt-fem/{REVISION}'


def executable():
    root = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'RustMech' if os.name == 'nt' else Path.home() / '.local/share/RustMech'
    return root / 'tpt-fem' / REVISION / ('tpt-fem.exe' if os.name == 'nt' else 'tpt-fem')


def check_binary(binary):
    if not binary.is_file():
        raise RuntimeError(f'tpt-fem is missing at {binary}.')
    subprocess.run([str(binary.resolve()), 'elasticity', '--help'], check=True, capture_output=True,
                   timeout=10, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def case_paths(data):
    import tomllib

    config = tomllib.loads(data.decode('utf-8'))
    if config.get('problem', {}).get('type') != 'elasticity':
        raise ValueError('Set problem.type to "elasticity".')
    mesh = config.get('mesh', {}).get('file')
    vtk = config.get('output', {}).get('vtk')
    for path, extension in ((vtk, 'vtk'), (mesh, 'msh')):
        if path is None and extension == 'msh':
            continue
        if not isinstance(path, str) or not re.fullmatch(rf'[A-Za-z0-9_-][A-Za-z0-9_.-]*\.{extension}', path):
            raise ValueError(f'Use a plain .{extension} filename in the case directory.')
    return mesh, vtk


def make_request(config):
    data = config.read_bytes()
    mesh, _ = case_paths(data)
    mesh_data = base64.b64encode(config.with_name(mesh).read_bytes()).decode('ascii') if mesh else None
    return dict(operation='tpt_fem_solve', config=base64.b64encode(data).decode('ascii'), mesh=mesh_data)


def solve(request, output):
    data = base64.b64decode(request['config'], validate=True)
    mesh, vtk = case_paths(data)
    encoded_mesh = request.get('mesh')
    if (mesh is None) != (encoded_mesh is None):
        raise ValueError('The mesh payload must match mesh.file in the TOML case.')
    binary = executable()
    check_binary(binary)
    output = output.resolve()
    case = output / 'tpt-fem'
    case.mkdir(parents=True)
    (case / 'problem.toml').write_bytes(data)
    if mesh:
        (case / mesh).write_bytes(base64.b64decode(encoded_mesh, validate=True))
    log = case / 'solver.log'
    with log.open('wb') as stream:
        process = subprocess.run([str(binary.resolve()), 'elasticity', 'problem.toml'],
                                 cwd=case, stdout=stream, stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    vtk_path = case / vtk
    if process.returncode or not vtk_path.is_file() or not vtk_path.stat().st_size:
        detail = log.read_text(encoding='utf-8', errors='replace')[-2000:].strip()
        raise RuntimeError(f'tpt-fem gave no usable result (exit {process.returncode}). {detail}')
    return dict(tpt_fem_vtk=f'{case.name}/{vtk}', tpt_fem_log=f'{case.name}/{log.name}',
                tpt_fem_revision=REVISION)
