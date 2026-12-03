"""What the live picture writes on a box: the species' common name, or "Unknown".

Dan, 2026-12-03: labels on the live inference are common names, not scientific names, and a box
whose best class confidence is below 0.51 (LABEL_MIN_ACCURACY) reads "Unknown". Only the label
changes: the detection keeps its species and scores in live.json, the database and the review tool.
Torch- and cv2-free, so CI tests it.
"""

from __future__ import annotations

import re

from common.common_names import common

from .pipeline_types import FishDetection, Prediction

UNKNOWN = "Unknown"
# The species sheet names one life stage per row and sometimes adds a note: "Bluehead Wrasse (TP)",
# "Dusky Damsel (Juvi)". A classifier class is the whole species, so the box drops a trailing bracket.
_NOTE = re.compile(r"\s*\([^()]*\)\s*$")


def box_label(best: Prediction | None, min_accuracy: float) -> str:
    """The box's label: its best species' common name (the scientific name when the species has
    none), or Unknown when there is no species or its confidence is below `min_accuracy`."""
    if best is None or best.accuracy < min_accuracy:
        return UNKNOWN
    name = common(best.name)
    return (_NOTE.sub("", name) or name) if name else best.name


def caption(d: FishDetection, min_accuracy: float, show_det_conf: bool = True) -> tuple[str, bool]:
    """The text drawn above a box, and whether it names a species: the label, the species'
    confidence when it is named (an Unknown box has no species to score), the detector's."""
    label = box_label(d.best, min_accuracy)
    named = label != UNKNOWN
    text = f"{label}  {d.best.accuracy:.2f}" if named else label
    if show_det_conf:
        text += f"  det={d.det_conf:.2f}"
    return text, named
