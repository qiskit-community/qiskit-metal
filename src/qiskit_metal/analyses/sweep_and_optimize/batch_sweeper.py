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

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import itertools
from typing import Any, Literal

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

    Parameter names in :meth:`run_grid` and :meth:`run_doe` may be top-level
    component options (e.g. ``"pad_width"``) or dotted paths into nested option
    dictionaries (e.g. ``"connection_pads.a.pad_width"``). All option names are
    validated against the component returned by ``design_factory`` before the
    sweep begins so typos raise ``KeyError`` immediately.

    Per-point failures during ``design.rebuild()``, ``evaluator``, or backend
    execution are recorded on :attr:`SweepRecord.error` (and exposed in the
    returned DataFrame's ``"error"`` column when any point fails) rather than
    discarding completed points.

    Note:
        When ``max_workers > 1``, sweep points run concurrently using a
        :class:`~concurrent.futures.ThreadPoolExecutor` (threads in the current
        process). Renderers built on ``gmsh`` (such as ``QGmshRenderer`` and
        ``QElmerRenderer``) share process-global ``gmsh`` library state and are
        not thread-safe; always run those backends with ``max_workers=1``.

    Args:
        design_factory: Zero-argument callable returning a fresh ``QDesign``
            for each sweep point (enables race-free threaded evaluation when
            using thread-safe evaluators/backends).
        backend_factory: Optional callable ``(design) -> backend`` implementing
            ``prepare`` and ``solve``.
        evaluator: Optional callable ``(design, params) -> Mapping[str, Any]``
            returning metrics directly without requiring a ``SolverBackend``.
        component_name: Target component whose ``options`` receive sweep values.
        max_workers: Number of worker threads in ``ThreadPoolExecutor``
            (``1`` runs sequentially). Use ``max_workers=1`` with renderers
            built on ``gmsh`` because ``gmsh`` shares global state.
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

    @staticmethod
    def _resolve_option_container(
        options: Mapping[str, Any],
        key: str,
        component_name: str,
    ) -> tuple[Any, str]:
        """Resolve a top-level or dotted option path on *options* without auto-creating keys.

        Returns ``(parent_mapping, leaf_key)`` or raises ``KeyError`` if any
        segment is missing (protecting against ``addict.Dict`` auto-vivification
        of typos).
        """
        if (
            not isinstance(key, str)
            or not key
            or any(not seg for seg in key.split("."))
        ):
            raise KeyError(
                f"Invalid option name {key!r} for component {component_name!r}."
            )
        parts = key.split(".")
        node: Any = options
        traversed: list[str] = []
        for seg in parts[:-1]:
            if not isinstance(node, Mapping) or seg not in node:
                location = ".".join(traversed) or "<options>"
                raise KeyError(
                    f"Unknown option {key!r} on component {component_name!r}: "
                    f"{seg!r} not found in {location!r}."
                )
            node = node[seg]
            traversed.append(seg)

        leaf = parts[-1]
        if not isinstance(node, Mapping) or leaf not in node:
            location = ".".join(traversed) or "<options>"
            available = (
                sorted(str(k) for k in node.keys()) if isinstance(node, Mapping) else []
            )
            raise KeyError(
                f"Unknown option {key!r} on component {component_name!r}: "
                f"{leaf!r} not found in {location!r} (available: {available})."
            )
        return node, leaf

    def _get_component(self, design: Any) -> Any:
        """Fetch ``self.component_name`` from *design* or raise ``KeyError``."""
        if self.component_name not in design.components:
            available = sorted(str(k) for k in design.components.keys())
            raise KeyError(
                f"Component {self.component_name!r} not found in design "
                f"(available: {available})."
            )
        return design.components[self.component_name]

    def _validate_option_keys(self, keys: Sequence[str]) -> None:
        """Validate component existence and all parameter option paths up front."""
        design = self.design_factory()
        comp = self._get_component(design)
        for key in keys:
            self._resolve_option_container(comp.options, key, self.component_name)

    def _apply_options(self, comp: Any, params: Mapping[str, Any]) -> None:
        """Validate and assign top-level or dotted option values onto *comp*."""
        for key, val in params.items():
            parent, leaf = self._resolve_option_container(
                comp.options, key, self.component_name
            )
            parent[leaf] = val

    def _evaluate_one(
        self,
        params: Mapping[str, Any],
        *,
        study: Any,
        run_capacitance: bool,
    ) -> SweepRecord:
        design = self.design_factory()
        comp = self._get_component(design)
        # Validate and assign options before the per-point error boundary so
        # unknown component/option typos always fail loudly even if called directly.
        self._apply_options(comp, params)

        try:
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
                if (
                    jepr is not None
                    and getattr(jepr, "p", None) is not None
                    and jepr.p.size
                ):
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
        except Exception as exc:
            return SweepRecord(
                params=dict(params),
                error=f"{type(exc).__name__}: {exc}",
            )

    def _run_points(
        self,
        points: Sequence[dict[str, Any]],
        *,
        option_keys: Sequence[str],
        study: Any = None,
        run_capacitance: bool = False,
    ) -> tuple[pd.DataFrame, list[SweepRecord]]:
        self._validate_option_keys(option_keys)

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

        has_errors = any(rec.error is not None for rec in records)
        rows = []
        for idx, rec in enumerate(records):
            row: dict[str, Any] = {"sweep_index": idx}
            row.update(rec.params)
            row.update(rec.metrics)
            if has_errors:
                row["error"] = rec.error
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
        """Evaluate the Cartesian product of *param_grid*.

        Keys in *param_grid* and *fixed_options* may be top-level option names
        (e.g. ``"pad_width"``) or dotted nested option paths (e.g.
        ``"connection_pads.a.pad_width"``). Unknown option names raise
        ``KeyError`` before any points are evaluated.
        """
        keys = list(param_grid.keys())
        base = dict(fixed_options or {})
        option_keys = list(dict.fromkeys([*base.keys(), *keys]))
        points = []
        for combo in itertools.product(*(param_grid[k] for k in keys)):
            pt = dict(base)
            pt.update(dict(zip(keys, combo)))
            points.append(pt)
        return self._run_points(
            points,
            option_keys=option_keys,
            study=study,
            run_capacitance=run_capacitance,
        )

    def run_doe(
        self,
        bounds: Mapping[str, tuple[float, float]],
        *,
        n_samples: int = 8,
        method: Literal["lhs", "sobol", "random"] = "lhs",
        seed: int = 42,
        unit: str | Mapping[str, str] | None = None,
        fixed_options: Mapping[str, Any] | None = None,
        study: Any = None,
        run_capacitance: bool = False,
    ) -> tuple[pd.DataFrame, list[SweepRecord]]:
        """Sample *bounds* via Latin Hypercube, Sobol, or uniform random DOE.

        Args:
            bounds: Mapping of option name (top-level or dotted nested path) to
                ``(low, high)`` numeric bounds.
            n_samples: Number of DOE sample points to generate.
            method: Sampling strategy: ``"lhs"``, ``"sobol"``, or ``"random"``.
            seed: Random seed for reproducible sampling.
            unit: Required unit string applied to all sampled parameters (e.g.
                ``"um"``), a per-parameter mapping of unit strings (e.g.
                ``{"pad_width": "um", "orientation": ""}``), or ``""`` to pass
                bare floats interpreted in the design's default length unit
                (``mm`` in Qiskit Metal, so ``(400, 500)`` with ``unit=""``
                means 400 to 500 mm, not micrometers).
            fixed_options: Optional fixed component options applied to every point.
            study: Optional study passed to ``backend.solve(...)``.
            run_capacitance: Also run ``ElectrostaticStudy()`` when using a backend.

        Raises:
            ValueError: If *bounds* is empty, *unit* is omitted (``None``),
                *unit* is a mapping missing any key in *bounds*, or *method* is
                unsupported.
            KeyError: If the target component or any option path does not exist.
        """
        keys = list(bounds.keys())
        d = len(keys)
        if d == 0:
            raise ValueError("bounds must specify at least one parameter.")
        if unit is None:
            raise ValueError(
                "run_doe() requires an explicit `unit` (e.g. `unit='um'`, "
                "`unit={'pad_width': 'um', 'orientation': ''}`, or `unit=''` to "
                "pass bare floats in the design's default units — mm in Qiskit Metal)."
            )
        if isinstance(unit, Mapping):
            missing = [k for k in keys if k not in unit]
            if missing:
                raise ValueError(
                    f"unit mapping is missing entries for parameter(s): {missing}."
                )
            per_key_unit = {k: str(unit[k]) for k in keys}
        else:
            per_key_unit = {k: str(unit) for k in keys}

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
        option_keys = list(dict.fromkeys([*base.keys(), *keys]))
        points = []
        for row_vals in scaled:
            pt = dict(base)
            for k, val in zip(keys, row_vals):
                u = per_key_unit[k]
                pt[k] = f"{float(val):.6g}{u}" if u else float(val)
            points.append(pt)
        return self._run_points(
            points,
            option_keys=option_keys,
            study=study,
            run_capacitance=run_capacitance,
        )
