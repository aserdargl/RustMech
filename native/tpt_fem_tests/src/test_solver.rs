use serde::Deserialize;
use std::error::Error;
use std::io;
use tpt_fem_assembly::{reduce_system, try_assemble, ReducedSystem};
use tpt_fem_elasticity::{elasticity_element_matrix, ElasticModel};
use tpt_fem_mesh::Mesh;
use tpt_fem_sparse::{solve_cg, CgOptions, Coo, Csr};

mod friction;

#[derive(Clone, Copy, Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    Compression,
    Tension,
    Platens,
}

#[derive(Clone, Copy, PartialEq)]
enum Contact {
    Free,
    Lower,
    Upper,
}

fn prescribed(
    k: &Coo,
    rhs: &[f64],
    conditions: &[(usize, f64)],
) -> Result<Vec<f64>, Box<dyn Error>> {
    let reduced = reduce_system(k, rhs, conditions);
    expand_solution(&reduced, &reduced.fred, conditions, rhs.len())
}

fn expand_solution(
    reduced: &ReducedSystem,
    rhs: &[f64],
    conditions: &[(usize, f64)],
    size: usize,
) -> Result<Vec<f64>, Box<dyn Error>> {
    let mut u = vec![0.0; size];
    for &(index, value) in conditions {
        u[index] = value;
    }
    if !reduced.free.is_empty() {
        let solution = solve_cg(&reduced.kred, rhs, &CgOptions::default())?;
        for (&index, value) in reduced.free.iter().zip(solution.x) {
            u[index] = value;
        }
    }
    if u.iter().any(|value| !value.is_finite()) {
        return Err("The elastic solve returned nonfinite displacements".into());
    }
    Ok(u)
}

fn axial_reactions(reaction: &[f64], contacts: &[Contact]) -> [f64; 2] {
    let mut forces = [0.0; 2];
    for (index, contact) in contacts.iter().enumerate() {
        match contact {
            Contact::Lower => forces[0] += reaction[index * 3 + 2],
            Contact::Upper => forces[1] += reaction[index * 3 + 2],
            Contact::Free => (),
        }
    }
    forces
}

fn lateral_anchors(mesh: &Mesh, a: usize) -> Result<[(usize, f64); 3], Box<dyn Error>> {
    let origin = &mesh.nodes[a].coords;
    // Three scalar constraints remove in-plane translation and rotation. Axial
    // support, as well as all other lateral motion, is independent of these pins.
    let lateral_distance = |index: usize| {
        let p = &mesh.nodes[index].coords;
        (p[0] - origin[0]).hypot(p[1] - origin[1])
    };
    let b = (0..mesh.nodes.len())
        .max_by(|&i, &j| lateral_distance(i).total_cmp(&lateral_distance(j)))
        .ok_or("No lateral anchor")?;
    if lateral_distance(b) == 0.0 {
        return Err("The mesh has no lateral extent".into());
    }
    let p = &mesh.nodes[b].coords;
    let constrained = usize::from((p[0] - origin[0]).abs() >= (p[1] - origin[1]).abs());
    Ok([(a * 3, 0.0), (a * 3 + 1, 0.0), (b * 3 + constrained, 0.0)])
}

struct System<'a> {
    k: &'a Coo,
    csr: Csr,
    rhs: Vec<f64>,
    z: Vec<f64>,
    tolerance: f64,
}

impl System<'_> {
    fn normal_conditions(&self, planes: [f64; 2], contact: &[Contact]) -> Vec<(usize, f64)> {
        contact
            .iter()
            .enumerate()
            .filter_map(|(i, side)| {
                let plane = match side {
                    Contact::Lower => planes[0],
                    Contact::Upper => planes[1],
                    Contact::Free => return None,
                };
                Some((i * 3 + 2, plane - self.z[i]))
            })
            .collect()
    }

    fn next_contact(
        &self,
        i: usize,
        side: Contact,
        u: &[f64],
        reaction: &[f64],
        planes: [f64; 2],
        force_tolerance: f64,
    ) -> Contact {
        let dof = i * 3 + 2;
        let position = self.z[i] + u[dof];
        match side {
            Contact::Lower if reaction[dof] < -force_tolerance => Contact::Free,
            Contact::Upper if reaction[dof] > force_tolerance => Contact::Free,
            Contact::Free if position < planes[0] - self.tolerance => Contact::Lower,
            Contact::Free if position > planes[1] + self.tolerance => Contact::Upper,
            _ => side,
        }
    }

    fn balanced_reactions(
        &self,
        reaction: &[f64],
        contact: &[Contact],
        force_tolerance: f64,
    ) -> Result<[f64; 2], Box<dyn Error>> {
        let forces = axial_reactions(reaction, contact);
        let balance_tolerance = (forces[0].abs() + forces[1].abs()) * 1e-6
            + force_tolerance * (self.z.len() as f64).sqrt();
        if (forces[0] + forces[1]).abs() > balance_tolerance {
            return Err("The lower and upper platen reactions are out of balance".into());
        }
        Ok(forces)
    }

    fn platen_step(
        &self,
        anchors: &[(usize, f64)],
        planes: [f64; 2],
        contact: &mut [Contact],
    ) -> Result<(Vec<f64>, [f64; 2]), Box<dyn Error>> {
        for _ in 0..80 {
            let mut bcs = anchors.to_vec();
            bcs.extend(self.normal_conditions(planes, contact));
            let u = prescribed(self.k, &self.rhs, &bcs)?;
            let reaction = self.csr.matvec(&u);
            let reaction_scale = reaction.iter().map(|value| value.abs()).fold(0.0, f64::max);
            let force_tolerance = reaction_scale * 1e-8;
            let mut changed = false;
            for (index, side) in contact.iter_mut().enumerate() {
                let updated =
                    self.next_contact(index, *side, &u, &reaction, planes, force_tolerance);
                changed |= updated != *side;
                *side = updated;
            }
            if !changed {
                let forces = self.balanced_reactions(&reaction, contact, force_tolerance)?;
                return Ok((u, forces));
            }
        }
        Err("Frictionless platen contact did not converge. Try smaller travel increments.".into())
    }
}

