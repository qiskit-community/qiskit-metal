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
"""Material options of QElmerRenderer (#1274, #1276).

Most tests stand in for the mesh with a dictionary of physical groups, so they
need neither a gmsh model nor the Elmer binaries. The real-Elmer anisotropic
verification test runs automatically when ``ElmerGrid`` and ``ElmerSolver`` are
installed on ``PATH``.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from qiskit_metal import Dict
from qiskit_metal.designs.design_multiplanar import MultiPlanar
from qiskit_metal.renderers.renderer_elmer import elmer_configs
from qiskit_metal.renderers.renderer_elmer.elmer_renderer import QElmerRenderer
from qiskit_metal.renderers.renderer_elmer.elmer_runner import ElmerRunner

_EPS0 = 8.854187817e-12


class TestElmerMaterials(unittest.TestCase):
    """Permittivities in the ElmerFEM input, by material and by layer."""

    def setUp(self):
        self.design = MultiPlanar()
        self.renderer = QElmerRenderer(self.design, initiate=False)
        self.renderer._elmer_runner = ElmerRunner()
        self.renderer.gmsh = SimpleNamespace(
            physical_groups={
                "global": {"vacuum_box": 1, "vacuum_box_sfs": 2},
                "chips": {},
                1: {"ground_plane_(layer 1)": 3},
                3: {"dielectric_(layer 3)": 4, "dielectric_(layer 3)_sfs": 5},
            }
        )

    def _set_substrate(self, material):
        table = self.design.ls.ls_df
        table.loc[table["layer"] == 3, "material"] = material

    def _setup(self):
        """Load materials and bodies; return {body name: relative permittivity}."""
        setup = QElmerRenderer.default_setup
        names, ids = self.renderer._load_materials(setup)
        self.renderer.define_bodies(Dict(setup, materials=names), 1, ids)
        runner = self.renderer._elmer_runner
        sif_mat = runner._write_sif_material()
        by_id = {}
        for block in sif_mat.split("Material ")[1:]:
            lines = block.splitlines()
            mat_id = int(lines[0].strip())
            for line in lines[1:]:
                m_vec = re.match(r"\s*Relative Permittivity\(3\)\s*=\s*(.+)", line)
                if m_vec:
                    by_id[mat_id] = tuple(float(x) for x in m_vec.group(1).split())
                    break
                m_sca = re.match(r"\s*Relative Permittivity\s*=\s*(\S+)", line)
                if m_sca:
                    by_id[mat_id] = float(m_sca.group(1))
                    break
        return {name: by_id[body.material] for name, body in runner.body.items()}

    def test_default_input_is_unchanged(self):
        self._setup()
        self.assertEqual(
            self.renderer._elmer_runner._write_sif_material(),
            "! vacuum\nMaterial 1\n  Electric Conductivity = 0.0\n"
            "  Relative Permittivity = 1\nEnd\n\n"
            "! silicon\nMaterial 2\n  Relative Permittivity = 11.45\nEnd\n\n\n",
        )

    def test_silicon_override(self):
        self.renderer.options.material_properties.silicon.eps_r = 11.9
        self.assertEqual(
            self._setup(), {"vacuum_box": 1.0, "dielectric_(layer 3)": 11.9}
        )
        # Another renderer keeps the default.
        other = QElmerRenderer(self.design, initiate=False)
        self.assertEqual(other.options.material_properties, {})

    def test_material_from_the_layer_stack(self):
        self._set_substrate("sapphire")
        self.renderer.options.material_properties.sapphire.eps_r = 10
        self.assertEqual(self._setup()["dielectric_(layer 3)"], 10.0)

    def test_default_sapphire_is_anisotropic(self):
        self._set_substrate("sapphire")
        self.assertEqual(
            self._setup(),
            {"vacuum_box": 1.0, "dielectric_(layer 3)": (9.3, 9.3, 11.5)},
        )
        self.assertIn(
            "Relative Permittivity(3) = 9.3 9.3 11.5",
            self.renderer._elmer_runner._write_sif_material(),
        )

    def test_anisotropic_override(self):
        self.renderer.options.material_properties.silicon.eps_r = (9.3, 9.3, 11.5)
        self.assertEqual(self._setup()["dielectric_(layer 3)"], (9.3, 9.3, 11.5))

    def test_rotated_axes_raise_not_implemented(self):
        self._set_substrate("sapphire")
        self.renderer.options.material_properties.sapphire.axes = (
            (0.0, 0.0, 1.0),
            (0.0, 1.0, 0.0),
            (-1.0, 0.0, 0.0),
        )
        with self.assertRaisesRegex(NotImplementedError, "rotated principal axes"):
            self._setup()

    def test_edited_materials_table_is_used(self):
        self._set_substrate("glass")
        table = {
            "silicon": {"Relative Permittivity": 11.9},
            "glass": {"Relative Permittivity": 4.6, "Density": 2500},
        }
        with mock.patch.dict(elmer_configs.materials, table):
            self.assertEqual(self._setup()["dielectric_(layer 3)"], 4.6)
            sif = self.renderer._elmer_runner._write_sif_material()
            self.assertIn("Density = 2500", sif)
            self._set_substrate("silicon")
            self.assertEqual(self._setup()["dielectric_(layer 3)"], 11.9)
            # An option takes precedence over the table.
            self.renderer.options.material_properties.silicon.eps_r = 12
            self.assertEqual(self._setup()["dielectric_(layer 3)"], 12.0)

    def test_second_setup_uses_the_new_material(self):
        self._setup()
        self._set_substrate("sapphire")
        self.renderer.options.material_properties.sapphire.eps_r = 10
        self.assertEqual(self._setup()["dielectric_(layer 3)"], 10.0)

    def test_two_dielectric_layers(self):
        table = self.design.ls.ls_df
        extra = table[table["layer"] == 3].copy()
        extra["layer"], extra["material"] = 5, "sapphire"
        self.design.ls.ls_df = type(table)(
            [*table.to_dict("records"), *extra.to_dict("records")]
        )
        self.renderer.gmsh.physical_groups[5] = {"dielectric_(layer 5)": 6}
        self.renderer.options.material_properties.sapphire.eps_r = 10
        self.assertEqual(
            self._setup(),
            {
                "vacuum_box": 1.0,
                "dielectric_(layer 3)": 11.45,
                "dielectric_(layer 5)": 10.0,
            },
        )

    def test_unknown_material_raises(self):
        self._set_substrate("unobtanium")
        with self.assertRaisesRegex(ValueError, "No relative permittivity.*unobtanium"):
            self._setup()

    def test_bad_options_raise(self):
        for options, message in (
            (Dict(silcon=Dict(eps_r=11.9)), "silcon"),
            (Dict(silicon=Dict(epsr=11.9)), "epsr"),
            (Dict(silicon=Dict(eps_r=-1)), "positive number"),
            (Dict(silicon=Dict(eps_r=(9.3, -1.0, 11.5))), "positive"),
            (Dict(silicon=Dict(eps_r=(9.3, 11.5))), "3-component"),
        ):
            with self.subTest(options=options):
                self.renderer.options.material_properties = options
                with self.assertRaisesRegex(ValueError, message):
                    self._setup()

    @unittest.skipUnless(
        shutil.which("ElmerGrid") and shutil.which("ElmerSolver"),
        "requires ElmerGrid and ElmerSolver binaries on PATH",
    )
    def test_anisotropic_permittivity_real_elmer_solve(self):
        """Verify QElmerRenderer's sapphire SIF against an analytical parallel-plate solve."""
        self._set_substrate("sapphire")
        names, ids = self.renderer._load_materials(QElmerRenderer.default_setup)
        sapphire_id = dict(zip(names, ids))["sapphire"]
        material_sif = self.renderer._elmer_runner._write_sif_material()

        cube_grd = (
            "Version = 210903\n"
            "Coordinate System = Cartesian 3D\n"
            "Subcell Divisions in 3D = 1 1 1\n"
            "Subcell Limits 1 = 0 1\n"
            "Subcell Limits 2 = 0 1\n"
            "Subcell Limits 3 = 0 1\n"
            "Material Structure in 2D\n  1\nEnd\n"
            "Materials Interval = 1 1\n"
            "Boundary Definitions\n"
            "  1 -1 1 1\n  2 -2 1 1\n  3 -3 1 1\n"
            "  4 -4 1 1\n  5 -5 1 1\n  6 -6 1 1\n"
            "End\n"
            "Numbering = Horizontal\n"
            "Element Degree = 1\n"
            "Element Innernodes = False\n"
            "Triangles = False\n"
            "Reference Density = 0.25\n"
        )

        def _solve_plates(b1: int, b2: int) -> float:
            with tempfile.TemporaryDirectory() as tmpdir:
                grd_path = os.path.join(tmpdir, "cube.grd")
                with open(grd_path, "w", encoding="utf-8") as fh:
                    fh.write(cube_grd)
                subprocess.run(
                    ["ElmerGrid", "1", "2", grd_path, "-out", "mesh"],
                    cwd=tmpdir,
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                sif = (
                    'Header\n  CHECK KEYWORDS Warn\n  Mesh DB "." "mesh"\n'
                    '  Include Path ""\n  Results Directory ""\nEnd\n\n'
                    "Simulation\n  Max Output Level = 3\n  Coordinate System = Cartesian\n"
                    "  Coordinate Mapping(3) = 1 2 3\n  Simulation Type = Steady state\n"
                    "  Steady State Max Iterations = 1\n  Output Intervals = 1\n"
                    "  Solver Input File = case.sif\nEnd\n\n"
                    f"Constants\n  Permittivity of Vacuum = {_EPS0}\nEnd\n\n"
                    f"Body 1\n  Target Bodies(1) = 1\n  Equation = 1\n  Material = {sapphire_id}\nEnd\n\n"
                    "Equation 1\n  Active Solvers(1) = 1\nEnd\n\n"
                    "Solver 1\n  Equation = Electrostatics\n"
                    '  Procedure = "StatElecSolve" "StatElecSolver"\n'
                    "  Variable = Potential\n"
                    "  Calculate Electric Field = True\n"
                    "  Calculate Electric Energy = True\n"
                    "  Calculate Capacitance Matrix = True\n"
                    "  Capacitance Matrix Filename = capacitance.txt\n"
                    "  Linear System Solver = Iterative\n"
                    "  Linear System Iterative Method = BiCGStab\n"
                    "  Linear System Max Iterations = 500\n"
                    "  Linear System Convergence Tolerance = 1.0e-12\n"
                    "  Linear System Preconditioning = ILU0\nEnd\n\n"
                    f"{material_sif}"
                    f"Boundary Condition 1\n  Target Boundaries(1) = {b1}\n  Capacitance Body = 1\nEnd\n\n"
                    f"Boundary Condition 2\n  Target Boundaries(1) = {b2}\n  Capacitance Body = 2\nEnd\n"
                )
                with open(
                    os.path.join(tmpdir, "case.sif"), "w", encoding="utf-8"
                ) as fh:
                    fh.write(sif)
                subprocess.run(
                    ["ElmerSolver", "case.sif"],
                    cwd=tmpdir,
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                with open(
                    os.path.join(tmpdir, "capacitance.txt"), encoding="utf-8"
                ) as fh:
                    row0 = [float(x) for x in fh.readline().split()]
                # Off-diagonal |C_12| for unit cube capacitor equals eps_0 * eps_ii
                return abs(row0[1])

        c_z = _solve_plates(5, 6)  # z=0 and z=1 plates -> eps_z = 11.5
        c_x = _solve_plates(4, 2)  # x=0 and x=1 plates -> eps_x = 9.3
        self.assertAlmostEqual(c_z, 11.5 * _EPS0, delta=1e-6 * 11.5 * _EPS0)
        self.assertAlmostEqual(c_x, 9.3 * _EPS0, delta=1e-6 * 9.3 * _EPS0)
        self.assertAlmostEqual(c_z / c_x, 11.5 / 9.3, places=6)


if __name__ == "__main__":
    unittest.main()
