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
"""Unit tests for solver-neutral materials (Stage 1, step 1.7)."""

import pytest

from qiskit_metal.analyses.simulation import (
    Material,
    UnresolvedMaterialError,
    default_materials,
    materials_provenance,
    resolve_design_materials,
    resolve_material,
)
from qiskit_metal.designs.design_multiplanar import MultiPlanar
from qiskit_metal.renderers.renderer_elmer.elmer_configs import (
    material_to_elmer_dict,
)


def test_default_materials_permittivities_only():
    defaults = default_materials()
    assert defaults["vacuum"]["eps_r"] == pytest.approx(1.0)
    assert defaults["silicon"]["eps_r"] == pytest.approx(11.45)
    assert defaults["sapphire"]["eps_r"] == (9.3, 9.3, 11.5)
    for name, props in defaults.items():
        assert "tan_delta" not in props, f"{name} should not set a default tan_delta"
        assert "conductivity" not in props
        assert "london_depth_m" not in props


def test_resolve_material_precedence_and_unknown_error():
    mat_default = resolve_material("silicon")
    assert mat_default.eps_r == pytest.approx(11.45)
    assert mat_default.tan_delta is None

    mat_layer = resolve_material(
        "silicon", layer_row={"eps_r": 11.6, "tan_delta": 1e-6}
    )
    assert mat_layer.eps_r == pytest.approx(11.6)
    assert mat_layer.tan_delta == pytest.approx(1e-6)

    mat_override = resolve_material(
        "silicon",
        layer_row={"eps_r": 11.6},
        overrides={"silicon": {"eps_r": 11.9, "tan_delta": 2e-6}},
    )
    assert mat_override.eps_r == pytest.approx(11.9)
    assert mat_override.tan_delta == pytest.approx(2e-6)

    with pytest.raises(UnresolvedMaterialError):
        resolve_material("unobtanium")


def test_anisotropic_material_and_axes_checks():
    sapphire = resolve_material("sapphire")
    assert sapphire.is_anisotropic
    assert sapphire.eps_r_tensor() == (9.3, 9.3, 11.5)
    assert not sapphire.has_non_identity_axes()
    with pytest.raises(ValueError, match="anisotropic"):
        sapphire.eps_r_scalar()

    elmer_dict = material_to_elmer_dict(sapphire)
    assert elmer_dict == {"Relative Permittivity(3)": "9.3 9.3 11.5"}

    rotated = Material(
        name="sapphire_rotated",
        eps_r=(9.3, 9.3, 11.5),
        axes=((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (-1.0, 0.0, 0.0)),
    )
    assert rotated.has_non_identity_axes()
    with pytest.raises(NotImplementedError, match="rotated principal axes"):
        material_to_elmer_dict(rotated)


def test_material_validation_rejects_invalid_eps_r():
    for bad in (-1.0, 0.0, float("inf"), True, (9.3, 11.5), (9.3, -1.0, 11.5)):
        with pytest.raises(ValueError):
            Material(name="bad", eps_r=bad)


def test_resolve_design_materials_and_provenance():
    design = MultiPlanar()
    resolved = resolve_design_materials(design)
    assert "vacuum" in resolved
    assert "silicon" in resolved
    prov = materials_provenance(resolved)
    assert prov["silicon"] == (11.45, "not set")