pub fn solve_test(
    mesh: &Mesh,
    mode: Mode,
    planes: [f64; 2],
    young: f64,
    poisson: f64,
    travel: f64,
    steps: usize,
    coefficients: [f64; 2],
    mut save: impl FnMut(usize, f64, f64, f64) -> io::Result<()>,
) -> Result<Vec<f64>, Box<dyn Error>> {
    let tolerance = (planes[1] - planes[0]) * 1e-8;
    let z: Vec<_> = mesh.nodes.iter().map(|n| n.coords[2]).collect();
    if z.iter()
        .any(|&p| p < planes[0] - tolerance || p > planes[1] + tolerance)
    {
        return Err("The specimen initially intersects the fixture planes".into());
    }
    let mut contact: Vec<_> = z
        .iter()
        .map(|&p| {
            if (p - planes[0]).abs() <= tolerance {
                Contact::Lower
            } else if (p - planes[1]).abs() <= tolerance {
                Contact::Upper
            } else {
                Contact::Free
            }
        })
        .collect();
    if !contact.contains(&Contact::Lower) || !contact.contains(&Contact::Upper) {
        return Err("Both end fixtures must touch the initial specimen mesh".into());
    }

    println!(
        "Assembling tpt-fem stiffness for {} solid elements",
        mesh.elements.len()
    );
    let k = try_assemble(mesh, 3, |id, mesh| {
        elasticity_element_matrix(mesh, id, ElasticModel::Continuum3D, young, poisson, 2)
    })?;
    let csr = k.to_csr();
    if csr.values.iter().any(|value| !value.is_finite()) {
        return Err("The mesh produced nonfinite stiffness entries".into());
    }
    let system = System {
        k: &k,
        csr,
        rhs: vec![0.0; mesh.nodes.len() * 3],
        z,
        tolerance,
    };
    let direction = if mode == Mode::Tension { 1.0 } else { -1.0 };
    if mode == Mode::Platens {
        let anchor_node = contact
            .iter()
            .position(|side| *side == Contact::Lower)
            .ok_or("No lower contact")?;
        let anchors = lateral_anchors(mesh, anchor_node)?;
        let mut displacement = vec![0.0; system.rhs.len()];
        for step in 1..=steps {
            let stroke = direction * travel * step as f64 / steps as f64;
            let current_planes = [planes[0], planes[1] + stroke];
            let result = if coefficients == [0.0, 0.0] {
                system.platen_step(&anchors, current_planes, &mut contact)
            } else {
                friction::platen_step(
                    &system,
                    mesh,
                    &anchors,
                    current_planes,
                    &mut contact,
                    coefficients,
                    &displacement,
                )
            };
            let (u, [bottom, top]) = result.map_err(|error| format!("Step {step}: {error}"))?;
            save(step, stroke, top, bottom)?;
            displacement = u;
        }
        return Ok(displacement);
    }

    let stroke = direction * travel;
    let mut bcs = Vec::new();
    for (index, side) in contact.iter().enumerate() {
        if *side != Contact::Free {
            bcs.push((index * 3, 0.0));
            bcs.push((index * 3 + 1, 0.0));
            bcs.push((
                index * 3 + 2,
                if *side == Contact::Upper { stroke } else { 0.0 },
            ));
        }
    }
    let u = prescribed(system.k, &system.rhs, &bcs)?;
    let [bottom, top] = axial_reactions(&system.csr.matvec(&u), &contact);
    for step in 1..=steps {
        // The bonded elastic problem is linear and its constraints are fixed.
        let scale = step as f64 / steps as f64;
        save(step, scale * stroke, scale * top, scale * bottom)?;
    }
    Ok(u)
}
