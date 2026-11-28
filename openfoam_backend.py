"""Reject solid-mechanics requests that select the inactive OpenFOAM backend."""
from __future__ import annotations

from solver_api import (
    OPENFOAM_CAPABILITIES,
    AnalysisRequest,
    SolverCapabilities,
    SolverExecution,
)


class OpenFoamBackend:
    """Placeholder OpenFOAM adapter conforming to SolverBackend."""

    def __init__(self, capabilities: SolverCapabilities = OPENFOAM_CAPABILITIES):
        self.capabilities = capabilities

    def solve(self, request: AnalysisRequest) -> SolverExecution:
        return SolverExecution(
            results=None,
            error=self.capabilities.unavailable_reason,
            solve_attempted=False,
            diagnostics={
                "solver": self.capabilities.identifier,
                "status": "placeholder_inactive",
            },
        )


def create_openfoam_backend() -> OpenFoamBackend:
    return OpenFoamBackend()
