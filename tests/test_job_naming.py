from __future__ import annotations

from datetime import date

import pytest

from il18_screen.job_naming import (
    build_job_name,
    normalize_job_name,
    parse_job_name,
    validate_job_name_for_engine,
)


def test_build_job_name_uses_the_canonical_lowercase_order() -> None:
    assert (
        build_job_name(
            rcsb="8UCD",
            run_date=date(2026, 8, 11),
            scope="MD500-1000",
            engine="AF3",
            purpose="Epitope Recheck",
        )
        == "8ucd_20260811_md500-1000_af3_epitope-recheck"
    )


def test_parse_job_name_rejects_noncanonical_new_task_names() -> None:
    parsed = parse_job_name("6y9b_20260811_mda_b2")

    assert parsed.rcsb == "6y9b"
    assert parsed.scope == "mda"
    assert parsed.engine == "b2"

    for invalid in (
        "6Y9B_20260811_mda_b2",
        "6y9b_20260811_md1000-500_af3",
        "6y9b_20260230_mdb_af3",
        "6y9b_20260811_mda_boltz2",
        "steap1_20260811_mda_af3",
    ):
        with pytest.raises(ValueError):
            parse_job_name(invalid)


def test_user_job_names_are_normalized_without_requiring_project_tokens() -> None:
    assert normalize_job_name("il13_20260824") == "il13_20260824"
    assert normalize_job_name("  IL13 20260824  ") == "il13-20260824"
    assert validate_job_name_for_engine("IL13 20260824", "b2") == "il13-20260824"


def test_normalized_job_names_are_path_safe_bounded_and_collision_resistant() -> None:
    first = normalize_job_name("IL13/复查")
    second = normalize_job_name("IL13/终审")
    long_name = normalize_job_name("IL13-" + "candidate" * 20)

    assert first.startswith("il13-")
    assert second.startswith("il13-")
    assert first != second
    assert all(
        character.isascii() and (character.isalnum() or character in "._-")
        for character in first
    )
    assert len(long_name) <= 64
    with pytest.raises(ValueError, match="不能为空"):
        normalize_job_name("   ")
    with pytest.raises(ValueError, match="af3 或 b2"):
        validate_job_name_for_engine("il13", "unknown")
