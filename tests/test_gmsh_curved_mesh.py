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
"""Tests for order-2 curved Gmsh meshing, topology checks, unit-aware export, and auto layers."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd

from qiskit_metal import designs
from qiskit_metal.qlibrary.qubits.transmon_pocket_6 import TransmonPocket6

_HAS_GMSH = importlib.util.find_spec("gmsh") is not None


@unittest.skipUnless(_HAS_GMSH, "gmsh not installed (optional [mesh] extra)")
class TestGmshCurvedUnitsAndLayers(unittest.TestCase):
    def _small_design(self):
        design = designs.MultiPlanar({}, overwrite_enabled=True)
        design.chips.main.size.size_x = "2.2mm"
        design.chips.main.size.size_y = "2.2mm"
        TransmonPocket6(
            design,
            "Q1",
            options=dict(connection_pads=dict(readout=dict(loc_W=0, loc_H=-1))),
        )
        design.rebuild()
        return design

    def test_order2_curved_mesh_and_topology_verification(self):
        from qiskit_metal.renderers.renderer_gmsh.gmsh_renderer import QGmshRenderer

        design = self._small_design()
        gmsh_r = QGmshRenderer(design)
        try:
            gmsh_r.options.mesh.max_size = "350um"
            gmsh_r.options.mesh.min_size = "80um"
            gmsh_r.options.mesh.element_order = 2
            gmsh_r.options.mesh.high_order_optimize = 1
            gmsh_r.render_design(open_pins=[("Q1", "readout")], mesh_geoms=True)
            report = gmsh_r.verify_mesh_topology(strict=True)
            self.assertTrue(report["valid"])
            self.assertIn(2, report["element_orders"])
            self.assertEqual(report["inverted_tets"], 0)
            self.assertGreater(report["num_tets"], 0)
            self.assertGreater(report["min_det_jac"], 0.0)
        finally:
            gmsh_r.close()

    def test_export_mesh_with_unit_and_return_unit(self):
        import gmsh
        from qiskit_metal.renderers.renderer_gmsh.gmsh_renderer import QGmshRenderer

        design = self._small_design()
        gmsh_r = QGmshRenderer(design)
        try:
            gmsh_r.options.mesh.max_size = "450um"
            gmsh_r.options.mesh.min_size = "120um"
            gmsh_r.render_design(open_pins=[("Q1", "readout")], mesh_geoms=True)
            with tempfile.TemporaryDirectory() as tmpdir:
                m_path = str(Path(tmpdir) / "mesh_m.msh")
                mm_path = str(Path(tmpdir) / "mesh_mm.msh")

                info_m = gmsh_r.export_mesh_with_unit(m_path, unit="m")
                info_mm = gmsh_r.export_mesh(
                    mm_path, scaling_factor=1.0, return_unit=True
                )
                self.assertEqual(info_m["unit"], "m")
                self.assertAlmostEqual(info_m["scaling_factor"], 1e-3, places=12)
                self.assertEqual(info_mm["unit"], "mm")
                self.assertAlmostEqual(info_mm["scaling_factor"], 1.0, places=12)
                self.assertAlmostEqual(
                    gmsh.option.getNumber("Mesh.ScalingFactor"), 1.0, places=12
                )

                gmsh.open(m_path)
                _, coords_m, _ = gmsh.model.mesh.getNodes()
                span_m = float(np.ptp(coords_m.reshape(-1, 3)[:, 0]))

                gmsh.open(mm_path)
                _, coords_mm, _ = gmsh.model.mesh.getNodes()
                span_mm = float(np.ptp(coords_mm.reshape(-1, 3)[:, 0]))
                self.assertAlmostEqual(span_m * 1000.0, span_mm, places=6)
        finally:
            gmsh_r.close()

    def test_layer_types_from_design_and_auto(self):
        from qiskit_metal.renderers.renderer_gmsh.gmsh_renderer import QGmshRenderer

        design = self._small_design()
        extra_rows = pd.DataFrame(
            [
                {
                    "chip_name": "main",
                    "layer": 2,
                    "datatype": 0,
                    "material": "niobium",
                    "thickness": "1um",
                    "z_coord": "2um",
                    "fill": "true",
                },
                {
                    "chip_name": "main",
                    "layer": 4,
                    "datatype": 0,
                    "material": "sapphire",
                    "thickness": "300um",
                    "z_coord": "-300um",
                    "fill": "true",
                },
            ]
        )
        design.ls.ls_df = pd.concat([design.ls.ls_df, extra_rows], ignore_index=True)

        inferred = QGmshRenderer.layer_types_from_design(design)
        self.assertIn(1, inferred["metal"])
        self.assertIn(2, inferred["metal"])
        self.assertIn(3, inferred["dielectric"])
        self.assertIn(4, inferred["dielectric"])

        gmsh_r = QGmshRenderer(design, layer_types="auto")
        try:
            self.assertEqual(gmsh_r.layer_types, inferred)
        finally:
            gmsh_r.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
