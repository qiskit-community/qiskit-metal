# This code is part of Qiskit.
#
# (C) Copyright IBM 2026.
#
# This code is licensed under the Apache License, Version 2.0. You may
# obtain a copy of this license in the LICENSE.txt file in the root directory
# of this source tree or at http://www.apache.org/licenses/LICENSE-2.0.
#
# Any modifications or derivative works of this code must retain this
# copyright notice, and modified files need to carry a notice indicating
# that they have been altered from the originals.
"""Unit tests for structured results, P1-trap guard, and SolverBackend dispatch."""

import numpy as np
import pandas as pd
import pytest

from qiskit_metal import Dict
from qiskit_metal.analyses.simulation import (
    Capacitance,
    Convergence,
    EigenmodeResult,
    EigenmodeSim,
    Inductance,
    JunctionEPR,
    LumpedElementsSim,
    MeshStats,
    Modes,
    Network,
    Provenance,
    ScatteringImpedanceSim,
    SolverBackend,
    resolve_material,
)
from qiskit_metal.analyses.simulation.capabilities import Capabilities
from qiskit_metal.designs.design_planar import DesignPlanar
from qiskit_metal.qlibrary.qubits.transmon_pocket import TransmonPocket


def test_p1_trap_guard_rejects_mismatched_order_or_mesh():
    m1 = MeshStats(elements=100, unknowns=400, mesh_id="mesh_a", element_order=1)
    m2 = MeshStats(elements=100, unknowns=1600, mesh_id="mesh_a", element_order=2)
    m3 = MeshStats(elements=120, unknowns=480, mesh_id="mesh_b", element_order=1)

    cap_p1 = Capacitance(
        matrix=pd.DataFrame([[100.0]], index=["pad"], columns=["pad"]),
        provenance=Provenance(backend="test", element_order=1, mesh=m1),
    )
    modes_p1 = Modes(
        freq_ghz=np.array([5.0]),
        provenance=Provenance(backend="test", element_order=1, mesh=m1),
    )
    modes_p2 = Modes(
        freq_ghz=np.array([5.0]),
        provenance=Provenance(backend="test", element_order=2, mesh=m2),
    )
    modes_other_mesh = Modes(
        freq_ghz=np.array([5.0]),
        provenance=Provenance(backend="test", element_order=1, mesh=m3),
    )

    cap_p1.assert_compatible_with_mode(modes_p1)
    with pytest.raises(ValueError, match="Incompatible discretization orders"):
        cap_p1.assert_compatible_with_mode(modes_p2)
    with pytest.raises(ValueError, match="Incompatible meshes"):
        cap_p1.assert_compatible_with_mode(modes_other_mesh)


def test_network_s_to_z_and_dataframes():
    freqs = np.array([5.0, 6.0])
    # Matched 50-ohm 1-port load -> S = 0 -> Z = 50 Ohm, Y = 0.02 S
    net = Network(
        freq_ghz=freqs,
        ports=["p1"],
        z0=np.array([50.0]),
        S=np.zeros((2, 1, 1), dtype=np.complex128),
    )
    df_z, df_y, df_s = net.to_dataframes()
    assert np.allclose(df_z["p1_p1"].to_numpy(), 50.0 + 0.0j)
    assert np.allclose(df_y["p1_p1"].to_numpy(), 0.02 + 0.0j)
    assert np.allclose(df_s["p1_p1"].to_numpy(), 0.0 + 0.0j)


def test_junction_epr_validation():
    jepr = JunctionEPR(
        p=np.array([[0.9], [0.05]]),
        junctions=["j0"],
        L=np.array([10e-9]),
    )
    assert jepr.p.shape == (2, 1)
    with pytest.raises(ValueError, match="columns"):
        JunctionEPR(p=np.array([[0.9, 0.1]]), junctions=["j0"], L=np.array([10e-9]))


