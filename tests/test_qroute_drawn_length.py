# This code is part of Qiskit.
#
# (C) Copyright IBM 2017, 2021.
#
# This code is licensed under the Apache License, Version 2.0. You may
# obtain a copy of this license in the LICENSE.txt file in the root directory
# of this source tree or at http://www.apache.org/licenses/LICENSE-2.0.
#
# Any modifications or derivative works of this code must retain this
# copyright notice, and modified files need to carry a notice indicating
# that they have been altered from the originals.
"""``QRoute.length`` is the length of the route as it is drawn (#1292).

The renderers round a corner with the fillet only where both segments beside
it are at least twice the fillet long, once the fillet for a segment that ends
at a pin (``bad_fillet_idxs``). ``QRoute.length`` took the saving of a rounded
right angle, ``(2 - pi/2) * fillet``, off at every corner, so it was short at
corners left sharp and wrong at corners that turn by other than 90 degrees. A
meander whose end wiggles are between one and two fillets deep has four sharp
corners. ``RouteMeander`` and ``RouteMixed`` drew it
``4 * (2 - pi/2) * fillet`` longer than ``total_length``.

The drawn length here is the length of the filleted centre line the viewer
draws (``QMplRenderer.fillet_path``).
"""

import math
import unittest
import unittest.mock
from collections import OrderedDict

import numpy as np

from qiskit_metal import Dict, designs
from qiskit_metal.qlibrary.terminations.open_to_ground import OpenToGround
from qiskit_metal.qlibrary.tlines.meandered import RouteMeander
from qiskit_metal.qlibrary.tlines.mixed_path import RouteMixed
from qiskit_metal.qlibrary.tlines.straight_path import RouteStraight
from qiskit_metal.renderers.renderer_mpl.mpl_renderer import QMplRenderer
from qiskit_metal.toolbox_python.utility_functions import bad_fillet_idxs


def _opens(a, b):
    """Two opens; ``a`` and ``b`` are (x, y, orientation)."""
    design = designs.DesignPlanar()
    design.overwrite_enabled = True
    for name, (x, y, orientation) in (("A", a), ("B", b)):
        OpenToGround(
            design,
            name,
            options=dict(pos_x=x, pos_y=y, orientation=orientation),
        )
    pins = Dict(
        start_pin=Dict(component="A", pin="open"),
        end_pin=Dict(component="B", pin="open"),
    )
    return design, pins


def _meander(
    total,
    fillet="90um",
    spacing="200um",
    asymmetry="0um",
    a=("0mm", "-0.8mm", "-90"),
    b=("0mm", "1.5mm", "90"),
):
    """By default fillet 90 um, spacing 200 um. Up to total_length=4.75mm the
    first and last wiggles are less than two fillets deep and the four
    corners at the ends of the meander stay sharp. From 4.8mm they round."""
    design, pins = _opens(a, b)
    route = RouteMeander(
        design,
        "R",
        options=Dict(
            pin_inputs=pins,
            total_length=total,
            fillet=fillet,
            lead=Dict(start_straight="200um", end_straight="100um"),
            meander=Dict(spacing=spacing, asymmetry=asymmetry),
        ),
    )
    return design, route


def _mixed(total, fillet, anchors, between, b):
    design, pins = _opens(("0mm", "0mm", "-90"), b)
    route = RouteMixed(
        design,
        "R",
        options=Dict(
            pin_inputs=pins,
            total_length=total,
            fillet=fillet,
            lead=Dict(start_straight="200um", end_straight="200um"),
            anchors=OrderedDict(enumerate(np.array(p) for p in anchors)),
            between_anchors=OrderedDict(enumerate(between)),
            meander=Dict(spacing="200um", asymmetry="0um"),
        ),
    )
    return design, route


def _jogged(turn):
    """A straight route with two jogs that turn by ``turn`` degrees."""
    design, pins = _opens(("0mm", "0mm", "180"), ("3mm", "0.5mm", "0"))
    jogs = [[f"L{turn}", "500um"], [f"R{turn}", "500um"]]
    route = RouteStraight(
        design,
        "R",
        options=Dict(
            pin_inputs=pins,
            fillet="50um",
            lead=Dict(
                start_straight="300um",
                start_jogged_extension=OrderedDict(enumerate(jogs)),
            ),
        ),
    )
    return design, route


def _trace(design, route):
    path = design.qgeometry.tables["path"]
    return path[(path.component == route.id) & (path.name == "trace")].iloc[0]


def _sharp_corners(design, route):
    """How many corners the viewer draws without an arc."""
    trace = _trace(design, route)
    pts = [np.array(p) for p in trace.geometry.coords]
    bad = bad_fillet_idxs(
        list(trace.geometry.coords), trace.fillet, design.template_options.PRECISION
    )
    renderer = QMplRenderer(design)
    no_arc = [
        i
        for i in range(1, len(pts) - 1)
        if i not in bad
        and renderer._calc_fillet(pts[i - 1], pts[i], pts[i + 1], trace.fillet) is False
    ]
    return len(bad) + len(no_arc)


