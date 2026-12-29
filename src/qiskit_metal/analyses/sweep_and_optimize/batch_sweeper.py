# This code is part of Qiskit.
#
# (C) Copyright IBM 2017, 2026.
#
# This code is licensed under the Apache License, Version 2.0. You may
# obtain a copy of this license in the LICENSE.txt file in the root directory
# of this source tree or at http://www.apache.org/licenses/LICENSE-2.0.
#
# Any modifications or derivative works of this code must retain this
# copyright notice, and modified files need to carry a notice indicating
# that they have been altered from the originals.
"""Parameter-grid and design-of-experiments (DOE) batch sweeps.

Zero additional dependencies beyond core ``numpy``, ``pandas``, and ``scipy``
(uses ``scipy.stats.qmc`` for Latin Hypercube and Sobol sampling).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import itertools
from typing import Any, Callable, Literal, Mapping, Sequence

import numpy as np
import pandas as pd
from scipy.stats import qmc

__all__ = [
    "BatchSweeper",
    "SweepRecord",
]


@dataclass
class SweepRecord:
    """Single sweep point evaluated by :class:`BatchSweeper`."""

    params: dict[str, Any]
    metrics: dict[str, Any] = field(default_factory=dict)
    eigenmode: Any = None
    capacitance: Any = None
    raw: Any = None
    error: str | None = None


class BatchSweeper:
    """Orchestrate Cartesian-grid and DOE parameter sweeps over a design factory.

    Works with either:

    - ``evaluator(design, params) -> dict[str, Any]``: any callable returning a
      dictionary of scalar metrics for the rebuilt design, or
    - ``backend_factory(design) -> backend``: a solver backend implementing
      ``prepare(problem)`` and ``solve(study)``.

    Args:
        design_factory: Zero-argument callable returning a fresh ``QDesign``
            for each sweep point (enables race-free parallel evaluation).
        backend_factory: Optional callable ``(design) -> backend`` implementing
            ``prepare`` and ``solve``.
        evaluator: Optional callable ``(design, params) -> Mapping[str, Any]``
            returning metrics directly without requiring a ``SolverBackend``.
        component_name: Target component whose ``options`` receive sweep values.
        max_workers: Thread pool worker count (``1`` runs sequentially).
    """

    def __init__(
        self,
        design_factory: Callable[[], Any],
        backend_factory: Callable[[Any], Any] | None = None,
        *,
        evaluator: Callable[[Any, Mapping[str, Any]], Mapping[str, Any]] | None = None,
        component_name: str = "Q1",
        max_workers: int = 1,
    ) -> None:
        if int(max_workers) < 1:
            raise ValueError(f"max_workers must be >= 1, got {max_workers}.")
        if backend_factory is None and evaluator is None:
            raise ValueError(
                "BatchSweeper requires either 'backend_factory' or 'evaluator'."
            )
        if backend_factory is not None and evaluator is not None:
            raise ValueError(
                "Specify only one of 'backend_factory' or 'evaluator', not both."
            )
        self.design_factory = design_factory
        self.backend_factory = backend_factory
        self.evaluator = evaluator
        self.component_name = str(component_name)
        self.max_workers = int(max_workers)

    def _evaluate_one(
        self,
        params: Mapping[str, Any],
        *,
        study: Any,
        run_capacitance: bool,
    ) -> SweepRecord:
        design = self.design_factory()
        comp = design.components[self.component_name]
        for key, val in params.items():
            comp.options[key] = val
        design.rebuild()

        if self.evaluator is not None:
            raw = self.evaluator(design, dict(params))
            metrics = dict(raw) if isinstance(raw, Mapping) else {"value": raw}
            return SweepRecord(params=dict(params), metrics=metrics, raw=raw)

        assert self.backend_factory is not None
        from qiskit_metal.analyses.simulation.problem import (
            EigenmodeStudy,
            ElectrostaticStudy,
            SimulationProblem,
        )

        backend = self.backend_factory(design)
        problem = SimulationProblem.from_run_args(design)
        backend.prepare(problem)

        active_study = study if study is not None else EigenmodeStudy(n_modes=1)
        eig_res = (
            backend.solve(active_study)
            if isinstance(active_study, EigenmodeStudy)
            else None
        )
        cap_res = (
            backend.solve(ElectrostaticStudy())
            if run_capacitance
            else (
                backend.solve(active_study)
                if isinstance(active_study, ElectrostaticStudy)
                else None
            )
        )

        metrics: dict[str, Any] = {}
        if eig_res is not None:
            modes = getattr(eig_res, "modes", eig_res)
            freqs = getattr(modes, "freq_ghz", None)
            if freqs is not None:
                for k, fg in enumerate(np.asarray(freqs, dtype=float)):
                    metrics[f"mode_{k}_GHz"] = float(fg)
            jepr = getattr(eig_res, "junction_epr", None)
            if jepr is not None and getattr(jepr, "p", None) is not None and jepr.p.size:
                metrics["p_00"] = float(jepr.p[0, 0])

        if cap_res is not None:
            df = cap_res.matrix
            metrics["max_C_fF"] = float(np.max(np.diag(df.to_numpy(dtype=float))))
            if df.shape[0] >= 3:
                metrics["C_12_fF"] = float(abs(df.iloc[1, 2]))

        return SweepRecord(
            params=dict(params),
            metrics=metrics,
            eigenmode=eig_res,
            capacitance=cap_res,
        )

    def _run_points(
        self,
        points: Sequence[dict[str, Any]],
        *,
        study: Any = None,
        run_capacitance: bool = False,
    ) -> tuple[pd.DataFrame, list[SweepRecord]]:
        if self.max_workers == 1 or len(points) <= 1:
            records = [
                self._evaluate_one(pt, study=study, run_capacitance=run_capacitance)
                for pt in points
            ]
        else:
            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                records = list(
                    pool.map(
                        lambda pt: self._evaluate_one(
                            pt, study=study, run_capacitance=run_capacitance
                        ),
                        points,
                    )
                )

        rows = []
        for idx, rec in enumerate(records):
            row: dict[str, Any] = {"sweep_index": idx}
            row.update(rec.params)
            row.update(rec.metrics)
            rows.append(row)
        return pd.DataFrame(rows), records

    def run_grid(
        self,
        param_grid: Mapping[str, Sequence[Any]],
        *,
        fixed_options: Mapping[str, Any] | None = None,
        study: Any = None,
        run_capacitance: bool = False,
    ) -> tuple[pd.DataFrame, list[SweepRecord]]:
        """Evaluate the Cartesian product of *param_grid*."""
        keys = list(param_grid.keys())
        base = dict(fixed_options or {})
        points = []
        for combo in itertools.product(*(param_grid[k] for k in keys)):
            pt = dict(base)
            pt.update(dict(zip(keys, combo)))
            points.append(pt)
        return self._run_points(points, study=study, run_capacitance=run_capacitance)

    def run_doe(
        self,
        bounds: Mapping[str, tuple[float, float]],
        *,
        n_samples: int = 8,
        method: Literal["lhs", "sobol", "random"] = "lhs",
        seed: int = 42,
        unit: str = "",
        fixed_options: Mapping[str, Any] | None = None,
        study: Any = None,
        run_capacitance: bool = False,
    ) -> tuple[pd.DataFrame, list[SweepRecord]]:
        """Sample *bounds* via Latin Hypercube, Sobol, or uniform random DOE."""
        keys = list(bounds.keys())
        d = len(keys)
        if d == 0:
            raise ValueError("bounds must specify at least one parameter.")
        lo = np.array([float(bounds[k][0]) for k in keys], dtype=float)
        hi = np.array([float(bounds[k][1]) for k in keys], dtype=float)

        kind = str(method).lower()
        n_int = int(n_samples)
        if kind == "lhs":
            sampler = qmc.LatinHypercube(d=d, seed=seed)
            unit_pts = sampler.random(n=n_int)
        elif kind == "sobol":
            sampler = qmc.Sobol(d=d, scramble=True, seed=seed)
            unit_pts = sampler.random(n=n_int)
        elif kind == "random":
            rng = np.random.default_rng(seed)
            unit_pts = rng.random((n_int, d))
        else:
            raise ValueError(
                f"Unsupported DOE method {method!r}; expected 'lhs', 'sobol', or 'random'."
            )

        scaled = qmc.scale(unit_pts, lo, hi)
        base = dict(fixed_options or {})
        points = []
        for row_vals in scaled:
            pt = dict(base)
            for k, val in zip(keys, row_vals):
                pt[k] = f"{float(val):.6g}{unit}" if unit else float(val)
            points.append(pt)
        return self._run_points(points, study=study, run_capacitance=run_capacitance)
