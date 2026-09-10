from __future__ import annotations

from pathlib import Path

import gemmi
import pytest

from il18_screen.optional_backends import FreeSASABackend


def test_freesasa_group_interface_is_optional(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    generic_complex_structure: gemmi.Structure,
) -> None:
    monkeypatch.setattr(FreeSASABackend, "available", staticmethod(lambda: False))

    result = FreeSASABackend.calculate_interface_groups(
        generic_complex_structure,
        {"B"},
        {"A", "C"},
        tmp_path,
        "fab",
    )

    assert result.status == "not_available"
    assert result.delta_sasa_total is None


def test_freesasa_reports_consistent_side_and_polar_buried_areas(
    tmp_path: Path,
    generic_complex_structure: gemmi.Structure,
) -> None:
    if not FreeSASABackend.available():
        return
    result = FreeSASABackend.calculate_interface(
        generic_complex_structure,
        "B",
        "A",
        tmp_path,
        "reference",
    )
    assert result.status == "success"
    assert result.delta_sasa_total is not None
    assert result.left_buried_area is not None and result.right_buried_area is not None
    assert result.polar_buried_area is not None and result.apolar_buried_area is not None
    assert result.left_buried_area + result.right_buried_area == pytest.approx(
        result.delta_sasa_total, abs=0.1
    )
    assert result.polar_buried_area + result.apolar_buried_area == pytest.approx(
        result.delta_sasa_total, abs=0.1
    )
