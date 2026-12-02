"""Declarative YAML rubric loader allowing any PPE, uniform, retail, or hygiene SOP to configure Netra without code edits."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import yaml


@dataclass(frozen=True)
class RubricCell:
    key: str
    label: str
    weight: int
    prompt_rule: str = ""


@dataclass(frozen=True)
class AuditRubric:
    domain: str
    uploaded_cell: RubricCell
    vision_cells: tuple[RubricCell, ...]

    @property
    def max_score(self) -> int:
        return self.uploaded_cell.weight + sum(c.weight for c in self.vision_cells)

    def compute_score(self, uploaded: bool, verdicts: dict[str, str]) -> dict:
        earned = self.uploaded_cell.weight if uploaded else 0
        assessed_max = self.uploaded_cell.weight
        for c in self.vision_cells:
            v = verdicts.get(c.key, "CANNOT_ASSESS")
            if v == "PASS":
                earned += c.weight
                assessed_max += c.weight
            elif v == "FAIL":
                assessed_max += c.weight
        return {
            "earned": earned,
            "assessed_max": assessed_max,
            "max_possible": self.max_score,
            "compliance_pct": round((earned / assessed_max) * 100.0, 1) if assessed_max else 0.0,
        }


def load_rubric(path: Path) -> AuditRubric:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    up = raw["uploaded_cell"]
    vcells = tuple(
        RubricCell(key=c["key"], label=c["label"], weight=int(c.get("weight", 1)), prompt_rule=c.get("prompt_rule", ""))
        for c in raw.get("vision_cells", [])
    )
    return AuditRubric(
        domain=raw.get("domain", "custom"),
        uploaded_cell=RubricCell(key=up["key"], label=up["label"], weight=int(up.get("weight", 2))),
        vision_cells=vcells,
    )
