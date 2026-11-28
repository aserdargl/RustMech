"""Shared calibration and stopping rule for the Kratos damage material."""

from math import isfinite


DAMAGE_MODEL = "tension_compression_damage"
DAMAGE_LAW = "SmallStrainDplusDminusDamageRankineVonMises3D"
FORCE_FLOOR_N = 1e-9
STRENGTH_ENERGY_FIELDS = (
    "damage_tensile_strength", "damage_compressive_strength",
    "damage_tensile_energy", "damage_compressive_energy",
)
DAMAGE_FIELDS = (*STRENGTH_ENERGY_FIELDS, "fracture_damage_threshold", "fracture_residual_force_ratio")


def fracture_event(last, peak, step_number, settings, load_sign):
    """Evaluate the latest converged point against the preceding specimen peak."""
    damage = last["maximum_damage"]
    if damage < settings["fracture_damage_threshold"]:
        return None
    force = load_sign * last["top_reaction"]
    if peak <= FORCE_FLOOR_N or not -FORCE_FLOOR_N <= force <= peak * settings["fracture_residual_force_ratio"]:
        return None
    force = max(0., force)
    displacement = load_sign * last["top_displacement"]
    if not all(map(isfinite, (force, peak, displacement, damage))) or displacement <= 0:
        return None
    return {"step": step_number, "load_factor": last["time"], "fracture_force_N": force,
            "fracture_actuator_displacement_mm": displacement, "peak_force_N": peak,
            "maximum_damage": damage, "residual_force_ratio": force / peak}
