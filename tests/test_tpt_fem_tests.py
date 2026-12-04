"""Analytical reaction, sign and unilateral platen-contact regression tests."""
import numpy as np
import pyvista as pv
import pytest

from model import Settings
from tpt_fem_tests import TestOptions as Options, prepare_mesh, read_curve, solve_case
from tpt_fem_tests import test_executable as binary_path


pytestmark = pytest.mark.skipif(not binary_path().is_file(), reason='tpt-fem material-test binary is not installed')


def solid_mesh(z):
    points = np.meshgrid([0., 1., 2.], [0., 1., 2.], z, indexing='ij')
    return pv.StructuredGrid(*points).cast_to_unstructured_grid()


@pytest.mark.parametrize('mode,sign,poisson', [('compression', -1, 0.), ('tension', 1, 0.), ('platens', -1, .3)])
def test_uniform_prism_force_and_engineering_stress(tmp_path, mode, sign, poisson):
    prepared = prepare_mesh(Settings(size=4, mesh_type='HEX8'), Options(mode, .02, 4, 1000., poisson),
                            solid_mesh([0., 2., 4.]))
    result = solve_case(prepared, tmp_path)
    force_path = tmp_path / result['force_displacement']
    stroke, force = read_curve(force_path, 'displacement_mm', 'force_n')
    _, bottom = read_curve(force_path, 'displacement_mm', 'bottom_reaction_n')
    strain, stress = read_curve(tmp_path / result['stress_strain'], 'engineering_strain', 'engineering_stress_mpa')
    assert stroke == pytest.approx(np.linspace(0., sign * .02, 5))
    assert force == pytest.approx(np.linspace(0., sign * 20., 5))
    assert bottom == pytest.approx(-np.asarray(force))
    assert strain == pytest.approx(np.asarray(stroke) / 4.)
    assert stress == pytest.approx(np.asarray(force) / 4.)
    if mode == 'platens':
        platen = pv.read(tmp_path / 'tpt-fem' / 'top_platen_deformed.stl')
        assert platen.bounds.z_min == pytest.approx(4. - .02)


def test_platen_engages_stepped_specimen_as_gap_closes(tmp_path):
    grid = solid_mesh([0., 1., 1.98, 2.])
    centers = grid.cell_centers().points
    grid = grid.extract_cells(np.flatnonzero((centers[:, 0] < 1.) | (centers[:, 2] < 1.98)))
    prepared = prepare_mesh(Settings(size=2, mesh_type='HEX8'), Options('platens', .08, 8, 1000., .25), grid)
    result = solve_case(prepared, tmp_path)
    stroke, force = read_curve(tmp_path / result['force_displacement'], 'displacement_mm', 'force_n')
    assert force[-1] / stroke[-1] > 1.1 * force[1] / stroke[1]
    mesh = pv.read(tmp_path / result['tpt_fem_vtk'])
    displaced_z = mesh.points[:, 2] + mesh['uz_mm']
    assert np.max(displaced_z) <= 1.92 + 1e-7
    assert np.any(np.isclose(mesh.points[:, 2], 1.98) & np.isclose(displaced_z, 1.92))
