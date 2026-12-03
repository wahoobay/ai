"""What the live picture writes on a box (services/worker/app/box_label.py).

Dan, 2026-12-03: on the live inference the label is the common name, not the scientific name, and
a box whose best class confidence is below 0.51 reads "Unknown". The threshold is
LABEL_MIN_ACCURACY (default 0.51); the recorded detection keeps its species and scores."""

from __future__ import annotations

import pytest
from common import common_names

from services.worker.app.box_label import UNKNOWN, box_label, caption
from services.worker.app.pipeline_types import FishDetection, Prediction


def _p(name: str, accuracy: float) -> Prediction:
    return Prediction(name=name, species_id=name, accuracy=accuracy)


def test_a_confident_box_reads_its_common_name():
    assert box_label(_p("Abudefduf saxatilis", 0.8), 0.51) == "Sergeant Major"
    assert box_label(_p("Brachygenys chrysargyrea", 0.9), 0.51) == "Smallmouth Grunt"


def test_below_the_threshold_a_box_reads_unknown():
    assert box_label(_p("Abudefduf saxatilis", 0.5099), 0.51) == UNKNOWN == "Unknown"


def test_the_threshold_itself_is_named():
    assert box_label(_p("Abudefduf saxatilis", 0.51), 0.51) == "Sergeant Major"


def test_a_box_without_a_species_reads_unknown():
    assert box_label(None, 0.51) == UNKNOWN


def test_a_species_without_a_common_name_falls_back_to_its_scientific_name():
    assert box_label(_p("Genus nocommonname", 0.9), 0.51) == "Genus nocommonname"


@pytest.mark.parametrize(
    "name, common",
    [
        # Classes of the live classifier that had no common name (2026-12-03), under the
        # spelling the classifier uses for them.
        ("Anamobaea", "Feather Duster Worm"),
        ("EucinostomusUlaema lefroyi", "Mojarra"),
        ("Labrisomus nuchipinnius", "Hairy Blenny"),
        ("Neopomacentrus cyanomos", "Regal Demoiselle"),
        ("Ophiothrix", "Brittle Star"),
        ("Pomatomus saltarix", "Bluefish"),
    ],
)
def test_every_class_of_the_live_classifier_has_a_common_name(name, common):
    assert box_label(_p(name, 0.9), 0.51) == common


# The text the worker draws above a box (overlay.py): the label, the species' confidence when it
# is named, and the detector's confidence.


def _det(topk, det_conf=0.7):
    return FishDetection(bbox=(10, 40, 60, 90), det_conf=det_conf, topk=topk)


def test_a_named_box_is_captioned_with_its_common_name_and_confidence():
    assert caption(_det([_p("Abudefduf saxatilis", 0.82)]), 0.51) == (
        "Sergeant Major  0.82  det=0.70",
        True,
    )


def test_an_unknown_box_is_captioned_without_a_species_confidence():
    assert caption(_det([_p("Abudefduf saxatilis", 0.43)]), 0.51, show_det_conf=False) == (
        "Unknown",
        False,
    )
    assert caption(_det([], det_conf=0.3), 0.51) == ("Unknown  det=0.30", False)


# The species sheet names one life stage per row and sometimes adds a note in brackets; a
# classifier class is the whole species, so the box drops a trailing bracket. (CI has no sheet:
# these put the sheet's names in its layer of the lookup.)
SHEET = {
    "Thalassoma bifasciatum": "Bluehead Wrasse (TP)",
    "Holacanthus ciliaris": "Queen Angelfish (Juvi/Intermediate)",
    "Abudefduf taurus": "Night Sgt Major (tailfin not forked)",
    "Pagurus brevidactylus": "Small Hermit Crab (poss. Shortfinger Hermit) on the pole, in a shell",
}


@pytest.mark.parametrize(
    "name, label",
    [
        ("Thalassoma bifasciatum", "Bluehead Wrasse"),
        ("Holacanthus ciliaris", "Queen Angelfish"),
        ("Abudefduf taurus", "Night Sgt Major"),
        ("Pterois volitans", "Lionfish"),  # curated: "Lionfish (invasive)"
        # A sheet note too long for a box, replaced in the curated table.
        ("Pagurus brevidactylus", "Shortfinger Hermit Crab"),
    ],
)
def test_a_box_label_drops_the_sheets_notes(monkeypatch, name, label):
    for k, v in SHEET.items():
        monkeypatch.setitem(common_names._MANIFEST_NAMES, k, v)
    assert box_label(_p(name, 0.9), 0.51) == label
