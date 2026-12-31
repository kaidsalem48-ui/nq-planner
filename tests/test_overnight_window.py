"""The saved overnight rule uses the 18:00–02:00 New York window."""
import unittest
import io
import json
from datetime import datetime, timedelta
from unittest.mock import patch

from collect_market_conditions import NY, build, fetch, instant, lead_contract, verify_contract_metadata
from record_market_conditions import validate


class OvernightWindowTest(unittest.TestCase):
    def test_cme_lead_roll_ignores_lagging_continuous_front(self):
        self.assertEqual(lead_contract(datetime(2026, 12, 13, tzinfo=NY).date()), "NQZ26.CME")
        self.assertEqual(lead_contract(datetime(2026, 12, 14, tzinfo=NY).date()), "NQH27.CME")
        self.assertEqual(lead_contract(datetime(2026, 12, 18, tzinfo=NY).date()), "NQH27.CME")
        self.assertEqual(lead_contract(datetime(2027, 3, 15, tzinfo=NY).date()), "NQM27.CME")
        # June 2027 expires Thursday for Juneteenth; the customary roll still
        # occurs Monday June 14, ahead of the third Friday.
        self.assertEqual(lead_contract(datetime(2027, 6, 13, tzinfo=NY).date()), "NQM27.CME")
        self.assertEqual(lead_contract(datetime(2027, 6, 14, tzinfo=NY).date()), "NQU27.CME")

    def test_explicit_contract_metadata_must_match(self):
        verify_contract_metadata("NQH27.CME", {"symbol": "NQH27.CME", "shortName": "Nasdaq 100 Mar 27"})
        with self.assertRaises(ValueError):
            verify_contract_metadata("NQH27.CME", {"symbol": "NQH27.CME", "shortName": "Nasdaq 100 Dec 26"})

    def test_empty_explicit_contract_chart_uses_same_contract_seven_day_bars(self):
        stamp = instant(datetime(2026, 12, 31, tzinfo=NY).date(), 9, 30)
        urls = []

        def fake_urlopen(request, timeout):
            urls.append(request.full_url)
            seven_days = "range=7d" in request.full_url
            result = {"meta": {"symbol": "NQH27.CME", "shortName": "Nasdaq 100 Mar 27"},
                      "timestamp": [stamp] if seven_days else [],
                      "indicators": {"quote": [{"open": [1000], "high": [1002],
                                               "low": [999], "close": [1001]} if seven_days else {}]}}
            return io.BytesIO(json.dumps({"chart": {"result": [result]}}).encode())

        with patch("collect_market_conditions.urlopen", side_effect=fake_urlopen):
            result = fetch("NQH27.CME")
        self.assertEqual(["range=5d", "range=7d"],
                         [next(part for part in url.split("&") if part.startswith("range=")) for url in urls])
        self.assertTrue(all("NQH27.CME" in url for url in urls))
        self.assertEqual(result["bars"], {stamp: [1000, 1002, 999, 1001]})
        self.assertIn("range=7d", result["url"])

    def test_closed_day_rejects_even_same_day_macro_quotes(self):
        now = datetime(2026, 11, 26, 8, 15, tzinfo=NY)
        stamp = int(now.timestamp()) - 60
        quote = {"meta": {"regularMarketTime": stamp, "regularMarketPrice": 26.85,
                          "previousClose": 28.29}, "bars": {}, "url": "https://example.com/quote"}
        snapshot, diagnostics = build({"^VIX": quote, "DX-Y.NYB": quote}, now,
                                      {"2026-11-26": {"holidayType": "closed"}})
        self.assertEqual(snapshot["values"], {})
        self.assertEqual(snapshot["sources"], [])
        self.assertIn("Market closed", diagnostics[0])

    def test_final_uses_last_completed_minute_before_two(self):
        day = datetime(2026, 11, 4, tzinfo=NY).date()
        start = instant(day - timedelta(days=1), 18)
        end = instant(day, 2) - 60
        later = instant(day, 9, 29)
        bars = {stamp: [1000, 1000, 1000, 1000]
                for stamp in range(start, later + 1, 60)}
        bars[end] = [1500, 1500, 1500, 1500]
        bars[later] = [9000, 9000, 9000, 9000]
        contract = {"bars": bars, "url": "https://example.com/nq"}
        now = datetime(2026, 11, 4, 10, tzinfo=NY)

        snapshot, _ = build({"NQZ26.CME": contract}, now, {day.isoformat(): {}})
        self.assertEqual(snapshot["values"]["mcOvernight"], 500)
        source = next(source for source in snapshot["sources"]
                      if "mcOvernight" in source["fields"])
        self.assertEqual(datetime.fromisoformat(source["asOf"]).astimezone(NY).strftime("%H:%M"), "01:59")

        del bars[end]
        incomplete, _ = build({"NQZ26.CME": contract}, now, {day.isoformat(): {}})
        self.assertNotIn("mcOvernight", incomplete["values"])

    def test_missing_sunday_open_keeps_exact_unknown_but_records_observed_floor(self):
        day = datetime(2026, 11, 16, tzinfo=NY).date()
        start = instant(day - timedelta(days=1), 18)
        end = instant(day, 2) - 60
        bars = {stamp: [1000, 1000, 1000, 1000]
                for stamp in range(start + 10 * 60, end + 1, 60)}
        bars[start + 60 * 60] = [1500, 1500, 1500, 1500]
        bars[end - 60 * 60] = [900, 900, 900, 900]
        contract = {"bars": bars, "url": "https://example.com/NQZ26.CME"}
        now = datetime(2026, 11, 16, 9, 30, tzinfo=NY)

        snapshot, _ = build({"NQZ26.CME": contract}, now, {day.isoformat(): {}})
        self.assertNotIn("mcOvernightRange", snapshot["values"])
        self.assertNotIn("mcOvernight", snapshot["values"])
        self.assertEqual(snapshot["values"]["mcOvernightRangeMin"], 600)
        source = next(source for source in snapshot["sources"]
                      if "mcOvernightRangeMin" in source["fields"])
        self.assertEqual(datetime.fromisoformat(source["asOf"]).astimezone(NY).strftime("%H:%M"), "01:59")
        self.assertIn("10/480 bars missing, first 18:10", source["title"])
        validate(snapshot)

    def test_midnight_provider_gap_is_only_a_lower_bound(self):
        day = datetime(2026, 11, 13, tzinfo=NY).date()
        start = instant(day - timedelta(days=1), 18)
        end = instant(day, 2) - 60
        midnight = instant(day, 0)
        bars = {stamp: [1000, 1000, 1000, 1000]
                for stamp in range(start, end + 1, 60)}
        for stamp in range(midnight - 60, midnight + 9 * 60, 60):
            del bars[stamp]
        bars[start + 40 * 60] = [1500, 1500, 1500, 1500]
        bars[end - 20 * 60] = [900, 900, 900, 900]
        contract = {"bars": bars, "url": "https://example.com/NQZ26.CME"}
        now = datetime(2026, 11, 13, 9, 30, tzinfo=NY)

        snapshot, _ = build({"NQZ26.CME": contract}, now, {day.isoformat(): {}})
        self.assertEqual(snapshot["values"]["mcOvernight"], 0)
        self.assertEqual(snapshot["values"]["mcOvernightRangeMin"], 600)
        for field in ("mcOvernightRange", "mcOvernightType", "mcOvernightHigh",
                      "mcLondonTook"):
            self.assertNotIn(field, snapshot["values"])
        source = next(source for source in snapshot["sources"]
                      if "mcOvernightRangeMin" in source["fields"])
        self.assertIn("10/480 bars missing", source["title"])
        validate(snapshot)


if __name__ == "__main__":
    unittest.main()
