"""Draw annotated overlays on frames for the live stream + saved snapshots.

The single public function `annotate(frame_bgr, detections)` returns a
**fresh buffer** (it copies the input). The inference subprocess relies
on this — the input `frame_bgr` is a zero-copy numpy view over a
shared-memory slot that gets recycled after the loop iteration, so
the returned `annotated` array must be independent of it. Don't
"optimise" the copy out without auditing all callers.
"""

from __future__ import annotations

from collections.abc import Iterable

import cv2
import numpy as np

from .box_label import caption

# Deterministic palette so the same species gets a consistent colour across frames.
_PALETTE = [
    (66, 135, 245),
    (245, 158, 66),
    (66, 245, 111),
    (245, 66, 167),
    (245, 236, 66),
    (66, 245, 236),
    (191, 66, 245),
    (245, 66, 66),
    (129, 245, 66),
    (66, 110, 245),
    (245, 186, 66),
    (66, 245, 177),
]


def _colour(species_id: str | None) -> tuple[int, int, int]:
    if not species_id:
        return (180, 180, 180)
    return _PALETTE[hash(species_id) % len(_PALETTE)]


def annotate(
    frame_bgr: np.ndarray,
    detections: Iterable,
    *,
    label_min_accuracy: float,
    show_det_conf: bool = True,
) -> np.ndarray:
    """Boxes labelled with the species' common name, or "Unknown" in grey when the best species
    scores below `label_min_accuracy` (LABEL_MIN_ACCURACY; box_label.py)."""
    out = frame_bgr.copy()
    for d in detections:
        x1, y1, x2, y2 = d.bbox
        label, named = caption(d, label_min_accuracy, show_det_conf)
        col = _colour(d.best.species_id if named else None)
        cv2.rectangle(out, (x1, y1), (x2, y2), col, 2)

        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        pad = 4
        ytxt = max(0, y1 - th - pad * 2)
        cv2.rectangle(out, (x1, ytxt), (x1 + tw + pad * 2, ytxt + th + pad * 2), col, -1)
        cv2.putText(
            out,
            label,
            (x1 + pad, ytxt + th + pad),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (0, 0, 0),
            1,
            cv2.LINE_AA,
        )
    return out
