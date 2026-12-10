import unittest

import pandas as pd

from .forecast import _prepare_series


class ForecastDataGateTests(unittest.TestCase):
    def test_insufficient_history_is_unavailable(self):
        frame = pd.DataFrame({
            "observation_date": pd.date_range("2025-01-01", periods=30),
            "ticker": ["HG=F"] * 30,
            "material": ["Copper"] * 30,
            "reference_price": range(1, 31),
            "source_currency": ["USD"] * 30,
            "source_unit": ["lb"] * 30,
        })
        report = _prepare_series(frame)[0]
        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["reason"], "insufficient_history")

    def test_duplicate_dates_are_deduplicated(self):
        frame = pd.DataFrame({
            "observation_date": ["2025-01-01"] * 121,
            "ticker": ["HG=F"] * 121,
            "material": ["Copper"] * 121,
            "reference_price": range(1, 122),
            "source_currency": ["USD"] * 121,
            "source_unit": ["lb"] * 121,
        })
        report = _prepare_series(frame)[0]
        self.assertEqual(report["status"], "unavailable")
        self.assertEqual(report["valid_rows"], 1)


if __name__ == "__main__":
    unittest.main()
