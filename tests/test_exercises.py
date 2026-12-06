"""Student exercise tests (marked `exercise`; excluded from default CI pytest runs)."""

import pytest

from backend.domain import proposal
from exercises.debug_cord_failure import CORD_045_SAMPLE_TOKENS, repair_split_thousands_tokens
from exercises.geometry_homography import invert_ocr_box
from exercises.money_parsing import parse_mixed_idr_amount
from exercises.provenance_grounding import is_total_grounded_in_ocr


@pytest.mark.exercise
def test_exercise_1_mixed_idr_parsing():
    assert parse_mixed_idr_amount("45,500") == 45500
    assert parse_mixed_idr_amount("23.000") == 23000
    assert parse_mixed_idr_amount("Rp 63,000.00") == 63000
    assert parse_mixed_idr_amount("9.500,00") == 9500
    with pytest.raises(ValueError):
        parse_mixed_idr_amount("10%")


@pytest.mark.exercise
def test_exercise_2_homography_inversion():
    # Pure translation (dx=12, dy=12) + scale 2x
    matrix = [[2.0, 0.0, 12.0], [0.0, 2.0, 12.0], [0.0, 0.0, 1.0]]
    corners = invert_ocr_box([32.0, 52.0, 40.0, 20.0], matrix)
    assert corners[0] == pytest.approx([10.0, 20.0])
    assert corners[2] == pytest.approx([30.0, 30.0])


@pytest.mark.exercise
def test_exercise_3_provenance_grounding():
    assert is_total_grounded_in_ocr(45500, [{"text": "45,500"}], "id-ID") is True
    assert is_total_grounded_in_ocr(99999, [{"text": "45,500"}], "id-ID") is False
    assert is_total_grounded_in_ocr(None, [{"text": "45,500"}], "id-ID") is False


@pytest.mark.exercise
def test_exercise_4_debug_cord_045_split_thousands():
    baseline = proposal(CORD_045_SAMPLE_TOKENS, "id-ID")
    assert baseline["values"]["total"] is None
    assert "missing_total" in baseline["warnings"]

    repaired = repair_split_thousands_tokens(CORD_045_SAMPLE_TOKENS)
    fixed = proposal(repaired, "id-ID")
    assert fixed["values"]["total"] == 88000
    assert fixed["differenceMinor"] == 0
