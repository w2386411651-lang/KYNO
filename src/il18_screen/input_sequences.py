"""Recover original protein-chain sequences from prediction task inputs."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Literal

import yaml

PredictionInputTool = Literal["Boltz-2", "AlphaFold 3"]
InputSequenceMap = dict[str, tuple[tuple[str, str], ...]]
_INPUT_SCAN_MAX_DEPTH = 6
_INPUT_SCAN_MAX_FILES = 10_000
_INPUT_FILE_MAX_BYTES = 16 * 1024 * 1024
_PREDICTION_OUTPUT_DIRECTORIES = frozenset(
    {
        "analyses",
        "logs",
        "output",
        "outputs",
        "predictions",
        "processed",
        "results",
    }
)


def resolve_prediction_input_sequences(
    source: Path,
    *,
    source_tool: PredictionInputTool,
) -> InputSequenceMap:
    """Return original protein chains keyed by the submitted candidate name.

    The source may be one input file or an input folder.  Only supplied sequence
    text is returned; structures are never reverse-translated into sequences.
    """

    root = source.expanduser()
    if not root.exists():
        return {}
    if source_tool == "Boltz-2":
        paths = _input_files(root, {".yaml", ".yml"})
        result: InputSequenceMap = {}
        for path in paths:
            try:
                raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, yaml.YAMLError):
                continue
            chains = _boltz_protein_chains(raw)
            if chains:
                _store_sequences(result, path.stem, chains)
        return {name: chains for name, chains in result.items() if chains}
    paths = _input_files(root, {".json"})
    result = {}
    for path in paths:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        rows = raw if isinstance(raw, list) else [raw]
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                continue
            chains = _af3_protein_chains(row)
            if not chains:
                continue
            name = str(row.get("name") or "").strip()
            candidate_name = name or (
                path.stem if len(rows) == 1 else f"{path.stem}_{index:04d}"
            )
            _store_sequences(result, candidate_name, chains)
    return {name: chains for name, chains in result.items() if chains}


def _input_files(root: Path, suffixes: set[str]) -> list[Path]:
    if root.is_file():
        return [root] if _is_bounded_input_file(root, suffixes) else []

    resolved_root = root.resolve()
    paths: list[Path] = []
    for directory, child_directories, filenames in os.walk(
        resolved_root,
        topdown=True,
        followlinks=False,
    ):
        current = Path(directory)
        try:
            depth = len(current.relative_to(resolved_root).parts)
        except ValueError:
            child_directories.clear()
            continue
        child_directories[:] = sorted(
            name
            for name in child_directories
            if name.casefold() not in _PREDICTION_OUTPUT_DIRECTORIES
            and not (current / name).is_symlink()
        )
        if depth >= _INPUT_SCAN_MAX_DEPTH:
            child_directories.clear()
        for filename in sorted(filenames):
            path = current / filename
            if _is_bounded_input_file(path, suffixes):
                paths.append(path)
                if len(paths) >= _INPUT_SCAN_MAX_FILES:
                    return paths
    return paths


def _is_bounded_input_file(path: Path, suffixes: set[str]) -> bool:
    if path.suffix.casefold() not in suffixes or path.is_symlink():
        return False
    try:
        return path.is_file() and path.stat().st_size <= _INPUT_FILE_MAX_BYTES
    except OSError:
        return False


def _boltz_protein_chains(raw: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(raw, dict):
        return ()
    rows = raw.get("sequences")
    if not isinstance(rows, list):
        return ()
    chains: list[tuple[str, str]] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("protein"), dict):
            continue
        protein = row["protein"]
        sequence = _normalise_sequence(protein.get("sequence"))
        if not sequence:
            continue
        identifiers = _chain_identifiers(protein.get("id"), start=len(chains))
        chains.extend((identifier, sequence) for identifier in identifiers)
    return tuple(chains)


def _af3_protein_chains(raw: dict[object, object]) -> tuple[tuple[str, str], ...]:
    rows = raw.get("sequences")
    if not isinstance(rows, list):
        return ()
    chains: list[tuple[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        native_protein = row.get("protein")
        legacy_protein = row.get("proteinChain")
        if (
            isinstance(native_protein, dict)
            and isinstance(legacy_protein, dict)
            and native_protein != legacy_protein
        ):
            return ()
        protein = native_protein
        if not isinstance(protein, dict):
            protein = legacy_protein
        if not isinstance(protein, dict):
            continue
        sequence = _normalise_sequence(protein.get("sequence"))
        if not sequence:
            continue
        identifiers = _chain_identifiers(protein.get("id"), start=len(chains))
        try:
            count = max(1, int(protein.get("count", len(identifiers))))
        except (TypeError, ValueError):
            count = len(identifiers)
        if len(identifiers) == 1 and count > 1:
            identifiers = tuple(_chain_label(len(chains) + index) for index in range(count))
        chains.extend((identifier, sequence) for identifier in identifiers[:count])
    return tuple(chains)


def _normalise_sequence(value: object) -> str:
    sequence = re.sub(r"\s+", "", str(value or "")).upper()
    return sequence if re.fullmatch(r"[A-Z*]+", sequence) else ""


def _chain_identifiers(value: object, *, start: int) -> tuple[str, ...]:
    values = value if isinstance(value, list) else [value]
    identifiers = tuple(
        str(item).strip() for item in values if item is not None and str(item).strip()
    )
    if identifiers:
        return identifiers
    return (_chain_label(start),)


def _chain_label(index: int) -> str:
    """Return conventional spreadsheet-style chain labels A..Z, AA..AZ."""

    result = ""
    number = max(0, int(index))
    while True:
        number, remainder = divmod(number, 26)
        result = chr(ord("A") + remainder) + result
        if number == 0:
            return result
        number -= 1


def _store_sequences(
    result: InputSequenceMap,
    candidate_name: str,
    chains: tuple[tuple[str, str], ...],
) -> None:
    existing = result.get(candidate_name)
    if existing is None:
        result[candidate_name] = chains
    elif existing != chains:
        result[candidate_name] = ()
