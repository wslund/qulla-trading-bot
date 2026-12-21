"""Schema for human setup labels (Q-006), kept apart from outcomes.

A label says what a person judged the chart to be before T. It never carries what
happened afterwards: outcomes live in their own table keyed by the same window_id /
candidate_id (PROJECT_MASTER §3). The two contamination flags record how the label was
made; ``training_exclusions`` turns them into reasons a label may not be used to train or
evaluate a model that is meant to be compared with the rule scanner.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime

import pandas as pd

LABEL_PROTOCOL_VERSION = "1"

SETUP_TYPES = ("breakout", "episodic_pivot", "parabolic_short", "none", "unsure")
MATURITY = ("forming", "ready", "extended", "not_applicable")


class LabelError(ValueError):
    """Invalid label."""


@dataclass(frozen=True)
class SetupLabel:
    window_id: str
    labeler: str  # pseudonym, never an e-mail or real name in shared files
    setup_type: str
    quality: int | None  # 1 (poor) .. 5 (textbook); None for none/unsure
    maturity: str
    labeled_at: datetime  # timezone-aware UTC
    saw_future_bars: bool  # chart showed bars on or after T
    saw_scanner_result: bool  # rule verdicts or scanner features were visible
    protocol_version: str = LABEL_PROTOCOL_VERSION
    note: str = ""

    def __post_init__(self) -> None:
        if not self.window_id:
            raise LabelError("window_id required")
        if self.setup_type not in SETUP_TYPES:
            raise LabelError(f"setup_type must be one of {SETUP_TYPES}")
        if self.maturity not in MATURITY:
            raise LabelError(f"maturity must be one of {MATURITY}")
        if self.setup_type in ("none", "unsure"):
            if self.quality is not None:
                raise LabelError("quality must be None for none/unsure")
        elif self.quality is None or not 1 <= int(self.quality) <= 5:
            raise LabelError("quality must be an integer 1..5 for a setup")
        if self.labeled_at.tzinfo is None:
            raise LabelError("labeled_at must be timezone-aware")


def training_exclusions(label: SetupLabel) -> list[str]:
    """Reasons the label is unusable as clean ground truth (empty list = usable)."""
    reasons = []
    if label.saw_future_bars:
        reasons.append("label_saw_future_bars")
    if label.saw_scanner_result:
        reasons.append("label_anchored_on_scanner")
    if label.setup_type == "unsure":
        reasons.append("label_unsure")
    return reasons


def labels_frame(labels: list[SetupLabel]) -> pd.DataFrame:
    rows = []
    for lab in labels:
        d = asdict(lab)
        d["training_exclusions"] = ",".join(training_exclusions(lab))
        rows.append(d)
    return pd.DataFrame(rows)
