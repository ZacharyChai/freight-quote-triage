"""Tests for the eval graders.

A grader that is too lenient inflates the accuracy table, so these pin down
exactly what counts as a correct extraction.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import harness  # noqa: E402


class TestPlaceGrader:
    def test_exact_and_qualified_forms_match(self):
        assert harness.grade_place("Shenzhen", "Shenzhen")
        assert harness.grade_place("Shenzhen, China", "Shenzhen")
        assert harness.grade_place("Springfield", "Springfield, IL")

    def test_different_places_do_not_match(self):
        assert not harness.grade_place("Shanghai", "Shenzhen")

    def test_null_handling(self):
        assert harness.grade_place(None, None)
        assert not harness.grade_place(None, "Shenzhen")
        assert not harness.grade_place("Shenzhen", None)


class TestHsGrader:
    def test_compares_on_first_four_digits(self):
        assert harness.grade_hs("6109.10.0040", "6109")
        assert not harness.grade_hs("6110.20.00", "6109")

    def test_accepts_any_of_a_straddling_pair(self):
        assert harness.grade_hs("6110", ["6109", "6110"])
        assert not harness.grade_hs("6203", ["6109", "6110"])

    def test_null_label_requires_null_prediction(self):
        assert harness.grade_hs(None, None)
        assert not harness.grade_hs("6109", None)


class TestNumberGrader:
    def test_exact_and_within_tolerance(self):
        assert harness.grade_number(820, 820)
        assert harness.grade_number(1587.6, 1587.6)
        assert harness.grade_number(1588, 1587.6)  # lb -> kg rounding

    def test_outside_tolerance_fails(self):
        assert not harness.grade_number(1200, 1500)

    def test_string_prediction_is_not_credited(self):
        assert not harness.grade_number("820", 820)


class TestDateGrader:
    def test_iso_date_extracted_from_text(self):
        assert harness.grade_date("2026-10-15", "2026-10-15")
        assert harness.grade_date("ship on 2026-10-15", "2026-10-15")

    def test_wrong_date_fails(self):
        assert not harness.grade_date("2026-11-05", "2026-10-15")


class TestKeywordGrader:
    def test_any_keyword_counts(self):
        assert harness.grade_keywords("knitted cotton t-shirts", ["t-shirt", "cotton"])
        assert harness.grade_keywords("Cotton Apparel", ["apparel"])

    def test_no_overlap_fails(self):
        assert not harness.grade_keywords("steel brackets", ["t-shirt", "cotton"])

    def test_empty_keyword_list_means_not_graded(self):
        assert harness.grade_keywords("anything", []) is None


class TestIncotermGrader:
    def test_case_insensitive_match(self):
        assert harness.grade_incoterm("fob", "FOB")

    def test_null_label_requires_null_prediction(self):
        assert harness.grade_incoterm(None, None)
        assert not harness.grade_incoterm("FOB", None)
