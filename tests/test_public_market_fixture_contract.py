"""Published adapter fixtures describe the shape of data, not observed quotes."""
import json
import unittest
from pathlib import Path


class PublicMarketFixtureTests(unittest.TestCase):
    def test_akshare_examples_are_synthetic_and_exercise_the_lot_conversion(self):
        path = Path(__file__).with_name("fixtures") / "public_market_akshare_etf_v1.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["fixture_kind"], "synthetic_contract")
        self.assertIsNone(data["captured_at"])
        self.assertIs(data["safety"]["contains_live_rows"], False)
        spot, history = data["spot_shape"], data["history_shape"]
        self.assertIsNone(spot["row_count_observed"])
        self.assertEqual(len(spot["samples"]), 2)
        for shape in (spot, history):
            self.assertEqual(shape["volume_source_unit"], "lot_100_shares")
            self.assertEqual(shape["volume_normalization_multiplier"], 100)
        for i, (s, h, instrument) in enumerate(zip(
            spot["samples"], history["samples"], data["verified_instruments"], strict=True
        ), 1):
            self.assertEqual(s["name"], f"Synthetic ETF {i}")
            self.assertEqual(instrument["vendor_symbol"], s["code"])
            self.assertEqual(h["code"], s["code"])
            self.assertEqual(s["last"], h["close"])
            self.assertEqual(s["volume_lots"], h["volume_lots"])
            self.assertEqual(s["amount_cny"], h["close"] * 100 * h["volume_lots"])
