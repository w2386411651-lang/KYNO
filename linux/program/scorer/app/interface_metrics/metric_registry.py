"""Server-owned descriptions shared by scoring, publication, and scheduling."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    method: str
    kind: str
    uses_confidence: bool = True
    uses_assignment: bool = True
    grouped: bool = False


METRICS = {
    "pdockq2": Metric("elofsson_ca_contact_pairs_v1", "chain"),
    "clis": Metric("afm-lis:d5428393:cb8-pae12:cross-pair-max", "pair"),
    "ipsae": Metric("dunbrack:6174cf9e:d0res-pae10:cross-pair-max", "pair"),
    "ipsae2": Metric("dunbrack:fe560f4c:standard-protein-pae10-contact5:cross-pair-max", "pair"),
    "ipsae2_current": Metric("dunbrack:01b8a0e8:standard-protein-d0min2-pae10-contact5:cross-pair-max", "pair"),
    "voroif": Metric("voroif-v2:c9f0be18:assembly-pcadscore", "external", uses_confidence=False, uses_assignment=False),
    "abag_rank": Metric("abag-rank:259788ae:ensemble-raw", "external", grouped=True),
    "deeprank_ab": Metric("deeprank-ab:47302f17:predicted-dockq", "external", uses_confidence=False),
}
OPTIONAL_METHODS = {key: spec.method for key, spec in METRICS.items() if spec.kind != "chain"}
STRUCTURE_ONLY = {key for key, spec in METRICS.items() if not spec.uses_confidence}
