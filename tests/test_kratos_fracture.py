"""Verify the damage stopping rule and workbook against the native Kratos runtime."""

from dataclasses import replace
import json

from openpyxl import load_workbook
import pytest

from kratos_backend import LocalKratosBackend
from local_kratos import local_kratos_python
from mechanical_analysis import run_analysis
from model import Settings, validate_material
from solver_api import KRATOS_CAPABILITIES, MAPDL_CAPABILITIES
from standard_tests import apply_profile, profile
from tools.truba.kratos_fracture import DAMAGE_MODEL, fracture_event
from tools.verify_kratos_pipeline import cube_mesh


def test_fracture_requires_damage_and_an_observed_force_drop():
    settings = {"fracture_damage_threshold": .90, "fracture_residual_force_ratio": .20}
    step = {"maximum_damage": .99, "top_reaction": -1., "top_displacement": -.2, "time": .5}
    assert fracture_event(step, 0., 1, settings, -1.) is None
    assert fracture_event(step, 2., 2, settings, -1.) is None
    assert fracture_event({**step, "maximum_damage": .1}, 10., 2, settings, -1.) is None
    assert fracture_event(step, 10., 2, settings, -1.)["fracture_force_N"] == 1.
    assert validate_material(Settings(material_model=DAMAGE_MODEL))
    assert MAPDL_CAPABILITIES.validate(Settings(material_model=DAMAGE_MODEL))
    assert KRATOS_CAPABILITIES.validate(Settings(material_model=DAMAGE_MODEL, loading_mode="force"))


@pytest.mark.parametrize("mode", ["compression", "tension", "travel_limit"])
def test_kratos_damage_results_and_workbook(tmp_path, mode):
    if local_kratos_python() is None:
        pytest.skip("RustMech Kratos runtime is not installed")
    settings = Settings(
        size=1., cell_size=1., mesh_type="HEX8", compression=.03, substeps=32, cores=2,
        solver_backend="kratos", kratos_contact_method="penalty", loading_mode="displacement",
        self_contact_mode="disabled", material_model=DAMAGE_MODEL, young_modulus=1000., poisson_ratio=0.,
        damage_tensile_strength=1., damage_compressive_strength=2.,
        damage_tensile_energy=.002, damage_compressive_energy=.004,
    )
    if mode == "tension":
        settings = replace(apply_profile(settings, "astm_e8_subsize"), mesh_resolution=.65,
                           compression=1., damage_tensile_energy=.12)
        # Constant-section verification coupon spanning the existing virtual extensometer.
        mesh = cube_mesh(subdivisions=1)
        mesh.grid.points *= [1., 1., settings.size]
    else:
        mesh = cube_mesh(subdivisions=2)
        if mode == "travel_limit":
            settings = replace(settings, compression=.001, substeps=4)
    folder = tmp_path / "Mechanical result"
    run_analysis(settings, mesh, LocalKratosBackend(), images=False, result_folder=folder)
    report = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    assert report["status"] == "completed"
    assert report["graphs"]["completed"] is True
    fracture = report["fracture"]
    workbook = load_workbook(folder / "Sonuclar.xlsx", read_only=True)
    try:
        metrics = dict(workbook["Özet"].values)
    finally:
        workbook.close()
    if mode == "travel_limit":
        assert fracture == {"outcome": "travel_limit_reached"}
        assert metrics["Fracture outcome"] == "travel_limit_reached"
        assert "Force at fracture (N)" not in metrics
        return
    assert fracture["outcome"] == "criterion_reached"
    assert 0 < fracture["fracture_actuator_displacement_mm"] < settings.compression
    assert 0 <= fracture["fracture_force_N"] <= settings.fracture_residual_force_ratio * fracture["peak_force_N"]
    assert fracture["maximum_damage"] >= settings.fracture_damage_threshold
    assert metrics["Force at fracture (N)"] == pytest.approx(fracture["fracture_force_N"])
    assert metrics["Actuator travel at fracture (mm)"] == pytest.approx(fracture["fracture_actuator_displacement_mm"])
    if mode == "tension":
        assert metrics["Gauge extension at fracture (mm)"] == pytest.approx(
            fracture["fracture_actuator_displacement_mm"] * profile(settings).gauge_length / settings.size)
