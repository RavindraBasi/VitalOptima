import os
import unittest
from unittest.mock import patch

from services.admission_service import recommend_bed_assignment


class IsolationRecommendationTests(unittest.TestCase):
    @patch.dict(os.environ, {"ISOLATION_CAPABLE_BEDS": "MED-B02", "NEGATIVE_PRESSURE_BEDS": "MED-B03"})
    @patch("services.admission_service.get_available_beds_for_department", return_value=["MED-B01", "MED-B02", "MED-B03"])
    def test_selects_designated_bed_for_each_requirement(self, available):
        contact = recommend_bed_assignment("Medicine", isolation_required=True)
        airborne = recommend_bed_assignment("Medicine", isolation_required=True, isolation_type="airborne")
        self.assertEqual(contact["bed_number"], "MED-B02")
        self.assertEqual(airborne["bed_number"], "MED-B03")

    @patch.dict(os.environ, {"ISOLATION_CAPABLE_BEDS": "", "NEGATIVE_PRESSURE_BEDS": ""})
    @patch("services.admission_service.get_available_beds_for_department", return_value=["MED-B01"])
    def test_no_designation_returns_no_recommendation(self, available):
        result = recommend_bed_assignment("Medicine", isolation_required=True)
        self.assertFalse(result["recommended"])
        self.assertIsNone(result["bed_number"])

    @patch("services.admission_service.get_available_beds_for_department", return_value=["MED-B01"])
    def test_standard_assignment_unchanged(self, available):
        self.assertEqual(recommend_bed_assignment("Medicine")["bed_number"], "MED-B01")
