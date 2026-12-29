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
"""Material options of QElmerRenderer (#1274).

These tests stand in for the mesh with a dictionary of physical groups, so
they need neither a gmsh model nor the Elmer binaries.
"""

import re
import unittest
from types import SimpleNamespace

from qiskit_metal import Dict
from qiskit_metal.designs.design_multiplanar import MultiPlanar
from qiskit_metal.renderers.renderer_elmer.elmer_renderer import QElmerRenderer
from qiskit_metal.renderers.renderer_elmer.elmer_runner import ElmerRunner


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
        by_id = {
            int(number): float(eps_r)
            for number, eps_r in re.findall(
                r"Material (\d+)\n(?:  .*\n)*?  Relative Permittivity = (\S+)",
                runner._write_sif_material(),
            )
        }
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
        self._set_substrate("sapphire")
        with self.assertRaisesRegex(ValueError, "No relative permittivity.*sapphire"):
            self._setup()

    def test_bad_options_raise(self):
        for options, message in (
            (Dict(silcon=Dict(eps_r=11.9)), "silcon"),
            (Dict(silicon=Dict(epsr=11.9)), "epsr"),
            (Dict(silicon=Dict(eps_r=-1)), "positive number"),
            (Dict(silicon=Dict(eps_r=(9.3, 9.3, 11.5))), "positive number"),
        ):
            with self.subTest(options=options):
                self.renderer.options.material_properties = options
                with self.assertRaisesRegex(ValueError, message):
                    self._setup()


if __name__ == "__main__":
    unittest.main()
