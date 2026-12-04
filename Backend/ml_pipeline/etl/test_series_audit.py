import unittest

import pandas as pd

from ml_pipeline.etl.series_audit import audit_reference_series


def _reference_rows() -> pd.DataFrame:
    return pd.DataFrame([
        {
            "observation_date": "2026-01-05",
            "ticker": "HG=F",
            "material": "Copper",
            "reference_price": 5.2,
            "source": "YahooFinance",
            "price_field": "Close",
            "source_currency": "USD",
            "source_unit": "contract",
            "source_file": "snapshot-a.csv",
            "source_hash": "a" * 64,
        },
        {
            "observation_date": "2026-01-06",
            "ticker": "HG=F",
            "material": "Copper",
            "reference_price": 5.3,
            "source": "YahooFinance",
            "price_field": "Close",
            "source_currency": "USD",
            "source_unit": "contract",
            "source_file": "snapshot-a.csv",
            "source_hash": "a" * 64,
        },
    ])


class ReferenceSeriesAuditTests(unittest.TestCase):
    def test_empty_input_is_reported_as_unavailable(self) -> None:
        report = audit_reference_series(pd.DataFrame())

        self.assertEqual(report["status"], "not_available")
        self.assertEqual(report["series_count"], 0)
        self.assertEqual(report["forecast_sufficiency_policy"], "not_configured")

    def test_reports_series_identity_coverage_and_intervals(self) -> None:
        report = audit_reference_series(_reference_rows())

        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["series_count"], 1)
        series = report["series"][0]
        self.assertEqual(series["series_id"], "HG=F")
        self.assertEqual(series["material"], "Copper")
        self.assertEqual(series["source_currency"], "USD")
        self.assertEqual(series["source_unit"], "contract")
        self.assertEqual(series["observation_frequency"], "daily_market_observations")
        self.assertEqual(series["first_observation"], "2026-01-05")
        self.assertEqual(series["last_observation"], "2026-01-06")
        self.assertEqual(series["observation_interval_days"]["median_days"], 1.0)
        self.assertEqual(series["forecast_sufficiency"]["status"], "not_evaluated")

    def test_duplicate_dates_and_inconsistent_metadata_need_review(self) -> None:
        reference = _reference_rows()
        duplicate = reference.iloc[[0]].copy()
        duplicate["source_currency"] = "EUR"
        reference = pd.concat([reference, duplicate], ignore_index=True)

        report = audit_reference_series(reference)

        self.assertEqual(report["status"], "needs_review")
        series = report["series"][0]
        self.assertEqual(series["excess_duplicate_rows"], 1)
        self.assertIn("duplicate_observation_dates", series["issues"])
        self.assertIn("inconsistent_source_currency", series["issues"])

    def test_tickers_with_same_material_remain_separate_series(self) -> None:
        reference = _reference_rows()
        second_series = reference.iloc[[0]].copy()
        second_series["ticker"] = "COPPER-OTHER"
        second_series["source_currency"] = "EUR"
        second_series["source_unit"] = "metric_ton"
        reference = pd.concat([reference, second_series], ignore_index=True)

        report = audit_reference_series(reference)

        self.assertEqual(report["series_count"], 2)
        self.assertEqual(
            {item["series_id"] for item in report["series"]},
            {"HG=F", "COPPER-OTHER"},
        )
        self.assertEqual(
            {item["source_currency"] for item in report["series"]},
            {"USD", "EUR"},
        )

    def test_outlier_review_flags_but_does_not_remove_observations(self) -> None:
        reference = _reference_rows()
        extra_rows = reference.iloc[[0, 1]].copy()
        extra_rows["observation_date"] = ["2026-01-07", "2026-01-08"]
        extra_rows["reference_price"] = [5.1, 100.0]
        reference = pd.concat([reference, extra_rows], ignore_index=True)

        report = audit_reference_series(reference)

        series = report["series"][0]
        self.assertEqual(series["valid_observation_count"], 4)
        self.assertEqual(series["price_summary"]["count"], 4)
        self.assertEqual(
            series["price_summary"]["tukey_iqr_review"]["status"],
            "review_only",
        )
        self.assertEqual(
            series["price_summary"]["tukey_iqr_review"]["flagged_observations"],
            1,
        )

    def test_invalid_dates_and_prices_are_counted(self) -> None:
        reference = _reference_rows()
        reference.loc[0, "observation_date"] = "not-a-date"
        reference.loc[1, "reference_price"] = 0

        report = audit_reference_series(reference)

        self.assertEqual(report["status"], "needs_review")
        self.assertEqual(report["invalid_date_rows"], 1)
        self.assertEqual(report["invalid_price_rows"], 1)

    def test_missing_required_columns_raise_a_clear_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing required columns"):
            audit_reference_series(pd.DataFrame({"ticker": ["HG=F"]}))


if __name__ == "__main__":
    unittest.main()
