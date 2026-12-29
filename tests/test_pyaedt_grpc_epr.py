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
"""Offline tests for QHFSSEigenmodePyaedt gRPC run_epr() via pyEPR.PyaedtDistributedAnalysis."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from qiskit_metal import Dict, designs
from qiskit_metal.renderers.renderer_ansys_pyaedt import (
    hfss_renderer_eigenmode_aedt as em_mod,
)
from qiskit_metal.renderers.renderer_ansys_pyaedt.hfss_renderer_eigenmode_aedt import (
    QHFSSEigenmodePyaedt,
)


def _make_stub_renderer():
    design = designs.MultiPlanar({}, overwrite_enabled=True)
    r = object.__new__(QHFSSEigenmodePyaedt)
    r._design = design
    r._options = Dict()
    r.project_name = "ProjA"
    r.design_name = "DesA"
    r.activate_user_project_design = MagicMock()
    r.path_poly_and_junction_with_valid_comps = pd.DataFrame(
        [
            {
                "component": 1,
                "name": "rect_jj",
                "aedt_hfss_inductance": 10e-9,
                "aedt_hfss_capacitance": 2e-15,
            }
        ]
    )
    vars_store = {}
    r.current_app = SimpleNamespace(
        project_path="/tmp/proj",
        project_name="ProjA",
        design_name="DesA",
        aedt_version_id="2026.1",
        setup_names=["MyEigSetup"],
        _variable_manager=vars_store,
        modeler=SimpleNamespace(
            object_names=["JJ_rect_Lj_1_rect_jj", "JJ_Lj_1_rect_jj_"]
        ),
    )
    return r, vars_store


def _make_fake_epr(*, with_from_arrays: bool, with_student_version: bool = True):
    recorded = {}

    class _FakeProjectInfo:
        def __init__(self, do_connect=True):
            recorded["do_connect"] = do_connect
            self.junctions = {}
            self.dissipative = {}
            self.project_path = ""
            self.project_name = ""
            self.design_name = ""
            self.setup_name = ""
            self.design = None if not do_connect else SimpleNamespace()

        def validate_junction_info(self):
            if self.design is None:
                raise AttributeError("'NoneType' object has no attribute 'get_variable_names'")
            recorded["com_validated"] = True

        def disconnect(self):
            recorded["com_disconnected"] = True

    if with_student_version:

        class _FakePyaedtDA:
            def __init__(
                self,
                project_info,
                aedt_version="2026.1",
                non_graphical=False,
                new_desktop=False,
                student_version=False,
            ):
                recorded["da_init"] = {
                    "setup_name": project_info.setup_name,
                    "aedt_version": aedt_version,
                    "student_version": student_version,
                    "junctions": dict(project_info.junctions),
                }
                self.pinfo = project_info
                self._hfss = None
                self.junction_names = list(project_info.junctions.keys())
                self.freqs_GHz = None
                self.Ljs = None
                self.PJ = None
                self.SJ = None
                self.results = {}

            def do_EPR_analysis(self, variation="", modes=None):
                recorded["do_epr_call"] = {
                    "variation": variation,
                    "modes": modes,
                    "reused_hfss": self._hfss is not None,
                }
                self.freqs_GHz = np.array([5.2, 7.1])
                self.Ljs = np.array([10e-9])
                self.PJ = np.array([[0.95], [0.05]])
                self.SJ = np.array([[1], [1]])
                self.results = {"modes": [0, 1]}
                return self

            def analyze(self, cos_trunc=8, fock_trunc=7):
                recorded["da_analyze"] = {
                    "cos_trunc": cos_trunc,
                    "fock_trunc": fock_trunc,
                }
                return np.array([5.0e9, 7.09e9]), np.array([[200.0, 2.5], [2.5, 0.1]])

    else:

        class _FakePyaedtDA:
            def __init__(
                self,
                project_info,
                aedt_version="2026.1",
                non_graphical=False,
                new_desktop=False,
            ):
                recorded["da_init"] = {
                    "setup_name": project_info.setup_name,
                    "aedt_version": aedt_version,
                }
                self._hfss = None
                self.junction_names = list(project_info.junctions.keys())
                self.results = {}

            def do_EPR_analysis(self, variation="", modes=None):
                self.freqs_GHz = np.array([5.2])
                self.Ljs = np.array([10e-9])
                self.PJ = np.array([[0.95]])
                self.SJ = np.array([[1]])
                self.results = {"modes": [0]}
                return self

            def analyze(self, cos_trunc=8, fock_trunc=7):
                return np.array([5.0e9]), np.array([[200.0]])

    class _FakeQA:
        def __init__(self):
            self.data = Dict(source="from_arrays")

        def analyze_all_variations(self, cos_trunc=8, fock_trunc=7, print_result=False):
            recorded["qa_analyze"] = {
                "cos_trunc": cos_trunc,
                "fock_trunc": fock_trunc,
                "print_result": print_result,
            }
            return self.data

        def report_results(self, numeric=True):
            recorded["qa_reported"] = numeric

    if with_from_arrays:

        @classmethod
        def _from_arrays(cls, **kwargs):
            recorded["from_arrays"] = kwargs
            return cls()

        _FakeQA.from_arrays = _from_arrays

    class _FakeComDA:
        def __init__(self, pinfo):
            recorded["com_da_init"] = True
            self.data_filename = "dummy.npz"

        def do_EPR_analysis(self):
            recorded["com_do_epr"] = True

    fake_epr = SimpleNamespace(
        ProjectInfo=_FakeProjectInfo,
        PyaedtDistributedAnalysis=_FakePyaedtDA,
        DistributedAnalysis=_FakeComDA,
        QuantumAnalysis=_FakeQA,
        parse_units=lambda s: s,
    )
    return fake_epr, recorded


def test_run_epr_grpc_uses_real_pyaedt_api_without_from_arrays():
    r, vars_store = _make_stub_renderer()
    fake_epr, rec = _make_fake_epr(with_from_arrays=False, with_student_version=True)

    with patch.object(em_mod, "epr", fake_epr):
        res = r.run_epr(
            cos_trunc=6,
            fock_trunc=6,
            print_result=False,
            variation="Lj='10nH'",
            modes=[0, 1],
            student_version=True,
        )

    assert rec["do_connect"] is False
    assert rec["da_init"]["setup_name"] == "MyEigSetup"
    assert rec["da_init"]["aedt_version"] == "2026.1"
    assert rec["da_init"]["student_version"] is True
    assert rec["da_init"]["junctions"]["j0"]["Cj_farads"] == pytest.approx(2e-15)
    assert rec["do_epr_call"] == {
        "variation": "Lj='10nH'",
        "modes": [0, 1],
        "reused_hfss": True,
    }
    assert rec["da_analyze"] == {"cos_trunc": 6, "fock_trunc": 6}
    assert vars_store["Lj_0"] == "10.0nH"
    assert vars_store["Cj_0"] == "2.0fF"
    assert np.allclose(res["f_0"], [5200.0, 7100.0])
    assert np.allclose(res["f_ND"], [5000.0, 7090.0])
    assert res["chi_ND"][0, 0] == pytest.approx(200.0)
    assert r.epr_quantum_analysis is None


def test_run_epr_grpc_uses_quantum_analysis_from_arrays_when_available():
    r, _ = _make_stub_renderer()
    fake_epr, rec = _make_fake_epr(with_from_arrays=True, with_student_version=True)

    with patch.object(em_mod, "epr", fake_epr):
        res = r.run_epr(cos_trunc=8, fock_trunc=7, print_result=False)

    assert res["source"] == "from_arrays"
    assert np.allclose(rec["from_arrays"]["freqs_GHz"], [5.2, 7.1])
    assert np.allclose(rec["from_arrays"]["Cjs_F"], [2e-15])
    assert rec["qa_analyze"] == {"cos_trunc": 8, "fock_trunc": 7, "print_result": False}
    assert r.epr_quantum_analysis is not None


def test_run_epr_grpc_tolerates_pyepr_without_student_version_param():
    r, _ = _make_stub_renderer()
    fake_epr, rec = _make_fake_epr(with_from_arrays=False, with_student_version=False)

    with patch.object(em_mod, "epr", fake_epr):
        res = r.run_epr(print_result=False)

    assert "student_version" not in rec["da_init"]
    assert np.allclose(res["f_ND"], [5000.0])


def test_setup_jjs_for_epr_grpc_catches_missing_modeler_objects():
    r, _ = _make_stub_renderer()
    r.current_app.modeler.object_names = ["only_rect"]
    fake_epr, _ = _make_fake_epr(with_from_arrays=False)

    with patch.object(em_mod, "epr", fake_epr):
        with pytest.raises(AssertionError, match="JJ_rect_Lj_1_rect_jj"):
            r.run_epr(print_result=False)


def test_run_epr_com_fallback_preserved_when_use_pyaedt_false():
    r, _ = _make_stub_renderer()
    fake_epr, rec = _make_fake_epr(with_from_arrays=False)

    def _fake_spectrum(cos_trunc=None, fock_trunc=None, print_result=None):
        r.epr_quantum_analysis = SimpleNamespace(
            data=Dict(source="com"),
            report_results=lambda numeric=True: rec.setdefault("com_reported", numeric),
        )

    r.epr_spectrum_analysis = _fake_spectrum

    with patch.object(em_mod, "epr", fake_epr):
        res = r.run_epr(use_pyaedt=False, print_result=False)

    assert rec["do_connect"] is True
    assert rec["com_validated"] is True
    assert rec["com_da_init"] is True
    assert rec["com_do_epr"] is True
    assert rec["com_disconnected"] is True
    assert res["source"] == "com"


def test_real_pyepr_pyaedt_signature_matches_run_epr_call():
    """When pyEPR is installed with PyaedtDistributedAnalysis, confirm its
    signatures match the exact kwargs run_epr() passes."""
    pyepr_mod = pytest.importorskip("pyEPR")
    da_cls = getattr(pyepr_mod, "PyaedtDistributedAnalysis", None)
    if da_cls is None:
        pytest.skip("installed pyEPR does not provide PyaedtDistributedAnalysis")

    import inspect

    init_params = inspect.signature(da_cls.__init__).parameters
    assert "aedt_version" in init_params
    do_params = inspect.signature(da_cls.do_EPR_analysis).parameters
    assert "variation" in do_params
    assert "modes" in do_params
    analyze_params = inspect.signature(da_cls.analyze).parameters
    assert "cos_trunc" in analyze_params
    assert "fock_trunc" in analyze_params
