from hashlib import sha256

from PIL import Image, ImageDraw

from otis_culling.culling.groups import DuplicateService
from test_editorial_moments033 import burst, settings


def test_matched_pinned_person_with_unmeasured_hands_changes_gesture_at_edge(tmp_path):
    rows = burst(tmp_path)
    for i, row in enumerate(rows):
        with Image.open(row.asset.path) as source:
            image = source.convert("RGB")
        draw = ImageDraw.Draw(image)
        draw.ellipse((10,62,40,94), fill="#bd9a82")
        draw.rectangle((11,95,47,245), fill="#ddbe74")
        # The same person lowers or raises their arm outside the central frame tiles.
        wrist = (2,29) if i == 2 else (2,181)
        elbow = (4,63) if i == 2 else (5,160)
        draw.line([(14,116), elbow, wrist], fill="#f6da92", width=11)
        draw.ellipse((0,wrist[1]-3,13,wrist[1]+10), fill="#e9aa92")
        image.save(row.asset.path, quality=94)
        row.source_fingerprints[str(row.asset.path)]["sha256"] = sha256(row.asset.path.read_bytes()).hexdigest()
        row.quality_evidence["variant_observation"]["people"] = [
            dict(region=[0,.04,.15,.76], center=[.075,.42], pose={})]
        row.quality_evidence["subject_policy"] = {"roles":{"body-0":"PINNED"}}

    DuplicateService().apply_groups(rows, settings())
    assert [r.decision.auto_keep for r in rows[:2]] == [True, False]
    assert rows[2].decision.auto_keep
    relation = rows[2].quality_evidence["burst_v3"]
    assert relation["state"] == "VARIANT"
    assert not relation.get("review_conflict")
