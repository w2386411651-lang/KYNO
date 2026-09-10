from pathlib import Path

import pytest

from il18_screen.input_sequences import resolve_prediction_input_sequences


def test_boltz_yaml_input_sequences_are_resolved_per_candidate(tmp_path: Path) -> None:
    source = tmp_path / "input"
    source.mkdir()
    (source / "VHH_0001.yaml").write_text(
        """version: 1
sequences:
- protein:
    id: A
    sequence: TARGETSEQ
- protein:
    id: B
    sequence: VHHSEQ
""",
        encoding="utf-8",
    )

    sequences = resolve_prediction_input_sequences(source, source_tool="Boltz-2")

    assert sequences == {"VHH_0001": (("A", "TARGETSEQ"), ("B", "VHHSEQ"))}


def test_af3_json_sequences_use_submission_order_as_chain_labels(tmp_path: Path) -> None:
    source = tmp_path / "submitted.json"
    source.write_text(
        """[
  {
    "name": "pair_001",
    "sequences": [
      {"proteinChain": {"sequence": "TARGETSEQ", "count": 1}},
      {"proteinChain": {"sequence": "VHHSEQ", "count": 1}}
    ]
  }
]
""",
        encoding="utf-8",
    )

    sequences = resolve_prediction_input_sequences(source, source_tool="AlphaFold 3")

    assert sequences == {"pair_001": (("A", "TARGETSEQ"), ("B", "VHHSEQ"))}


def test_af3_native_protein_sequences_are_resolved(tmp_path: Path) -> None:
    source = tmp_path / "submitted.json"
    source.write_text(
        """{
  "name": "pair_002",
  "sequences": [
    {"protein": {"id": ["A"], "sequence": "TARGETSEQ"}},
    {"protein": {"id": "B", "sequence": "VHHSEQ"}}
  ]
}
""",
        encoding="utf-8",
    )

    sequences = resolve_prediction_input_sequences(source, source_tool="AlphaFold 3")

    assert sequences == {"pair_002": (("A", "TARGETSEQ"), ("B", "VHHSEQ"))}


def test_af3_conflicting_native_and_legacy_protein_fields_fail_closed(
    tmp_path: Path,
) -> None:
    source = tmp_path / "submitted.json"
    source.write_text(
        """{
  "name": "pair_conflict",
  "sequences": [{
    "protein": {"id": "A", "sequence": "TARGETSEQ"},
    "proteinChain": {"id": "A", "sequence": "DIFFERENTSEQ"}
  }]
}
""",
        encoding="utf-8",
    )

    sequences = resolve_prediction_input_sequences(source, source_tool="AlphaFold 3")

    assert sequences == {}


def test_af3_duplicate_candidate_with_conflicting_sequences_fails_closed(
    tmp_path: Path,
) -> None:
    source = tmp_path / "input"
    source.mkdir()
    for filename, sequence in (("first.json", "FIRSTSEQ"), ("second.json", "SECONDSEQ")):
        (source / filename).write_text(
            f'''{{
  "name": "same_candidate",
  "sequences": [{{"protein": {{"id": "A", "sequence": "{sequence}"}}}}]
}}
''',
            encoding="utf-8",
        )

    sequences = resolve_prediction_input_sequences(source, source_tool="AlphaFold 3")

    assert sequences == {}


def test_sequence_recovery_prunes_prediction_outputs_before_reading_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "job"
    input_dir = source / "input"
    output_dir = source / "output" / "predictions" / "candidate"
    input_dir.mkdir(parents=True)
    output_dir.mkdir(parents=True)
    (input_dir / "submitted.json").write_text(
        '{"name":"safe","sequences":[{"protein":{"id":"A","sequence":"TARGETSEQ"}}]}',
        encoding="utf-8",
    )
    forbidden = output_dir / "large_result.json"
    forbidden.write_text("{}", encoding="utf-8")
    original_read_text = Path.read_text

    def guarded_read_text(path: Path, *args: object, **kwargs: object) -> str:
        if path == forbidden:
            raise AssertionError("prediction output must not be scanned as submitted input")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded_read_text)

    sequences = resolve_prediction_input_sequences(source, source_tool="AlphaFold 3")

    assert sequences == {"safe": (("A", "TARGETSEQ"),)}
