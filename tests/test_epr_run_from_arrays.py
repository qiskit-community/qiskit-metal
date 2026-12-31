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
"""Unit tests for EPRanalysis.run_from_arrays (delegates to pyEPR.QuantumAnalysis.from_arrays)."""

import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from qiskit_metal.analyses.quantization.energy_participation_ratio import EPRanalysis


def _install_fake_pyepr(monkeypatch, *, with_from_arrays: bool):
    captured = {}
    mod = ModuleType("pyEPR")

    class _FakeQA:
        def __init__(self):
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
        cos_trunc=6,
        fock_trunc=6,
    )

    assert "0" in res
    assert np.allclose(captured["from_arrays_kwargs"]["freqs_GHz"], [5.2, 7.0])
    assert captured["from_arrays_kwargs"]["energies"] == energies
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


def test_run_epr_routes_to_run_from_arrays_for_structured_sim(monkeypatch):
    captured = _install_fake_pyepr(monkeypatch, with_from_arrays=True)
    epr_an = EPRanalysis()
    epr_an.sim = SimpleNamespace(
        modes=SimpleNamespace(freq_ghz=np.array([5.1, 7.1]), q=np.array([1e6, 1e6])),
        junction_epr=SimpleNamespace(
            p=np.array([[0.92], [0.03]]),
            junctions=["j0"],
            L=np.array([11e-9]),
            C=np.array([2e-15]),
            p_cap=None,
        ),
    )

    res = epr_an.run_epr()
    assert "0" in res
    assert captured["from_arrays_kwargs"]["junction_names"] == ["j0"]
    assert np.allclose(captured["from_arrays_kwargs"]["Ljs_H"], [11e-9])
