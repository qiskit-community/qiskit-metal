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
    TransmonPocket(
        design,
        "Q1",
        options={
            "connection_pads": {
                "a": {"loc_W": +1, "loc_H": +1, "pad_width": "70um"},
            }
        },
    )
    return design


def test_batch_sweeper_grid_with_evaluator_and_parallel():
    def _eval(design, params):
        comp = design.components["Q1"]
        area = float(design.qgeometry.tables["poly"]["geometry"].area.sum())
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
    assert all(r.error is None for r in records)
    assert "error" not in df.columns
    assert list(df["sweep_index"]) == [0, 1, 2, 3]
    # Larger pad width increases total polygon area
    area_400 = df.loc[df["pad_width"] == "400um", "metal_area"].mean()
    area_500 = df.loc[df["pad_width"] == "500um", "metal_area"].mean()
    assert area_500 > area_400


def test_batch_sweeper_nested_dotted_options():
    """Dotted option paths update nested dicts and affect rebuilt geometry."""

    def _eval(design, params):
        comp = design.components["Q1"]
        area = float(design.qgeometry.tables["poly"]["geometry"].area.sum())
        return {
            "cpad_w": str(comp.options["connection_pads"]["a"]["pad_width"]),
            "has_top_level_key": "connection_pads.a.pad_width" in comp.options,
            "metal_area": area,
        }

    sweeper = BatchSweeper(_design_factory, evaluator=_eval, component_name="Q1")
    df, records = sweeper.run_grid({"connection_pads.a.pad_width": ["60um", "160um"]})

    assert len(df) == 2
    assert all(r.error is None for r in records)
    assert list(df["cpad_w"]) == ["60um", "160um"]
    assert not any(df["has_top_level_key"])
    assert df.loc[1, "metal_area"] > df.loc[0, "metal_area"]


def test_batch_sweeper_rejects_unknown_options_and_components():
    """Typos in top-level or nested option names fail fast with KeyError."""
    sweeper = BatchSweeper(
        _design_factory,
        evaluator=lambda d, p: {"ok": 1},
        component_name="Q1",
    )

    with pytest.raises(KeyError, match="pad_widht"):
        sweeper.run_grid({"pad_widht": ["400um", "500um"]})

    with pytest.raises(KeyError, match="pad_widht"):
        sweeper.run_grid({"connection_pads.a.pad_widht": ["60um", "80um"]})

    with pytest.raises(KeyError, match="missing"):
        sweeper.run_grid({"connection_pads.missing.pad_width": ["60um"]})

    with pytest.raises(KeyError, match="pad_width"):
        sweeper.run_grid({"pad_width.nested": ["400um"]})

    with pytest.raises(KeyError, match="bad_fixed"):
        sweeper.run_grid(
            {"pad_width": ["400um"]},
            fixed_options={"bad_fixed": "10um"},
        )

    bad_comp_sweeper = BatchSweeper(
        _design_factory,
        evaluator=lambda d, p: {"ok": 1},
        component_name="NO_SUCH_COMP",
    )
    with pytest.raises(KeyError, match="NO_SUCH_COMP"):
        bad_comp_sweeper.run_grid({"pad_width": ["400um"]})


def test_batch_sweeper_records_point_error_and_continues():
    """A failing middle point populates SweepRecord.error without losing other points."""

    def _flaky_eval(design, params):
        if params["pad_width"] == "450um":
            raise RuntimeError("solver diverged at 450um")
        area = float(design.qgeometry.tables["poly"]["geometry"].area.sum())
        return {"metal_area": area}

    sweeper = BatchSweeper(
        _design_factory,
        evaluator=_flaky_eval,
        component_name="Q1",
        max_workers=1,
    )
    df, records = sweeper.run_grid({"pad_width": ["400um", "450um", "500um"]})

    assert len(df) == 3
    assert len(records) == 3
    assert records[0].error is None
    assert records[1].error == "RuntimeError: solver diverged at 450um"
    assert records[2].error is None
    assert "error" in df.columns
    assert pd.isna(df.loc[0, "error"])
    assert df.loc[1, "error"] == "RuntimeError: solver diverged at 450um"
    assert pd.isna(df.loc[2, "error"])
    assert pd.isna(df.loc[1, "metal_area"])
    assert df.loc[2, "metal_area"] > df.loc[0, "metal_area"]


def test_batch_sweeper_doe_lhs_sobol_random_and_units():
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

    # Per-parameter unit mapping (length in um + dimensionless orientation)
    sweeper_noop = BatchSweeper(
        _design_factory, evaluator=lambda d, p: {"ok": 1}, component_name="Q1"
    )
    df_map, recs_map = sweeper_noop.run_doe(
        {"pad_width": (400.0, 450.0), "orientation": (0.0, 90.0)},
        n_samples=3,
        method="lhs",
        seed=1,
        unit={"pad_width": "um", "orientation": ""},
    )
    assert len(df_map) == 3
    assert all(r.error is None for r in recs_map)
    assert all(str(v).endswith("um") for v in df_map["pad_width"])
    assert all(isinstance(v, float) for v in df_map["orientation"])

    # Explicit unit="" passes bare floats in design units (mm)
    df_bare, recs_bare = sweeper_noop.run_doe(
        {"pad_width": (0.4, 0.5)},
        n_samples=2,
        method="random",
        seed=2,
        unit="",
    )
    assert len(df_bare) == 2
    assert all(r.error is None for r in recs_bare)
    assert all(isinstance(v, float) for v in df_bare["pad_width"])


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
    with pytest.raises(ValueError, match="explicit `unit`"):
        sweeper.run_doe({"pad_width": (400.0, 500.0)})
    with pytest.raises(ValueError, match="missing entries"):
        sweeper.run_doe(
            {"pad_width": (400.0, 500.0), "pad_gap": (20.0, 40.0)},
            unit={"pad_width": "um"},
        )
    with pytest.raises(ValueError, match="Unsupported DOE method"):
        sweeper.run_doe({"pad_width": (300.0, 400.0)}, method="halton", unit="um")
