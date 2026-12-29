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
"""Unit tests for standalone zero-dependency BatchSweeper."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from qiskit_metal import designs
from qiskit_metal.analyses.simulation.problem import EigenmodeStudy
from qiskit_metal.analyses.sweep_and_optimize import BatchSweeper, SweepRecord
from qiskit_metal.qlibrary.qubits.transmon_pocket import TransmonPocket


def _design_factory():
    design = designs.DesignPlanar({}, overwrite_enabled=True)
    TransmonPocket(design, "Q1")
    return design


def test_batch_sweeper_grid_with_evaluator_and_parallel():
    def _eval(design, params):
        comp = design.components["Q1"]
        area = float(
            design.qgeometry.tables["poly"]["geometry"].area.sum()
        )
        return {"pad_width_opt": str(comp.options.pad_width), "metal_area": area}

    sweeper = BatchSweeper(
        _design_factory,
        evaluator=_eval,
        component_name="Q1",
        max_workers=2,
    )
    df, records = sweeper.run_grid(
        {"pad_width": ["400um", "500um"], "pad_gap": ["25um", "35um"]}
    )

    assert len(df) == 4
    assert len(records) == 4
    assert all(isinstance(r, SweepRecord) for r in records)
    assert list(df["sweep_index"]) == [0, 1, 2, 3]
    # Larger pad width increases total polygon area
    area_400 = df.loc[df["pad_width"] == "400um", "metal_area"].mean()
    area_500 = df.loc[df["pad_width"] == "500um", "metal_area"].mean()
    assert area_500 > area_400


def test_batch_sweeper_doe_lhs_sobol_random():
    def _eval(design, params):
        w = float(str(params["pad_width"]).replace("um", ""))
        g = float(str(params["pad_gap"]).replace("um", ""))
        return {"score": w - g}

    sweeper = BatchSweeper(_design_factory, evaluator=_eval, component_name="Q1")

    for method in ("lhs", "sobol", "random"):
        df, recs = sweeper.run_doe(
            {"pad_width": (350.0, 500.0), "pad_gap": (20.0, 40.0)},
            n_samples=4,
            method=method,
            seed=7,
            unit="um",
        )
        assert len(df) == 4
        assert len(recs) == 4
        assert all(str(v).endswith("um") for v in df["pad_width"])
        assert df["score"].min() >= 310.0 - 1e-6
        assert df["score"].max() <= 480.0 + 1e-6


def test_batch_sweeper_backend_factory_protocol():
    class _FakeBackend:
        def prepare(self, problem):
            self.problem = problem

        def solve(self, study):
            if isinstance(study, EigenmodeStudy):
                return SimpleNamespace(
                    modes=SimpleNamespace(freq_ghz=np.array([5.1, 7.2])),
                    junction_epr=SimpleNamespace(p=np.array([[0.93], [0.02]])),
                )
            return SimpleNamespace(
                matrix=pd.DataFrame(
                    [[90.0, -30.0, -10.0], [-30.0, 80.0, -15.0], [-10.0, -15.0, 70.0]]
                )
            )

    sweeper = BatchSweeper(
        _design_factory,
        backend_factory=lambda design: _FakeBackend(),
        component_name="Q1",
    )
    df, _ = sweeper.run_grid({"pad_width": ["420um", "480um"]}, run_capacitance=True)
    assert len(df) == 2
    assert np.allclose(df["mode_0_GHz"], [5.1, 5.1])
    assert np.allclose(df["p_00"], [0.93, 0.93])
    assert np.allclose(df["max_C_fF"], [90.0, 90.0])
    assert np.allclose(df["C_12_fF"], [15.0, 15.0])


def test_batch_sweeper_validation():
    with pytest.raises(ValueError, match="max_workers"):
        BatchSweeper(_design_factory, evaluator=lambda d, p: {}, max_workers=0)
    with pytest.raises(ValueError, match="requires either"):
        BatchSweeper(_design_factory)
    with pytest.raises(ValueError, match="only one"):
        BatchSweeper(
            _design_factory,
            backend_factory=lambda d: None,
            evaluator=lambda d, p: {},
        )
    sweeper = BatchSweeper(_design_factory, evaluator=lambda d, p: {})
    with pytest.raises(ValueError, match="Unsupported DOE method"):
        sweeper.run_doe({"pad_width": (300.0, 400.0)}, method="halton")
