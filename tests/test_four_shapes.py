"""Sample-data checks. Run from the repo root:  python -m unittest discover -s tests -v

Each of the four job shapes is priced offline from the SAMPLE rate card, and the total is checked against the
formula: the sum of quantity x unit price over the lines. The dollar amounts are example numbers, not real prices.
"""
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
os.environ["JOB_READER_NO_QWEN"] = "1"

import demo_estimate  # noqa: E402

SHAPES = json.loads((Path(__file__).parent / "shapes.json").read_text())
EXPECTED = json.loads((Path(__file__).parent / "expected_totals.json").read_text())


class FourShapes(unittest.TestCase):
    def test_each_shape_prices_from_the_formula(self):
        for name, text in SHAPES.items():
            with self.subTest(shape=name):
                out = demo_estimate.estimate(text, "full_home")
                lines = out["lines"]
                self.assertGreater(len(lines), 0, "no lines")
                formula = round(sum(float(r["quantity"]) * float(r["unit_price"]) for r in lines), 2)
                self.assertAlmostEqual(out["total"], formula, delta=0.05 * len(lines))
                self.assertGreater(out["total"], 0)

    def test_totals_match_recorded_sample_totals(self):
        for name, text in SHAPES.items():
            with self.subTest(shape=name):
                out = demo_estimate.estimate(text, "full_home")
                self.assertAlmostEqual(out["total"], EXPECTED[name]["total"], places=2)
                self.assertEqual(len(out["lines"]), EXPECTED[name]["lines"])


class SampleData(unittest.TestCase):
    def test_rate_card_and_sku_book_are_labeled_sample(self):
        card = json.loads((ROOT / "sample_rate_card.json").read_text())
        book = json.loads((ROOT / "sample_sku_book.json").read_text())
        self.assertIn("made-up", card["SAMPLE_DATA_NOTICE"])
        self.assertIn("Made-up", book["SAMPLE_DATA_NOTICE"])
        self.assertTrue(all(i["name"].startswith("Sample") for i in book["items"]))
        self.assertTrue(all("SAMPLE" in str(i.get("last_price_source", "SAMPLE")) for i in book["items"]))

    def test_no_real_data_files_ship(self):
        for name in ("customers.json", "mileage.json", "app_roles.json", "sku_book.json"):
            self.assertFalse((ROOT / name).exists(), name)


if __name__ == "__main__":
    unittest.main()
