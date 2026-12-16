"""A same-day contract correction must not leave mixed NQ measurements."""
import unittest

from record_market_conditions import merge_same_day


class ContractMergeTest(unittest.TestCase):
    def test_replaces_old_contract_and_retires_unrefreshed_dependents(self):
        day = "2026-12-16"
        def source(symbol, fields, stamp):
            return {"title": symbol, "url": f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1m",
                    "asOf": stamp, "fields": fields}
        old = {
            "recordedAt": "2026-12-16T09:24:00-05:00",
            "values": {"mcOvernight": 198.75, "mcOvernightRangeMin": 539.5,
                       "mcPriorRange": 560, "mcDirection": "Up", "mcAAPL": 0.4,
                       "mcVix": 18.2},
            "sources": [source("NQZ26.CME", ["mcOvernight", "mcOvernightRangeMin", "mcPriorRange", "mcDirection"],
                               "2026-12-16T01:59:00-05:00"),
                        source("AAPL", ["mcAAPL"], "2026-12-16T09:20:00-05:00"),
                        source("^VIX", ["mcVix"], "2026-12-16T09:20:00-05:00")],
        }
        new = {
            "recordedAt": "2026-12-16T09:27:00-05:00",
            "values": {"mcOvernight": 200.25, "mcOvernightRangeMin": 551.5},
            "sources": [source("NQH27.CME", ["mcOvernight", "mcOvernightRangeMin"],
                               "2026-12-16T01:59:00-05:00")],
        }
        merged = merge_same_day(old, new, day)
        self.assertEqual(merged["values"]["mcOvernightRangeMin"], 551.5)
        self.assertEqual(merged["values"]["mcOvernight"], 200.25)
        self.assertEqual(merged["values"]["mcVix"], 18.2)
        self.assertNotIn("mcPriorRange", merged["values"])
        self.assertNotIn("mcDirection", merged["values"])
        self.assertNotIn("mcAAPL", merged["values"])
        self.assertFalse(any("NQZ26.CME" in item["url"] for item in merged["sources"]))


if __name__ == "__main__":
    unittest.main()
