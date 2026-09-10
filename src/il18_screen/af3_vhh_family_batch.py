from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, cast

_AMINO_ACIDS = frozenset("ACDEFGHIKLMNPQRSTVWY")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_POLICY_VERSION = re.compile(r"v[0-9][A-Za-z0-9._:+-]{0,47}")
_ANARCII_VERSION = re.compile(r"[0-9][0-9A-Za-z.+-]{0,31}")
_PLAN_KIND = "kyno-af3-fixed75-vhh-family-batch"
_SCHEMA_VERSION = 2
_PLAN_FIELDS_V1 = frozenset(
    {
        "schema_version",
        "plan_kind",
        "input_set_sha256",
        "policy_version",
        "policy_sha256",
        "tool_sha256",
        "metric_graph_sha256",
        "numbering_profiles",
        "candidate_graph",
        "execution_policy",
        "counts",
        "exact_alias_groups",
        "families",
        "assignments",
        "plan_sha256",
    }
)
_PLAN_FIELDS_V2 = _PLAN_FIELDS_V1 | frozenset({"trust_contract"})
_TRUST_CONTRACT_FIELDS = frozenset(
    {
        "candidate_graph_role",
        "required_server_receipt",
        "required_server_receipt_kind",
        "required_server_receipt_fields",
        "server_verifier_contract",
        "edge_acceptance",
        "numbering_failure",
    }
)
_SERVER_RECEIPT_KIND = "vhh-family-server-graph-verification"
_SERVER_RECEIPT_FIELDS = (
    "schema_version",
    "receipt_kind",
    "source_set_sha256",
    "proposed_graph_sha256",
    "server_graph_sha256",
    "server_policy_sha256",
    "server_tool_sha256",
    "approval_benchmark_sha256",
    "server_numbering_profiles",
    "verified_direct_edge_count",
    "receipt_sha256",
)


def _trust_contract() -> dict[str, object]:
    return {
        "candidate_graph_role": "client_proposal",
        "required_server_receipt": "server_verified",
        "required_server_receipt_kind": _SERVER_RECEIPT_KIND,
        "required_server_receipt_fields": list(_SERVER_RECEIPT_FIELDS),
        "server_verifier_contract": "release-owned-anarci-imgt-hmm-v1",
        "edge_acceptance": "client-subset-of-server",
        "numbering_failure": "singleton-full-official",
    }


_ASSIGNMENT_FIELDS = frozenset(
    {
        "sequence_sha256",
        "family_id",
        "representative_sha256",
        "role",
        "relationship",
        "planned_search",
        "initial_phase",
        "numbering_status",
        "reason_code",
        "singleton",
    }
)
_FAMILY_FIELDS = frozenset(
    {
        "family_id",
        "representative_sha256",
        "sequence_sha256s",
        "member_order",
        "lane_width",
    }
)
_ALIAS_FIELDS = frozenset({"sequence_sha256", "item_sha256s"})


def _digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def _digest_json(value: object) -> str:
    return _digest_bytes(_canonical_json(value))


def _metric_graph_payload(
    *,
    sequence_sha256s: tuple[str, ...],
    adjacency: tuple[int, ...],
    policy_sha256: str,
    numbering_profiles: tuple[tuple[str, str, str], ...],
) -> dict[str, object]:
    return {
        "sequence_sha256s": list(sequence_sha256s),
        "adjacency_hex": [format(row, "x") for row in adjacency],
        "policy_sha256": policy_sha256,
        "numbering_profiles": [list(profile) for profile in numbering_profiles],
    }


def _metric_graph_digest(
    *,
    sequence_sha256s: tuple[str, ...],
    adjacency: tuple[int, ...],
    policy_sha256: str,
    numbering_profiles: tuple[tuple[str, str, str], ...],
) -> str:
    return _digest_json(
        _metric_graph_payload(
            sequence_sha256s=sequence_sha256s,
            adjacency=adjacency,
            policy_sha256=policy_sha256,
            numbering_profiles=numbering_profiles,
        )
    )


