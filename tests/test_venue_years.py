"""会议年份识别及年度分片的离线回归测试。"""

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from scripts import venue, venue_catalog, venue_pool


NOW = datetime(2026, 12, 29, tzinfo=timezone.utc)


class VenueYearTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(venue, "utcnow", return_value=NOW))

    def test_proceedings_volume_is_not_a_year(self):
        title = "Advances in Neural Information Processing Systems"
        for year in (2018, 2022, 2023, 2024, 2025, 2026):
            with self.subTest(year=year):
                comment = f"{title} {year - 1987} (NeurIPS {year}, Oral Presentation)"
                result = venue.parse_venue(comment)
                self.assertEqual((result["name"], result["year"]), ("NeurIPS", year))
        self.assertIsNone(venue.parse_venue(f"{title} 31")["year"])
        self.assertEqual(venue.parse_venue(f"{title} 31", "NeurIPS 2018")["year"], 2018)

    def test_year_formats_and_multiple_mentions(self):
        cases = {
            "Accepted at AAAI-2026. Preprint from 2025.": 2026,
            "CVPR@2022, revision 2024": 2022,
            "Accepted at ACL 2025": 2025,
            "2023 ICCV": 2023,
            "ICML'26": 2026,
            "ICML'26. See ICML 2024 for a comparison.": 2026,
            "NIPS’18": 2018,
            "AAAI-27": 2027,
            "Accepted at AAAI 2027": 2027,
            "ICML 2023, correcting a citation to ICML 2024": 2023,
            "NeurIPS 2026 Oral. Earlier version at NeurIPS 2025 workshop.": 2026,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(venue.parse_venue(text)["year"], expected)

    def test_unreliable_numbers(self):
        for text in ("NeurIPS 31", "NeurIPS 2031", "CVPR 12", "ICML 23 pages",
                     "ACL 25%", "ICCV, arXiv:2012.03456", "ICML in 2022 or 2024"):
            with self.subTest(text=text):
                self.assertIsNone(venue.parse_venue(text)["year"])
        self.assertIsNone(venue.parse_venue("AI Magazine (AAAI), 2023")["name"])

    def test_templates_and_citations_are_not_acceptances(self):
        for text in ("Preprint based on NeurIPS 2024 template",
                     "ICML 2022 format. Thesis version",
                     "NeurIPS 2024 manuscript style (preprint)",
                     "Added a method (Smith et al., NeurIPS 2022) as fifth baseline",
                     "Compares with the related ICML 2026 work of Smith",
                     "A parallel work by the authors was accepted for NeurIPS 2026",
                     'Rejoinder to the discussion of "The ICML 2023 ranking"'):
            with self.subTest(text=text):
                self.assertIsNone(venue.parse_venue(text))
        paper = venue.parse_venue("NeurIPS 2024 template. Accepted at NeurIPS 2025.")
        self.assertEqual(paper["year"], 2025)

    def test_wrong_year_and_missing_year_excluded_from_both_harvests(self):
        rows = [
            {"id": "keep", "comment": "ICML 2024 Oral"},
            {"id": "citation", "comment": "ICML 2023 Oral. See also ICML 2024."},
            {"id": "unknown", "comment": "ICML Oral"},
        ]
        with (patch.object(venue_catalog, "_fetch_page", return_value=(rows, 3)),
              patch.object(venue_catalog, "parse_entry", side_effect=lambda node: node)):
            shard = venue_catalog._harvest_one(None, {"name": "ICML"}, 2024,
                                               "", 100, 1, {}, NOW)
            self.assertEqual([row["id"] for row in shard["items"]], ["keep"])
        with (patch.object(venue_pool, "HttpClient"),
              patch.object(venue_pool, "fetch_entries", return_value=rows),
              patch.object(venue_pool, "parse_entry", side_effect=lambda node: node),
              patch.object(venue_pool, "load_pool", return_value={"items": []}),
              patch.object(venue_pool, "write_json") as write):
            venue_pool.harvest(years=(2024, 2024), only=["ICML"])
            self.assertEqual([row["id"] for row in write.call_args.args[1]["items"]], ["keep"])


if __name__ == "__main__":
    unittest.main()