def test_solver_backend_protocol_dispatch():
    class _FakeBackend:
        capabilities = Capabilities(
            label="fake",
            studies=frozenset({"eigenmode", "electrostatic", "driven"}),
            simulation_classes=True,
            ports=frozenset({"lumped_sheet", "lumped_line", "lumped_cpw", "wave"}),
            junctions=frozenset({"inductor", "port", "open"}),
            boundaries=frozenset(
                {"pec", "pmc_wall", "absorbing", "open_electrostatic"}
            ),
            outputs=frozenset(
                {"frequencies", "q", "junction_epr", "capacitance", "network"}
            ),
            geometry=frozenset({"ground_cutouts", "sheet_metal", "multi_layer"}),
            materials=frozenset({"options", "from_layer_stack", "anisotropic"}),
            element_orders=(1, 2),
        )

        def __init__(self):
            self.prepared_problem = None
            self.last_study = None

        def prepare(self, problem) -> None:
            self.prepared_problem = problem

        def solve(self, study):
            self.last_study = study
            prov = Provenance(backend="fake", element_order=2, converged=True)
            kind = getattr(study, "kind", type(study).__name__.lower())
            if "eigen" in kind:
                return EigenmodeResult(
                    modes=Modes(
                        freq_ghz=np.array([5.1, 7.2]),
                        q=np.array([1e6, 2e6]),
                        provenance=prov,
                    ),
                    junction_epr=JunctionEPR(
                        p=np.array([[0.95], [0.04]]),
                        junctions=["j0"],
                        L=np.array([11e-9]),
                    ),
                    convergence=Convergence(table=pd.DataFrame({"pass": [1]})),
                    provenance=prov,
                )
            if "electro" in kind or "cap" in kind:
                mat = pd.DataFrame(
                    [[80.0, -20.0], [-20.0, 80.0]],
                    index=["pad1", "pad2"],
                    columns=["pad1", "pad2"],
                )
                return Capacitance(matrix=mat, units="fF", provenance=prov)
            return Network(
                freq_ghz=np.array([5.0, 6.0]),
                ports=["p1"],
                z0=np.array([50.0]),
                S=np.zeros((2, 1, 1), dtype=np.complex128),
                provenance=prov,
            )

    backend = _FakeBackend()
    assert isinstance(backend, SolverBackend)

    design = DesignPlanar()
    TransmonPocket(design, "Q1", options=Dict(pos_x="0mm", pos_y="0mm"))
    design._renderers["fake"] = backend

    eig = EigenmodeSim(design, renderer_name="fake")
    eig.run(name="demo", components=["Q1"])
    assert eig.modes is not None
    assert np.allclose(eig.modes.freq_ghz, [5.1, 7.2])
    assert eig.junction_epr is not None

    cap = LumpedElementsSim(design, renderer_name="fake")
    cap.run(name="demo", components=["Q1"])
    assert cap.capacitance is not None
    assert cap.capacitance_matrix.loc["pad1", "pad1"] == pytest.approx(80.0)
    assert cap.is_converged is True

    drv = ScatteringImpedanceSim(design, renderer_name="fake")
    drv.run(name="demo", components=["Q1"])
    assert drv.network is not None
    assert np.allclose(drv.param_z["p1_p1"].to_numpy(), 50.0)

    ind = Inductance(matrix=pd.DataFrame([[1.0]], index=["a"], columns=["a"]))
    assert ind.units == "pH"


def test_model_materials_hold_only_overrides():
    """Prefilled defaults took precedence over values from the layer stack."""
    sim = EigenmodeSim(DesignPlanar(), renderer_name=None)
    layer_row = {"eps_r": 11.9}

    def resolve():
        overrides = sim.model.materials
        return resolve_material("silicon", overrides=overrides, layer_row=layer_row)

    assert resolve().eps_r == 11.9
    sim.model.materials.silicon.tan_delta = 2.7e-6
    assert (resolve().eps_r, resolve().tan_delta) == (11.9, 2.7e-6)
    sim.model.materials.silicon.eps_r = 11.45
    assert resolve().eps_r == 11.45
