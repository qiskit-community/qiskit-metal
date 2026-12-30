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
"""Tests for per-element GDSII datatype overrides (#982)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import tempfile
import unittest

from qiskit_metal import designs, draw
from qiskit_metal.qgeometries.qgeometries_handler import ELEMENT_COLUMNS
from qiskit_metal.qlibrary.core import QComponent
from qiskit_metal.qlibrary.qubits.transmon_pocket import TransmonPocket

_HAS_GDSTK = importlib.util.find_spec("gdstk") is not None


class _CustomDatatypeComponent(QComponent):
    """Test component passing per-element GDS datatype overrides (#982)."""

    def make(self):
        self.add_qgeometry(
            "poly",
            {"dt_pad": draw.rectangle(0.15, 0.10, 0.9, 0.0)},
            layer=1,
            datatype=42,
        )
        self.add_qgeometry(
            "path",
            {"dt_trace": draw.LineString([[0.0, 0.7], [0.5, 0.7]])},
            layer=1,
            width=0.02,
            gds_datatype=55,
        )


@unittest.skipUnless(_HAS_GDSTK, "gdstk not installed")
class TestPerElementGDSDatatype(unittest.TestCase):
    def test_custom_datatype_preserved_and_schema_intact(self):
        import gdstk

        base_cols_before = len(ELEMENT_COLUMNS["base"])
        design = designs.DesignPlanar({}, overwrite_enabled=True)
        TransmonPocket(design, "Q1")
        _CustomDatatypeComponent(design, "CDT1")

        # Core ELEMENT_COLUMNS schema remains untouched
        self.assertEqual(len(ELEMENT_COLUMNS["base"]), base_cols_before)

        for bad in (-1, True, 1.5, 70000):
            with self.assertRaises(ValueError):
                design.qgeometry.add_qgeometry(
                    "poly", "bad_dt", {"p": draw.rectangle(0.1, 0.1)}, datatype=bad
                )

        gds = design.renderers.gds
        gds.options["path_filename"] = str(
            Path(__file__).parent.parent
            / "docs"
            / "tut"
            / "resources"
            / "Fake_Junctions.GDS"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            out_gds = str(Path(tmpdir) / "custom_datatypes.gds")
            gds.export_to_gds(out_gds)
            lib = gdstk.read_gds(out_gds)
            all_dts = set()
            for cell in lib.cells:
                for p in cell.polygons:
                    all_dts.add((int(p.layer), int(p.datatype)))
            self.assertIn((1, 42), all_dts)
            self.assertIn((1, 55), all_dts)
            # Default polygon datatype (10) preserved for components without override
            self.assertIn((1, 10), all_dts)


if __name__ == "__main__":
    unittest.main(verbosity=2)
