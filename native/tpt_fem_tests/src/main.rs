//! Displacement-controlled material tests with tpt-fem's elastic stiffness.
mod test_solver;

use serde::Deserialize;
use std::error::Error;
use std::fs::File;
use std::io::{BufReader, BufWriter, Write};
use std::path::Path;
use test_solver::{solve_test, Mode};
use tpt_fem_io_vtk::{write_vtk_with_data, PointData};
use tpt_fem_mesh::{CellType, Element, Mesh, Node};

#[derive(Deserialize)]
struct Case {
    mode: Mode,
    travel_mm: f64,
    steps: usize,
    young_mpa: f64,
    poisson: f64,
    area_mm2: f64,
    planes_mm: [f64; 2],
    #[serde(default)]
    platen_friction: [f64; 2],
    element: String,
    points: Vec<[f64; 3]>,
    cells: Vec<Vec<usize>>,
}

impl Case {
    fn validate(&self) -> Result<CellType, Box<dyn Error>> {
        let length = self.planes_mm[1] - self.planes_mm[0];
        if !(length.is_finite()
            && length > 0.0
            && self.travel_mm.is_finite()
            && self.travel_mm > 0.0
            && (self.mode == Mode::Tension || self.travel_mm < length)
            && self.area_mm2.is_finite()
            && self.area_mm2 > 0.0
            && self.young_mpa.is_finite()
            && self.young_mpa > 0.0
            && self.poisson > -1.0
            && self.poisson < 0.5
            && (1..=200).contains(&self.steps))
        {
            return Err(
                "Invalid test travel, step count, material, reference area or fixture spacing"
                    .into(),
            );
        }
        if !self
            .platen_friction
            .iter()
            .all(|mu| (0.0..=2.0).contains(mu))
        {
            return Err(
                "Lower and upper platen friction coefficients must be between 0 and 2".into(),
            );
        }
        let cell =
            match self.element.as_str() {
                "TET4" => CellType::Tet,
                "HEX8" => CellType::Hex,
                "TET10" if self.mode != Mode::Platens => CellType::Tet10,
                "HEX20" if self.mode != Mode::Platens => CellType::Hex20,
                _ => return Err(
                    "Use TET4/HEX8 for platen contact or TET4/TET10/HEX8/HEX20 for bonded fixtures"
                        .into(),
                ),
            };
        if self.points.is_empty()
            || self.cells.is_empty()
            || self.points.iter().flatten().any(|v| !v.is_finite())
            || self.cells.iter().any(|nodes| {
                nodes.len() != cell.node_count() || nodes.iter().any(|&n| n >= self.points.len())
            })
        {
            return Err("Invalid solid mesh".into());
        }
        Ok(cell)
    }
}

fn run(case: Case) -> Result<(), Box<dyn Error>> {
    let cell_type = case.validate()?;
    let mesh = Mesh {
        nodes: case
            .points
            .into_iter()
            .enumerate()
            .map(|(id, coords)| Node {
                id,
                coords: coords.to_vec(),
                region: None,
            })
            .collect(),
        elements: case
            .cells
            .into_iter()
            .enumerate()
            .map(|(id, nodes)| Element {
                id,
                cell_type,
                nodes,
                region: None,
            })
            .collect(),
    };
    let length = case.planes_mm[1] - case.planes_mm[0];
    let mut force = BufWriter::new(File::create("force_displacement.csv")?);
    let mut stress = BufWriter::new(File::create("stress_strain.csv")?);
    writeln!(force, "step,displacement_mm,force_n,bottom_reaction_n")?;
    writeln!(stress, "step,engineering_strain,engineering_stress_mpa")?;
    writeln!(force, "0,0,0,0")?;
    writeln!(stress, "0,0,0")?;

    let displacement = solve_test(
        &mesh,
        case.mode,
        case.planes_mm,
        case.young_mpa,
        case.poisson,
        case.travel_mm,
        case.steps,
        case.platen_friction,
        |step, stroke, top, bottom| {
            println!(
                "Step {step}/{}: displacement {stroke:.6e} mm, force {top:.6e} N",
                case.steps
            );
            writeln!(force, "{step},{stroke:.15e},{top:.15e},{bottom:.15e}")?;
            writeln!(
                stress,
                "{step},{:.15e},{:.15e}",
                stroke / length,
                top / case.area_mm2
            )?;
            Ok(())
        },
    )?;
    force.flush()?;
    stress.flush()?;
    let data = ["ux_mm", "uy_mm", "uz_mm"]
        .into_iter()
        .enumerate()
        .map(|(component, name)| {
            PointData::new(
                name,
                displacement.chunks_exact(3).map(|u| u[component]).collect(),
            )
        })
        .collect::<Vec<_>>();
    write_vtk_with_data(&mesh, &data, Path::new("displacement.vtk"))?;
    Ok(())
}

fn main() -> Result<(), Box<dyn Error>> {
    let arg = std::env::args_os()
        .nth(1)
        .ok_or("Usage: rustmech-tpt-fem-tests case.json")?;
    if arg == "--version" {
        println!("rustmech-tpt-fem-tests {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
    run(serde_json::from_reader(BufReader::new(File::open(arg)?))?)
}
