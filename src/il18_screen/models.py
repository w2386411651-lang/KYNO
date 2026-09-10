from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class Candidate:
    candidate_id: str
    sequence: str
    sequence_hash: str
    source_index: int

    def safe_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "sequence_hash": self.sequence_hash,
            "sequence_length": len(self.sequence),
            "source_index": self.source_index,
        }
