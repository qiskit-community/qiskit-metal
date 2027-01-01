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
"""Unit and integration tests for EPRanalysis.run_from_arrays."""

import sys
from types import ModuleType

import numpy as np
import pytest

from qiskit_metal import designs
from qiskit_metal.analyses.quantization.energy_participation_ratio import EPRanalysis
from qiskit_metal.analyses.simulation.results import (
    EigenmodeResult,
    JunctionEPR,
    Modes,
)
from qiskit_metal.qlibrary.qubits.transmon_pocket import TransmonPocket


def _install_fake_pyepr(monkeypatch, *, with_from_arrays: bool):
    captured = {}
    mod = ModuleType("pyEPR")

    class _FakeQA:
        def __init__(self):
            self.data = {"0": {"freqs_hfss_GHz": np.array([5.2, 7.0])}}
            self.results = {"0": {"f_ND": np.array([5000.0, 7000.0])}}

        def analyze_variation(
            self, variation="0", cos_trunc=8, fock_trunc=7, print_result=False
        ):
            return self.results[variation]

        def analyze_all_variations(self, cos_trunc=8, fock_trunc=7, print_result=False):
            captured["analyze_kwargs"] = {
                "cos_trunc": cos_trunc,
                "fock_trunc": fock_trunc,
                "print_result": print_result,
            }
            return self.results

    if with_from_arrays:

        @classmethod
        def from_arrays(cls, **kwargs):
            captured["from_arrays_kwargs"] = kwargs
            return cls()

        _FakeQA.from_arrays = from_arrays

    mod.QuantumAnalysis = _FakeQA
    monkeypatch.setitem(sys.modules, "pyEPR", mod)
    return captured


def test_run_from_arrays_delegates_directly_to_pyepr(monkeypatch):
    captured = _install_fake_pyepr(monkeypatch, with_from_arrays=True)
    epr_an = EPRanalysis()
    energies = {0: {"U_H": 1.0, "U_E": 1.0, "U_tot_ind": 1.0, "U_tot_cap": 1.0}}

    res = epr_an.run_from_arrays(
        freqs_GHz=[5.2, 7.0],
        Ljs_H=[10e-9],
        p_signed=[[0.95], [0.05]],
        Qs=[1e6, 2e6],
        energies=energies,
        renorm_pj=False,
        cos_trunc=6,
        fock_trunc=6,
    )

    assert "0" in res
    assert np.allclose(captured["from_arrays_kwargs"]["freqs_GHz"], [5.2, 7.0])
    assert captured["from_arrays_kwargs"]["energies"] == energies
    assert captured["from_arrays_kwargs"]["renorm_pj"] is False
    assert captured["analyze_kwargs"] == {
        "cos_trunc": 6,
        "fock_trunc": 6,
        "print_result": False,
    }


def test_run_from_arrays_requires_pyepr_from_arrays_without_pickle_fallback(
    monkeypatch,
):
    _install_fake_pyepr(monkeypatch, with_from_arrays=False)
    epr_an = EPRanalysis()

    with pytest.raises(ImportError, match="QuantumAnalysis.from_arrays"):
        epr_an.run_from_arrays(
            freqs_GHz=[5.2],
            Ljs_H=[10e-9],
            p_signed=[[0.95]],
        )


def test_run_epr_routes_structured_eigenmode_result(monkeypatch):
    captured = _install_fake_pyepr(monkeypatch, with_from_arrays=True)
    epr_an = EPRanalysis()
    epr_an.sim = EigenmodeResult(
        modes=Modes(freq_ghz=np.array([5.1, 7.1]), q=np.array([1e6, 1e6])),
        junction_epr=JunctionEPR(
            p=np.array([[0.92], [0.03]]),
            junctions=["j0"],
            L=np.array([11e-9]),
            C=np.array([2e-15]),
            p_cap=None,
            surface_epr={"p_surf_ma": np.array([1.2e-3, 3.0e-4])},
        ),
    )

    res = epr_an.run_epr()
    assert "0" in res
    assert captured["from_arrays_kwargs"]["junction_names"] == ["j0"]
    assert np.allclose(captured["from_arrays_kwargs"]["Ljs_H"], [11e-9])
    assert "p_surf_ma" in captured["from_arrays_kwargs"]["dissipatives"]


def test_run_epr_no_junctions_with_structured_modes():
    epr_an = EPRanalysis()
    epr_an.sim = EigenmodeResult(
        modes=Modes(freq_ghz=np.array([5.5, 7.2]), q=np.array([1e5, 2e5])),
        junction_epr=None,
    )

    res = epr_an.run_epr(no_junctions=True)
    assert "0" in res
    assert np.allclose(res["0"]["freqs_GHz"], [5.5, 7.2])
    assert np.allclose(res["0"]["Qs"], [1e5, 2e5])
    assert epr_an.quantum_analysis is None


def test_run_from_arrays_and_solver_backend_with_real_pyepr():
    """End-to-end verification against real pyEPR>=1.1.0 and #1283 SolverBackend."""
    pyepr = pytest.importorskip("pyEPR")
    if not hasattr(pyepr.QuantumAnalysis, "from_arrays"):
        pytest.skip("pyEPR-quantum>=1.1.0 required")

    freqs = np.array([5.0, 7.0])
    ljs = np.array([10.0e-9])
    p_signed = np.array([[0.95], [0.05]])
    cjs = np.array([2.0e-15])

    class _StubEigenBackend:
        name = "stub_eig"

        def capabilities(self):
            return None

        def prepare(self, problem):
            self.problem = problem

        def solve(self, study):
            return EigenmodeResult(
                modes=Modes(freq_ghz=freqs, q=np.array([1e6, 2e6])),
                junction_epr=JunctionEPR(
                    p=p_signed,
                    junctions=["j0"],
                    L=ljs,
                    C=cjs,
                    surface_epr={"p_surf_ma": np.array([1.1e-3, 2.0e-4])},
                ),
            )

    design = designs.DesignPlanar({}, overwrite_enabled=True)
    TransmonPocket(design, "Q1")
    design._renderers["stub_eig"] = _StubEigenBackend()

    epr_an = EPRanalysis(design, "stub_eig")
    epr_an.setup.cos_trunc = 6
    epr_an.setup.fock_trunc = 6
    epr_an.sim.run_sim()
    res = epr_an.run_epr()

    # Exact parity with calling pyEPR.QuantumAnalysis.from_arrays directly
    qa_ref = pyepr.QuantumAnalysis.from_arrays(
        freqs_GHz=freqs,
        Ljs_H=ljs,
        p_signed=p_signed,
        Qs=[1e6, 2e6],
        Cjs_F=cjs,
        junction_names=["j0"],
        mode_names=[0, 1],
        dissipatives={"p_surf_ma": np.array([1.1e-3, 2.0e-4])},
        do_print_info=False,
    )
    ref = qa_ref.analyze_all_variations(cos_trunc=6, fock_trunc=6, print_result=False)

    np.testing.assert_allclose(
        np.real_if_close(res["0"]["f_ND"].to_numpy()),
        np.real_if_close(ref["0"]["f_ND"].to_numpy()),
        rtol=1e-12,
    )
    np.testing.assert_allclose(
        res["0"]["chi_ND"].to_numpy(),
        ref["0"]["chi_ND"].to_numpy(),
        rtol=1e-12,
    )
    assert res["0"]["chi_ND"].iloc[0, 0] > 100.0
    assert res["0"]["chi_ND"].iloc[0, 1] > 0.0
    assert "p_surf_ma" in epr_an.quantum_analysis.sols["0"].columns