def _drawn_length(design, route):
    """The length of the centre line the viewer draws, its arcs included."""
    renderer = QMplRenderer(design)
    renderer.options.resolution = "1024"
    return renderer.fillet_path(_trace(design, route)).length


class TestLengthIsDrawnLength(unittest.TestCase):
    def test_sharp_corners_do_not_save_anything(self):
        design, route = _meander("4mm")
        self.assertEqual(_sharp_corners(design, route), 4)
        drawn = _drawn_length(design, route)
        self.assertAlmostEqual(route.length, drawn, delta=1e-5)
        actual_length = float(route.options._actual_length.split()[0])
        self.assertAlmostEqual(actual_length, drawn, delta=1e-5)

    def test_corners_that_are_not_right_angles(self):
        # At 170 degrees the arc needs more than the 500um beside the corner
        # and at 180 the route turns back, so those corners stay sharp.
        for turn in ("45", "30", "120", "170", "180"):
            with self.subTest(turn=turn):
                design, route = _jogged(turn)
                self.assertAlmostEqual(
                    route.length, _drawn_length(design, route), delta=1e-5
                )

    def test_rounded_right_angles_count_as_before(self):
        design, route = _meander("5mm")
        self.assertEqual(_sharp_corners(design, route), 0)
        pts = route.get_points()
        polyline = sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
        before = polyline - (len(pts) - 2) * (2 - math.pi / 2) * route.p.fillet
        self.assertAlmostEqual(route.length, before, places=9)


class TestMeanderDrawnAtTotalLength(unittest.TestCase):
    def test_route_meander(self):
        # Up to 4.75mm the end corners stay sharp and the route was drawn
        # 4 * (2 - pi/2) * 90um = 154.5um longer than total_length. From 4.8mm
        # they round and the route is drawn as before.
        for total in ("3.9mm", "4.6mm", "4.75mm", "4.8mm", "5mm", "5.2mm"):
            with self.subTest(total=total):
                design, route = _meander(total)
                self.assertAlmostEqual(
                    _drawn_length(design, route), float(total[:-2]), delta=1e-5
                )

    def test_route_mixed(self):
        # A meander up to an anchor, then a straight line. At 5.8mm the end
        # corners of the meander stay sharp and the route was drawn 154.5um
        # long. At 5mm they round.
        for total in ("5mm", "5.8mm"):
            with self.subTest(total=total):
                design, route = _mixed(
                    total, "90um", [[0, 2.3]], ["M", "S"], ("1mm", "3mm", "0")
                )
                self.assertAlmostEqual(
                    _drawn_length(design, route), float(total[:-2]), delta=1e-5
                )


class TestShiftNeverMakesARouteWorse(unittest.TestCase):
    """The meanders are sized as before. The shift toward the drawn length
    may only bring a route closer to total_length, may not leave more corners
    sharp, and leaves a route already drawn at total_length as it is."""

    CASES = {
        "facing pins": lambda t: _meander(t),
        "facing pins, small fillet, asymmetry": lambda t: _meander(
            t, "30um", "150um", "50um"
        ),
        "diagonal pins": lambda t: _meander(
            t, "60um", a=("0mm", "0mm", "-90"), b=("1.2mm", "2.0mm", "0")
        ),
        "pins side by side": lambda t: _meander(
            t, "60um", a=("0mm", "0mm", "180"), b=("2mm", "0.5mm", "0")
        ),
        "RouteMixed, two meanders": lambda t: _mixed(
            t,
            "60um",
            [[0, 1.5], [1.5, 2.5]],
            ["M", "M", "S"],
            ("2.5mm", "4.0mm", "90"),
        ),
    }
    TOTALS = ("2.8mm", "3.6mm", "3.74mm", "4mm", "4.6mm", "5mm", "6mm", "7mm")

    def test_against_the_unshifted_route(self):
        for label, build in self.CASES.items():
            for total in self.TOTALS:
                with self.subTest(case=label, total=total):
                    with unittest.mock.patch.object(
                        RouteMeander, "_shift_toward_drawn_length", lambda *a: None
                    ):
                        design0, route0 = build(total)
                    design, route = build(total)
                    target = float(total[:-2])
                    miss0 = abs(_drawn_length(design0, route0) - target)
                    miss = abs(_drawn_length(design, route) - target)
                    self.assertLessEqual(miss, miss0 + 1e-9)
                    self.assertLessEqual(
                        _sharp_corners(design, route),
                        _sharp_corners(design0, route0),
                    )
                    if miss0 <= 1e-5:
                        np.testing.assert_array_equal(
                            route.get_points(), route0.get_points()
                        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
