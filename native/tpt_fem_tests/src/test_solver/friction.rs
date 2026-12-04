//! Incremental Coulomb contact. Normal contact uses the rigid-plane active set.
//! The tangential solve alternates elastic equilibrium with a disk projection.

use super::{expand_solution, lateral_anchors, Contact, System};
use std::error::Error;
use tpt_fem_assembly::{reduce_system, ReducedSystem};
use tpt_fem_mesh::Mesh;

#[derive(Clone, Copy, Default)]
struct TangentState {
    slip: [f64; 2],
    multiplier: [f64; 2],
}

struct TangentNode {
    node: usize,
    reduced_dofs: [Option<usize>; 2],
    rho: f64,
    mu: f64,
}

struct ContactSystem {
    reduced: ReducedSystem,
    conditions: Vec<(usize, f64)>,
    nodes: Vec<TangentNode>,
}

fn coefficient(side: Contact, coefficients: [f64; 2]) -> f64 {
    match side {
        Contact::Lower => coefficients[0],
        Contact::Upper => coefficients[1],
        Contact::Free => 0.0,
    }
}

fn project(value: [f64; 2], radius: f64) -> [f64; 2] {
    let magnitude = value[0].hypot(value[1]);
    if magnitude <= radius {
        value
    } else {
        value.map(|v| v * (radius / magnitude))
    }
}

impl ContactSystem {
    fn new(
        system: &System<'_>,
        mesh: &Mesh,
        free_anchors: &[(usize, f64)],
        planes: [f64; 2],
        contact: &[Contact],
        coefficients: [f64; 2],
    ) -> Result<Self, Box<dyn Error>> {
        let mut conditions = system.normal_conditions(planes, contact);
        let friction_nodes: Vec<_> = contact
            .iter()
            .enumerate()
            .filter_map(|(node, &side)| {
                let mu = coefficient(side, coefficients);
                (mu > 0.0).then_some((node, mu))
            })
            .collect();
        if let Some(&(first, _)) = friction_nodes.first() {
            let origin = &mesh.nodes[first].coords;
            if friction_nodes
                .iter()
                .all(|&(node, _)| mesh.nodes[node].coords[..2] == origin[..2])
            {
                // A single XY contact location cannot restrain the in-plane spin.
                conditions.push(lateral_anchors(mesh, first)?[2]);
            }
        } else {
            conditions.extend_from_slice(free_anchors);
        }
        let mut reduced = reduce_system(system.k, &system.rhs, &conditions);
        let mut nodes = Vec::with_capacity(friction_nodes.len());
        for (node, mu) in friction_nodes {
            let dofs = [node * 3, node * 3 + 1];
            let diagonal = |dof| {
                (system.csr.row_ptrs[dof]..system.csr.row_ptrs[dof + 1])
                    .find(|&i| system.csr.col_ind[i] == dof)
                    .map_or(0.0, |i| system.csr.values[i])
            };
            let rho = 0.25 * (diagonal(dofs[0]) + diagonal(dofs[1]));
            if !rho.is_finite() || rho <= 0.0 {
                return Err("A friction contact node has no positive tangential stiffness".into());
            }
            let reduced_dofs = dofs.map(|dof| reduced.free.binary_search(&dof).ok());
            for dof in reduced_dofs.into_iter().flatten() {
                reduced.kred.push(dof, dof, rho);
            }
            nodes.push(TangentNode {
                node,
                reduced_dofs,
                rho,
                mu,
            });
        }
        Ok(Self {
            reduced,
            conditions,
            nodes,
        })
    }

    fn solve(
        &self,
        previous: &[f64],
        tangents: &[TangentState],
    ) -> Result<Vec<f64>, Box<dyn Error>> {
        let mut rhs = self.reduced.fred.clone();
        for node in &self.nodes {
            let state = tangents[node.node];
            for (axis, index) in node.reduced_dofs.iter().enumerate() {
                if let Some(index) = index {
                    rhs[*index] += node.rho * (previous[3 * node.node + axis] + state.slip[axis])
                        - state.multiplier[axis];
                }
            }
        }
        expand_solution(&self.reduced, &rhs, &self.conditions, previous.len())
    }

    fn update(
        &self,
        contact: &[Contact],
        u: &[f64],
        previous: &[f64],
        reaction: &[f64],
        states: &mut [TangentState],
    ) -> f64 {
        let mut residual: f64 = 0.0;
        for node in &self.nodes {
            let i = 3 * node.node;
            let normal = match contact[node.node] {
                Contact::Lower => reaction[i + 2],
                Contact::Upper => -reaction[i + 2],
                Contact::Free => 0.0,
            };
            let radius = node.mu * normal.max(0.0);
            let state = &mut states[node.node];
            let slip_force = [
                node.rho * (u[i] - previous[i]),
                node.rho * (u[i + 1] - previous[i + 1]),
            ];
            let trial = [
                slip_force[0] + state.multiplier[0],
                slip_force[1] + state.multiplier[1],
            ];
            state.multiplier = project(trial, radius);
            state.slip =
                std::array::from_fn(|axis| (trial[axis] - state.multiplier[axis]) / node.rho);

            // Check the Coulomb law on the actual stiffness reactions, rather
            // than accepting convergence of the auxiliary variables alone.
            let force = [-reaction[i], -reaction[i + 1]];
            let consistent = project([force[0] + slip_force[0], force[1] + slip_force[1]], radius);
            residual = residual.max((force[0] - consistent[0]).hypot(force[1] - consistent[1]));
        }
        residual
    }
}

pub(super) fn platen_step(
    system: &System<'_>,
    mesh: &Mesh,
    free_anchors: &[(usize, f64)],
    planes: [f64; 2],
    contact: &mut [Contact],
    coefficients: [f64; 2],
    previous: &[f64],
) -> Result<(Vec<f64>, [f64; 2]), Box<dyn Error>> {
    let previous_reaction = system.csr.matvec(previous);
    let mut states = previous_reaction
        .chunks_exact(3)
        .map(|r| TangentState {
            multiplier: [-r[0], -r[1]],
            slip: [0.0; 2],
        })
        .collect::<Vec<_>>();
    let mut reduced =
        ContactSystem::new(system, mesh, free_anchors, planes, contact, coefficients)?;
    for _ in 0..800 {
        let u = reduced.solve(previous, &states)?;
        let reaction = system.csr.matvec(&u);
        let scale = reaction.iter().map(|v| v.abs()).fold(0.0, f64::max);
        let normal_tolerance = scale * 1e-8;
        let residual = reduced.update(contact, &u, previous, &reaction, &mut states);
        // Change the normal active set only after tangential equilibrium.
        // Trial friction forces can otherwise repeatedly release a closing node.
        if residual > scale * 1e-6 {
            continue;
        }
        let mut changed = false;
        for (node, side) in contact.iter_mut().enumerate() {
            let next = system.next_contact(node, *side, &u, &reaction, planes, normal_tolerance);
            if next != *side {
                *side = next;
                states[node] = TangentState::default();
                changed = true;
            }
        }
        if changed {
            reduced =
                ContactSystem::new(system, mesh, free_anchors, planes, contact, coefficients)?;
        } else {
            let forces = system.balanced_reactions(&reaction, contact, normal_tolerance)?;
            return Ok((u, forces));
        }
    }
    Err("Coulomb platen contact did not converge. Try smaller travel increments.".into())
}