def _require_sha256(value: object, *, field: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")
    return value


def _require_exact_dict(value: object, *, fields: frozenset[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError(f"{label} schema is invalid")
    return cast(dict[str, Any], value)


def _require_canonical_sha256_list(
    value: object, *, label: str, allow_empty: bool = False
) -> tuple[str, ...]:
    if not isinstance(value, list) or (not value and not allow_empty):
        raise ValueError(f"{label} is invalid")
    digests = tuple(value)
    if not all(
        isinstance(digest, str) and _SHA256.fullmatch(digest) is not None for digest in digests
    ) or digests != tuple(sorted(set(digests))):
        raise ValueError(f"{label} is invalid")
    return cast(tuple[str, ...], digests)


def _require_policy_version(value: object) -> str:
    if not isinstance(value, str) or _POLICY_VERSION.fullmatch(value) is None:
        raise ValueError("metric graph policy version is invalid")
    return value


def _require_numbering_profile(raw: object) -> tuple[str, str, str]:
    if not isinstance(raw, (tuple, list)) or len(raw) != 3:
        raise ValueError("metric numbering profile is invalid")
    scheme, backend, backend_version = raw
    if (
        scheme != "imgt"
        or backend != "ANARCII"
        or not isinstance(backend_version, str)
        or _ANARCII_VERSION.fullmatch(backend_version) is None
    ):
        raise ValueError("metric numbering profile is invalid")
    return (scheme, backend, backend_version)


def _validate_adjacency(digests: tuple[str, ...], adjacency: tuple[int, ...]) -> None:
    if len(adjacency) != len(digests):
        raise ValueError("metric graph adjacency size is invalid")
    allowed_bits = (1 << len(digests)) - 1
    for index, row in enumerate(adjacency):
        if row < 0 or row & ~allowed_bits or not row & (1 << index):
            raise ValueError("metric graph adjacency is invalid")
    for left_index, row in enumerate(adjacency):
        for right_index in range(left_index + 1, len(adjacency)):
            left_to_right = bool(row & (1 << right_index))
            right_to_left = bool(adjacency[right_index] & (1 << left_index))
            if left_to_right != right_to_left:
                raise ValueError("metric graph must contain symmetric direct edges")


def _canonical_vhh(sequence: str) -> str:
    canonical = "".join(sequence.split()).upper()
    if not 90 <= len(canonical) <= 140 or set(canonical) - _AMINO_ACIDS:
        raise ValueError("fixed75 family item requires a 90-140 aa protein sequence")
    return canonical


@dataclass(frozen=True, slots=True)
class Fixed75VhhBatchItem:
    """One VHH identity extracted by the existing fixed75 input validator."""

    item_id: str
    vhh_sequence: str


@dataclass(frozen=True, slots=True)
class _Family:
    family_id: str
    representative_sha256: str
    sequence_sha256s: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FamilyMetricGraphView:
    """Stable desktop view of the server metric module's public graph contract."""

    sequence_sha256s: tuple[str, ...]
    adjacency: tuple[int, ...]
    policy_version: str
    policy_sha256: str
    numbering_profiles: tuple[tuple[str, str, str], ...]
    numbering_failed_sha256s: tuple[str, ...]
    graph_sha256: str


def _candidate_graph_manifest(graph: FamilyMetricGraphView) -> dict[str, object]:
    return {
        **_metric_graph_payload(
            sequence_sha256s=graph.sequence_sha256s,
            adjacency=graph.adjacency,
            policy_sha256=graph.policy_sha256,
            numbering_profiles=graph.numbering_profiles,
        ),
        "graph_sha256": graph.graph_sha256,
    }


def _family_identity(
    *,
    input_set_sha256: str,
    metric_graph_sha256: str,
    policy_sha256: str,
    representative_sha256: str,
    sequence_sha256s: tuple[str, ...],
    numbering_failed_sha256s: tuple[str, ...],
    tool_sha256: str,
) -> str:
    return _digest_json(
        {
            "kind": "kyno-vhh-family-v1",
            "input_set_sha256": input_set_sha256,
            "metric_graph_sha256": metric_graph_sha256,
            "policy_sha256": policy_sha256,
            "representative_sha256": representative_sha256,
            "sequence_sha256s": list(sequence_sha256s),
            "numbering_failed_sha256s": list(numbering_failed_sha256s),
            "tool_sha256": tool_sha256,
        }
    )


def _build_deterministic_families(
    graph: FamilyMetricGraphView,
    *,
    input_set_sha256: str,
    tool_sha256: str,
) -> tuple[_Family, ...]:
    digests = graph.sequence_sha256s
    failed_indices = {
        index
        for index, digest in enumerate(digests)
        if digest in graph.numbering_failed_sha256s
    }
    failed_bits = sum(1 << index for index in failed_indices)
    adjacency = tuple(
        (1 << index) if index in failed_indices else row & ~failed_bits
        for index, row in enumerate(graph.adjacency)
    )
    uncovered = (1 << len(digests)) - 1
    families: list[_Family] = []
    while uncovered:
        candidates = [index for index in range(len(digests)) if uncovered & (1 << index)]
        representative_index = min(
            candidates,
            key=lambda index: (
                -(adjacency[index] & uncovered).bit_count(),
                digests[index],
            ),
        )
        covered = adjacency[representative_index] & uncovered
        member_sha256s = tuple(
            digest for index, digest in enumerate(digests) if covered & (1 << index)
        )
        representative_sha256 = digests[representative_index]
        family_id = _family_identity(
            input_set_sha256=input_set_sha256,
            metric_graph_sha256=graph.graph_sha256,
            policy_sha256=graph.policy_sha256,
            representative_sha256=representative_sha256,
            sequence_sha256s=member_sha256s,
            numbering_failed_sha256s=tuple(
                digest for digest in member_sha256s if digest in graph.numbering_failed_sha256s
            ),
            tool_sha256=tool_sha256,
        )
        families.append(_Family(family_id, representative_sha256, member_sha256s))
        uncovered &= ~covered
    return tuple(families)


def _family_assignment(
    *,
    sequence_sha256: str,
    representative_sha256: str,
    family_id: str,
    family_size: int,
    numbering_failed: bool,
) -> dict[str, str | bool]:
    is_representative = sequence_sha256 == representative_sha256
    return {
        "sequence_sha256": sequence_sha256,
        "family_id": family_id,
        "representative_sha256": representative_sha256,
        "role": "representative" if is_representative else "member",
        "relationship": "self" if is_representative else "direct",
        "planned_search": "full-official" if is_representative else "representative-pool",
        "initial_phase": "official_pending" if is_representative else "waiting_rep",
        "numbering_status": "failed" if numbering_failed else "numbered",
        "reason_code": (
            "imgt_numbering_unavailable"
            if numbering_failed
            else "direct_representative"
            if is_representative
            else "direct_candidate_edge"
        ),
        "singleton": family_size == 1,
    }


def _validate_candidate_graph_manifest(
    raw: object, *, policy_version: object
) -> FamilyMetricGraphView:
    expected_fields = {
        "sequence_sha256s",
        "adjacency_hex",
        "policy_sha256",
        "numbering_profiles",
        "graph_sha256",
    }
    if not isinstance(raw, dict) or set(raw) != expected_fields:
        raise ValueError("candidate graph manifest is invalid")

    raw_digests = raw["sequence_sha256s"]
    if not isinstance(raw_digests, list) or not raw_digests:
        raise ValueError("candidate graph sequence identities are invalid")
    digests = tuple(raw_digests)
    if not all(
        isinstance(digest, str) and _SHA256.fullmatch(digest) is not None for digest in digests
    ) or digests != tuple(sorted(set(digests))):
        raise ValueError("candidate graph sequence identities are invalid")

    raw_rows = raw["adjacency_hex"]
    if not isinstance(raw_rows, list) or len(raw_rows) != len(digests):
        raise ValueError("candidate graph adjacency is invalid")
    if not all(
        isinstance(row, str)
        and re.fullmatch(r"[0-9a-f]+", row) is not None
        and format(int(row, 16), "x") == row
        for row in raw_rows
    ):
        raise ValueError("candidate graph adjacency is invalid")
    adjacency = tuple(int(row, 16) for row in raw_rows)

    policy_sha256 = _require_sha256(raw["policy_sha256"], field="candidate graph policy_sha256")
    raw_profiles = raw["numbering_profiles"]
    if not isinstance(raw_profiles, list):
        raise ValueError("candidate graph numbering profiles are invalid")
    profiles: list[tuple[str, str, str]] = []
    for profile in raw_profiles:
        if not isinstance(profile, list) or len(profile) != 3:
            raise ValueError("candidate graph numbering profiles are invalid")
        profiles.append(_require_numbering_profile(profile))
    numbering_profiles = tuple(profiles)
    graph_sha256 = _require_sha256(raw["graph_sha256"], field="candidate graph graph_sha256")
    if graph_sha256 != _metric_graph_digest(
        sequence_sha256s=digests,
        adjacency=adjacency,
        policy_sha256=policy_sha256,
        numbering_profiles=numbering_profiles,
    ):
        raise ValueError("metric graph digest mismatch")
    return _validate_metric_graph_view(
        FamilyMetricGraphView(
            sequence_sha256s=digests,
            adjacency=adjacency,
            policy_version=_require_policy_version(policy_version),
            policy_sha256=policy_sha256,
            numbering_profiles=numbering_profiles,
            numbering_failed_sha256s=(),
            graph_sha256=graph_sha256,
        ),
        expected_sha256s=digests,
    )


def _validate_metric_graph_view(
    graph: object, *, expected_sha256s: tuple[str, ...]
) -> FamilyMetricGraphView:
    if not isinstance(graph, FamilyMetricGraphView):
        raise ValueError("metric provider returned an invalid graph view")
    digests = graph.sequence_sha256s
    if digests != expected_sha256s or any(_SHA256.fullmatch(digest) is None for digest in digests):
        raise ValueError("metric graph sequence identities do not match the batch")
    adjacency = graph.adjacency
    if not all(isinstance(row, int) and not isinstance(row, bool) for row in adjacency):
        raise ValueError("metric graph adjacency is invalid")
    _validate_adjacency(digests, adjacency)

    policy_version = _require_policy_version(graph.policy_version)
    policy_sha256 = _require_sha256(graph.policy_sha256, field="policy_sha256")
    if len(graph.numbering_profiles) > 16:
        raise ValueError("metric numbering profiles are invalid")
    profiles: list[tuple[str, str, str]] = []
    for raw_profile in graph.numbering_profiles:
        profiles.append(_require_numbering_profile(raw_profile))
    numbering_profiles = tuple(sorted(set(profiles)))
    if numbering_profiles != graph.numbering_profiles:
        raise ValueError("metric numbering profiles are not canonical")
    if len(numbering_profiles) > 1:
        raise ValueError("metric numbering profiles are not pinned")

    failures = graph.numbering_failed_sha256s
    if not isinstance(failures, tuple) or not all(
        isinstance(digest, str) and _SHA256.fullmatch(digest) is not None for digest in failures
    ):
        raise ValueError("metric numbering failure identities are invalid")
    if failures != tuple(sorted(set(failures))):
        raise ValueError("metric numbering failure identities are invalid")
    if not set(failures).issubset(digests):
        raise ValueError("metric numbering failure identities do not match the batch")

    graph_sha256 = _require_sha256(graph.graph_sha256, field="metric_graph_sha256")
    if graph_sha256 != _metric_graph_digest(
        sequence_sha256s=digests,
        adjacency=adjacency,
        policy_sha256=policy_sha256,
        numbering_profiles=numbering_profiles,
    ):
        raise ValueError("metric graph digest mismatch")
    return FamilyMetricGraphView(
        sequence_sha256s=digests,
        adjacency=adjacency,
        policy_version=policy_version,
        policy_sha256=policy_sha256,
        numbering_profiles=numbering_profiles,
        numbering_failed_sha256s=failures,
        graph_sha256=graph_sha256,
    )


def _validate_plan_candidate_graph(payload: dict[str, Any]) -> None:
    schema_version = payload.get("schema_version")
    if type(schema_version) is not int or schema_version not in {1, 2}:
        raise ValueError("family plan schema is invalid")
    _require_exact_dict(
        payload,
        fields=_PLAN_FIELDS_V1 if schema_version == 1 else _PLAN_FIELDS_V2,
        label="family plan",
    )
    if payload.get("plan_kind") != _PLAN_KIND:
        raise ValueError("family plan schema is invalid")
    if schema_version == 2:
        trust_contract = _require_exact_dict(
            payload.get("trust_contract"),
            fields=_TRUST_CONTRACT_FIELDS,
            label="family plan trust contract",
        )
        if trust_contract != _trust_contract():
            raise ValueError("family plan trust contract is invalid")

    input_set_sha256 = _require_sha256(payload.get("input_set_sha256"), field="input_set_sha256")
    policy_version = _require_policy_version(payload.get("policy_version"))
    policy_sha256 = _require_sha256(payload.get("policy_sha256"), field="policy_sha256")
    tool_sha256 = _require_sha256(payload.get("tool_sha256"), field="tool_sha256")
    graph = _validate_candidate_graph_manifest(
        payload.get("candidate_graph"), policy_version=policy_version
    )
    if payload.get("metric_graph_sha256") != graph.graph_sha256:
        raise ValueError("plan metric graph identity mismatch")
    if policy_sha256 != graph.policy_sha256:
        raise ValueError("plan metric graph policy mismatch")
    if payload.get("numbering_profiles") != [list(profile) for profile in graph.numbering_profiles]:
        raise ValueError("plan metric graph numbering profiles mismatch")

    execution_policy = _require_exact_dict(
        payload.get("execution_policy"),
        fields=frozenset({"family_lane_width", "promotion_scope", "full_official_query_only"}),
        label="execution policy",
    )
    if type(execution_policy.get("family_lane_width")) is not int or execution_policy != {
        "family_lane_width": 1,
        "promotion_scope": "family-only",
        "full_official_query_only": "continue-with-warning",
    }:
        raise ValueError("execution policy schema is invalid")

    raw_aliases = payload.get("exact_alias_groups")
    if not isinstance(raw_aliases, list):
        raise ValueError("exact alias schema is invalid")
    alias_sequences: list[str] = []
    item_rows: list[dict[str, str]] = []
    seen_items: set[str] = set()
    for raw_alias in raw_aliases:
        alias = _require_exact_dict(raw_alias, fields=_ALIAS_FIELDS, label="exact alias")
        sequence_sha256 = _require_sha256(
            alias.get("sequence_sha256"), field="alias sequence_sha256"
        )
        item_sha256s = _require_canonical_sha256_list(
            alias.get("item_sha256s"), label="alias item identities"
        )
        if seen_items.intersection(item_sha256s):
            raise ValueError("exact alias item identities are duplicated")
        seen_items.update(item_sha256s)
        alias_sequences.append(sequence_sha256)
        item_rows.extend(
            {"item_sha256": item_sha256, "sequence_sha256": sequence_sha256}
            for item_sha256 in item_sha256s
        )
    if tuple(alias_sequences) != graph.sequence_sha256s:
        raise ValueError("exact aliases do not cover the candidate graph")
    if (
        _digest_json(
            sorted(item_rows, key=lambda row: (row["item_sha256"], row["sequence_sha256"]))
        )
        != input_set_sha256
    ):
        raise ValueError("input set digest mismatch")

    raw_assignments = payload.get("assignments")
    if not isinstance(raw_assignments, list):
        raise ValueError("family plan assignment schema is invalid")
    indexes = {digest: index for index, digest in enumerate(graph.sequence_sha256s)}
    assignments: dict[str, dict[str, Any]] = {}
    numbered_assignments = 0
    for raw_assignment in raw_assignments:
        assignment = _require_exact_dict(
            raw_assignment, fields=_ASSIGNMENT_FIELDS, label="family plan assignment"
        )
        sequence_sha256 = _require_sha256(
            assignment.get("sequence_sha256"), field="assignment sequence_sha256"
        )
        representative_sha256 = _require_sha256(
            assignment.get("representative_sha256"),
            field="assignment representative_sha256",
        )
        family_id = _require_sha256(assignment.get("family_id"), field="assignment family_id")
        if (
            sequence_sha256 in assignments
            or sequence_sha256 not in indexes
            or representative_sha256 not in indexes
        ):
            raise ValueError("family plan assignment is outside the candidate graph")
        numbering_status = assignment.get("numbering_status")
        relationship = assignment.get("relationship")
        if numbering_status == "failed":
            if assignment != {
                "sequence_sha256": sequence_sha256,
                "family_id": family_id,
                "representative_sha256": sequence_sha256,
                "role": "representative",
                "relationship": "self",
                "planned_search": "full-official",
                "initial_phase": "official_pending",
                "numbering_status": "failed",
                "reason_code": "imgt_numbering_unavailable",
                "singleton": True,
            }:
                raise ValueError("failed assignment must be a singleton full-official search")
        elif numbering_status == "numbered" and relationship == "self":
            numbered_assignments += 1
            if (
                representative_sha256 != sequence_sha256
                or assignment.get("role") != "representative"
                or assignment.get("planned_search") != "full-official"
                or assignment.get("initial_phase") != "official_pending"
                or assignment.get("reason_code") != "direct_representative"
                or not isinstance(assignment.get("singleton"), bool)
            ):
                raise ValueError("representative assignment is invalid")
        elif numbering_status == "numbered" and relationship == "direct":
            numbered_assignments += 1
            member_index = indexes[sequence_sha256]
            representative_index = indexes[representative_sha256]
            if (
                sequence_sha256 == representative_sha256
                or not graph.adjacency[member_index] & (1 << representative_index)
                or assignment.get("role") != "member"
                or assignment.get("planned_search") != "representative-pool"
                or assignment.get("initial_phase") != "waiting_rep"
                or assignment.get("reason_code") != "direct_candidate_edge"
                or assignment.get("singleton") is not False
            ):
                raise ValueError("direct assignment is absent or inconsistent")
        else:
            raise ValueError("family plan assignment relationship is invalid")
        assignments[sequence_sha256] = assignment
    if tuple(sorted(assignments)) != graph.sequence_sha256s:
        raise ValueError("family plan assignments do not cover the candidate graph")
    if numbered_assignments and len(graph.numbering_profiles) != 1:
        raise ValueError("numbered assignments require one pinned numbering profile")

    raw_families = payload.get("families")
    if not isinstance(raw_families, list):
        raise ValueError("family table schema is invalid")
    family_ids: list[str] = []
    covered_sequences: set[str] = set()
    for raw_family in raw_families:
        family = _require_exact_dict(raw_family, fields=_FAMILY_FIELDS, label="family table")
        family_id = _require_sha256(family.get("family_id"), field="family_id")
        representative_sha256 = _require_sha256(
            family.get("representative_sha256"), field="family representative_sha256"
        )
        sequence_sha256s = _require_canonical_sha256_list(
            family.get("sequence_sha256s"), label="family sequence identities"
        )
        member_order = _require_canonical_sha256_list(
            family.get("member_order"),
            label="family member order",
            allow_empty=True,
        )
        if (
            type(family.get("lane_width")) is not int
            or family.get("lane_width") != 1
            or representative_sha256 not in sequence_sha256s
            or member_order
            != tuple(digest for digest in sequence_sha256s if digest != representative_sha256)
            or covered_sequences.intersection(sequence_sha256s)
        ):
            raise ValueError("family table is invalid")
        family_assignments = [assignments[digest] for digest in sequence_sha256s]
        if any(
            assignment["family_id"] != family_id
            or assignment["representative_sha256"] != representative_sha256
            or assignment["singleton"] is not (len(sequence_sha256s) == 1)
            for assignment in family_assignments
        ):
            raise ValueError("family table and assignments disagree")
        representative_assignment = assignments[representative_sha256]
        if representative_assignment["relationship"] != "self":
            raise ValueError("family has no unique self representative")
        failed_sha256s = tuple(
            digest
            for digest in sequence_sha256s
            if assignments[digest]["numbering_status"] == "failed"
        )
        expected_family_id = _family_identity(
            input_set_sha256=input_set_sha256,
            metric_graph_sha256=graph.graph_sha256,
            policy_sha256=policy_sha256,
            representative_sha256=representative_sha256,
            sequence_sha256s=sequence_sha256s,
            numbering_failed_sha256s=failed_sha256s,
            tool_sha256=tool_sha256,
        )
        if family_id != expected_family_id:
            raise ValueError("family identity digest mismatch")
        family_ids.append(family_id)
        covered_sequences.update(sequence_sha256s)
    if tuple(family_ids) != tuple(sorted(set(family_ids))) or covered_sequences != set(
        graph.sequence_sha256s
    ):
        raise ValueError("family table does not partition the candidate graph")

    failed_sha256s = tuple(
        digest
        for digest in graph.sequence_sha256s
        if assignments[digest]["numbering_status"] == "failed"
    )
    graph_with_failures = FamilyMetricGraphView(
        sequence_sha256s=graph.sequence_sha256s,
        adjacency=graph.adjacency,
        policy_version=graph.policy_version,
        policy_sha256=graph.policy_sha256,
        numbering_profiles=graph.numbering_profiles,
        numbering_failed_sha256s=failed_sha256s,
        graph_sha256=graph.graph_sha256,
    )
    expected_families = _build_deterministic_families(
        graph_with_failures,
        input_set_sha256=input_set_sha256,
        tool_sha256=tool_sha256,
    )
    expected_representatives = {
        digest: family.representative_sha256
        for family in expected_families
        for digest in family.sequence_sha256s
    }
    expected_family_ids = {
        digest: family.family_id
        for family in expected_families
        for digest in family.sequence_sha256s
    }
    expected_family_sizes = {
        digest: len(family.sequence_sha256s)
        for family in expected_families
        for digest in family.sequence_sha256s
    }
    expected_family_rows = [
        {
            "family_id": family.family_id,
            "representative_sha256": family.representative_sha256,
            "sequence_sha256s": list(family.sequence_sha256s),
            "member_order": [
                digest
                for digest in family.sequence_sha256s
                if digest != family.representative_sha256
            ],
            "lane_width": 1,
        }
        for family in sorted(expected_families, key=lambda value: value.family_id)
    ]
    expected_assignment_rows = [
        _family_assignment(
            sequence_sha256=digest,
            representative_sha256=expected_representatives[digest],
            family_id=expected_family_ids[digest],
            family_size=expected_family_sizes[digest],
            numbering_failed=digest in failed_sha256s,
        )
        for digest in graph.sequence_sha256s
    ]
    if raw_families != expected_family_rows or raw_assignments != expected_assignment_rows:
        raise ValueError("family table does not match the deterministic family plan")

    counts = _require_exact_dict(
        payload.get("counts"),
        fields=frozenset({"source_items", "exact_unique_sequences", "families"}),
        label="family counts",
    )
    expected_counts = {
        "source_items": len(seen_items),
        "exact_unique_sequences": len(graph.sequence_sha256s),
        "families": len(raw_families),
    }
    if any(type(value) is not int for value in counts.values()) or counts != expected_counts:
        raise ValueError("family counts schema is invalid")


class _RuntimeCandidateGraph(Protocol):
    sequence_sha256s: Iterable[object]
    adjacency: Iterable[object]
    policy_version: object
    policy_sha256: object
    numbering_profiles: Iterable[object]
    graph_sha256: object


class FamilyMetricGraphProvider(Protocol):
    @property
    def tool_sha256(self) -> str: ...

    def build_candidate_graph(
        self, sequences_by_sha256: Mapping[str, str]
    ) -> FamilyMetricGraphView: ...


class RuntimeFamilyMetricAdapter:
    """Thin adapter over ``build_candidate_graph`` and an injected ANARCII numberer."""

    def __init__(
        self,
        *,
        graph_builder: Callable[..., object],
        numberer: object,
        policy: object,
        tool_sha256: str,
    ) -> None:
        self._graph_builder = graph_builder
        self._numberer = numberer
        self._policy = policy
        self.tool_sha256 = _require_sha256(tool_sha256, field="tool_sha256")

    def build_candidate_graph(
        self, sequences_by_sha256: Mapping[str, str]
    ) -> FamilyMetricGraphView:
        recording_numberer = _RecordingImgtNumberer(self._numberer)
        try:
            raw = self._graph_builder(
                dict(sequences_by_sha256),
                numberer=recording_numberer,
                policy=self._policy,
            )
        except Exception:
            raise RuntimeError("family metric graph build failed") from None
        graph = cast(_RuntimeCandidateGraph, raw)
        sequence_sha256s = tuple(graph.sequence_sha256s)
        if not all(isinstance(value, str) for value in sequence_sha256s):
            raise ValueError("metric graph contains an invalid sequence identity")
        digests = cast(tuple[str, ...], sequence_sha256s)
        if digests != tuple(sorted(sequences_by_sha256)):
            raise ValueError("metric graph sequence identities do not match the batch")
        if any(_SHA256.fullmatch(digest) is None for digest in digests):
            raise ValueError("metric graph contains an invalid sequence identity")

        adjacency = tuple(graph.adjacency)
        if not all(isinstance(row, int) and not isinstance(row, bool) for row in adjacency):
            raise ValueError("metric graph adjacency is invalid")
        rows = cast(tuple[int, ...], adjacency)
        _validate_adjacency(digests, rows)

        policy_version = _require_policy_version(graph.policy_version)
        policy_sha256 = _require_sha256(graph.policy_sha256, field="policy_sha256")
        graph_sha256 = _require_sha256(graph.graph_sha256, field="metric_graph_sha256")
        raw_profiles = tuple(graph.numbering_profiles)
        profiles: list[tuple[str, str, str]] = []
        for raw_profile in raw_profiles:
            if not isinstance(raw_profile, (tuple, list)) or len(raw_profile) != 3:
                raise ValueError("metric numbering profile is invalid")
            profile = tuple(raw_profile)
            if not all(isinstance(value, str) and value for value in profile):
                raise ValueError("metric numbering profile is invalid")
            profiles.append(cast(tuple[str, str, str], profile))
        normalized_profiles = tuple(sorted(set(profiles)))
        view = FamilyMetricGraphView(
            sequence_sha256s=digests,
            adjacency=rows,
            policy_version=policy_version,
            policy_sha256=policy_sha256,
            numbering_profiles=normalized_profiles,
            numbering_failed_sha256s=tuple(
                sorted(
                    recording_numberer.failed_sha256s
                    | (set(digests) - recording_numberer.attempted_sha256s)
                )
            ),
            graph_sha256=graph_sha256,
        )
        return _validate_metric_graph_view(view, expected_sha256s=digests)


class _RecordingImgtNumberer:
    """Record controlled per-digest failures without retaining backend error text."""

    def __init__(self, delegate: object) -> None:
        self._delegate = delegate
        self.attempted_sha256s: set[str] = set()
        self.failed_sha256s: set[str] = set()

    def number_many_imgt(self, sequences_by_sha256: Mapping[str, str]) -> dict[str, object | None]:
        self.attempted_sha256s.update(sequences_by_sha256)
        method = getattr(self._delegate, "number_many_imgt", None)
        if callable(method):
            try:
                raw = method(dict(sequences_by_sha256))
            except Exception:
                raw = None
            if isinstance(raw, Mapping):
                results = {
                    digest: (raw[digest] if digest in raw else self.number_imgt(sequence))
                    for digest, sequence in sequences_by_sha256.items()
                }
            else:
                results = {
                    digest: self.number_imgt(sequence)
                    for digest, sequence in sequences_by_sha256.items()
                }
        else:
            results = {
                digest: self.number_imgt(sequence)
                for digest, sequence in sequences_by_sha256.items()
            }
        self.failed_sha256s.update(digest for digest, result in results.items() if result is None)
        return results

    def number_imgt(self, sequence: str) -> object | None:
        canonical = "".join(sequence.split()).upper()
        digest = _digest_bytes(canonical.encode("ascii"))
        self.attempted_sha256s.add(digest)
        method = getattr(self._delegate, "number_imgt", None)
        if not callable(method):
            self.failed_sha256s.add(digest)
            return None
        try:
            result = method(canonical)
        except Exception:
            result = None
        if result is None:
            self.failed_sha256s.add(digest)
        return cast(object | None, result)


def _decode_plan_payload(value: object) -> object | None:
    if not isinstance(value, bytes):
        return None
    try:
        return cast(object, json.loads(value.decode("ascii")))
    except (AttributeError, UnicodeError, json.JSONDecodeError):
        return None


@dataclass(frozen=True, slots=True)
class FamilyBatchPlan:
    plan_sha256: str
    canonical_json: bytes

    def __post_init__(self) -> None:
        _require_sha256(self.plan_sha256, field="plan_sha256")
        payload = _decode_plan_payload(self.canonical_json)
        if payload is None:
            raise ValueError("family batch plan manifest is invalid") from None
        if not isinstance(payload, dict) or _canonical_json(payload) != self.canonical_json:
            raise ValueError("family batch plan manifest is not canonical")
        body = dict(payload)
        embedded_digest = body.pop("plan_sha256", None)
        if embedded_digest != self.plan_sha256 or _digest_json(body) != self.plan_sha256:
            raise ValueError("family batch plan digest mismatch")
        _validate_plan_candidate_graph(cast(dict[str, Any], payload))

    def to_manifest(self) -> dict[str, Any]:
        payload = json.loads(self.canonical_json)
        if not isinstance(payload, dict):
            raise ValueError("family batch plan manifest is invalid")
        return cast(dict[str, Any], payload)

    @property
    def is_client_proposal(self) -> bool:
        """Return true only for the explicit schema-2 server-verification contract."""

        payload = self.to_manifest()
        return (
            payload.get("schema_version") == 2
            and payload.get("trust_contract") == _trust_contract()
        )


class FamilyBatchPlanBuilder:
    """Build a deterministic, sequence-free family plan from validated fixed75 items."""

    def __init__(self, *, metric_backend: FamilyMetricGraphProvider) -> None:
        self._metric_backend = metric_backend

    def build(self, items: Iterable[Fixed75VhhBatchItem]) -> FamilyBatchPlan:
        source_items = tuple(items)
        if not source_items:
            raise ValueError("fixed75 family batch cannot be empty")

        seen_item_ids: set[str] = set()
        item_identity_rows: list[dict[str, str]] = []
        aliases_by_sequence: dict[str, list[str]] = {}
        sequences_by_sha256: dict[str, str] = {}
        for item in source_items:
            item_id = item.item_id
            if not item_id or item_id != item_id.strip() or item_id in seen_item_ids:
                raise ValueError("fixed75 family batch item ids must be unique and non-empty")
            seen_item_ids.add(item_id)
            canonical_sequence = _canonical_vhh(item.vhh_sequence)
            sequence_sha256 = _digest_bytes(canonical_sequence.encode("ascii"))
            previous = sequences_by_sha256.setdefault(sequence_sha256, canonical_sequence)
            if previous != canonical_sequence:
                raise ValueError("VHH sequence SHA-256 collision")
            item_sha256 = _digest_bytes(item_id.encode("utf-8"))
            item_identity_rows.append(
                {
                    "item_sha256": item_sha256,
                    "sequence_sha256": sequence_sha256,
                }
            )
            aliases_by_sequence.setdefault(sequence_sha256, []).append(item_sha256)

        ordered_item_rows = sorted(
            item_identity_rows,
            key=lambda row: (row["item_sha256"], row["sequence_sha256"]),
        )
        input_set_sha256 = _digest_json(ordered_item_rows)
        expected_sha256s = tuple(sorted(sequences_by_sha256))
        try:
            raw_graph = self._metric_backend.build_candidate_graph(dict(sequences_by_sha256))
            raw_tool_sha256 = self._metric_backend.tool_sha256
        except Exception:
            raise RuntimeError("family metric graph build failed") from None
        graph = _validate_metric_graph_view(raw_graph, expected_sha256s=expected_sha256s)
        tool_sha256 = _require_sha256(raw_tool_sha256, field="tool_sha256")
        families = _build_deterministic_families(
            graph,
            input_set_sha256=input_set_sha256,
            tool_sha256=tool_sha256,
        )
        representative_by_sequence = {
            sequence_sha256: family.representative_sha256
            for family in families
            for sequence_sha256 in family.sequence_sha256s
        }
        family_by_sequence = {
            sequence_sha256: family.family_id
            for family in families
            for sequence_sha256 in family.sequence_sha256s
        }
        family_size_by_sequence = {
            sequence_sha256: len(family.sequence_sha256s)
            for family in families
            for sequence_sha256 in family.sequence_sha256s
        }
        numbering_failures = set(graph.numbering_failed_sha256s)

        body: dict[str, Any] = {
            "schema_version": _SCHEMA_VERSION,
            "plan_kind": _PLAN_KIND,
            "input_set_sha256": input_set_sha256,
            "policy_version": graph.policy_version,
            "policy_sha256": graph.policy_sha256,
            "tool_sha256": tool_sha256,
            "metric_graph_sha256": graph.graph_sha256,
            "numbering_profiles": [list(profile) for profile in graph.numbering_profiles],
            "candidate_graph": _candidate_graph_manifest(graph),
            "trust_contract": _trust_contract(),
            "execution_policy": {
                "family_lane_width": 1,
                "promotion_scope": "family-only",
                "full_official_query_only": "continue-with-warning",
            },
            "counts": {
                "source_items": len(source_items),
                "exact_unique_sequences": len(sequences_by_sha256),
                "families": len(families),
            },
            "exact_alias_groups": [
                {
                    "sequence_sha256": sequence_sha256,
                    "item_sha256s": sorted(item_sha256s),
                }
                for sequence_sha256, item_sha256s in sorted(aliases_by_sequence.items())
            ],
            "families": [
                {
                    "family_id": family.family_id,
                    "representative_sha256": family.representative_sha256,
                    "sequence_sha256s": list(family.sequence_sha256s),
                    "member_order": [
                        digest
                        for digest in family.sequence_sha256s
                        if digest != family.representative_sha256
                    ],
                    "lane_width": 1,
                }
                for family in sorted(families, key=lambda value: value.family_id)
            ],
            "assignments": [
                _family_assignment(
                    sequence_sha256=sequence_sha256,
                    representative_sha256=representative_by_sequence[sequence_sha256],
                    family_id=family_by_sequence[sequence_sha256],
                    family_size=family_size_by_sequence[sequence_sha256],
                    numbering_failed=sequence_sha256 in numbering_failures,
                )
                for sequence_sha256 in sorted(sequences_by_sha256)
            ],
        }
        plan_sha256 = _digest_json(body)
        manifest = {**body, "plan_sha256": plan_sha256}
        return FamilyBatchPlan(plan_sha256, _canonical_json(manifest))
