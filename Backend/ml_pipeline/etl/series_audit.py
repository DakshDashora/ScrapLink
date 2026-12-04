"""Audit canonical reference-price series without inventing readiness thresholds."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

SERIES_METADATA_FIELDS = (
    "material",
    "source",
    "price_field",
    "source_currency",
    "source_unit",
)
REQUIRED_COLUMNS = {
    "observation_date",
    "ticker",
    "reference_price",
    *SERIES_METADATA_FIELDS,
}


def _text_value(value: Any) -> str | None:
    if pd.isna(value):
        return None
    normalized = str(value).strip()
    return normalized or None


def _unique_values(values: pd.Series) -> list[str]:
    return sorted({text for value in values if (text := _text_value(value)) is not None})


def _interval_summary(dates: pd.Series) -> dict[str, float | int | None]:
    unique_dates = dates.dropna().drop_duplicates().sort_values()
    intervals = unique_dates.diff().dropna().dt.total_seconds() / 86400
    if intervals.empty:
        return {
            "min_days": None,
            "median_days": None,
            "max_days": None,
        }
    return {
        "min_days": float(intervals.min()),
        "median_days": float(intervals.median()),
        "max_days": float(intervals.max()),
    }


def _price_summary(prices: pd.Series) -> dict[str, Any]:
    values = prices.dropna().astype(float)
    if values.empty:
        return {
            "count": 0,
            "min": None,
            "q1": None,
            "median": None,
            "q3": None,
            "max": None,
            "tukey_iqr_review": {
                "status": "not_evaluated",
                "flagged_observations": 0,
            },
        }

    q1 = float(values.quantile(0.25))
    median = float(values.quantile(0.5))
    q3 = float(values.quantile(0.75))
    if len(values) < 4:
        outlier_review = {
            "status": "insufficient_rows",
            "flagged_observations": 0,
        }
    else:
        iqr = q3 - q1
        flagged = values.lt(q1 - 1.5 * iqr) | values.gt(q3 + 1.5 * iqr)
        outlier_review = {
            "status": "review_only",
            "flagged_observations": int(flagged.sum()),
        }

    return {
        "count": int(len(values)),
        "min": float(values.min()),
        "q1": q1,
        "median": median,
        "q3": q3,
        "max": float(values.max()),
        "tukey_iqr_review": outlier_review,
    }


def audit_reference_series(reference: pd.DataFrame) -> dict[str, Any]:
    """Return deterministic series statistics, not a model-readiness verdict.

    Yahoo market observations use a market calendar, so interval statistics are
    reported without treating weekends or holidays as missing observations.
    Outlier flags are review-only and never remove source rows. Forecast
    sufficiency is left unevaluated until a policy exists.
    """
    if reference.empty:
        return {
            "schema_version": "1.0",
            "status": "not_available",
            "series_key": "ticker",
            "series_count": 0,
            "row_count": 0,
            "valid_observation_count": 0,
            "invalid_date_rows": 0,
            "invalid_price_rows": 0,
            "forecast_sufficiency_policy": "not_configured",
            "series": [],
        }

    missing_columns = sorted(REQUIRED_COLUMNS - set(reference.columns))
    if missing_columns:
        raise ValueError(
            f"Reference series audit is missing required columns: {missing_columns}"
        )

    frame = reference.reset_index(drop=True).copy()
    frame["_series_id"] = frame["ticker"].map(_text_value).fillna("<missing>")
    frame["_observation_date"] = pd.to_datetime(
        frame["observation_date"], errors="coerce", utc=True, format="mixed"
    ).dt.normalize()
    prices = pd.to_numeric(frame["reference_price"], errors="coerce").astype(float)
    finite_prices = pd.Series(
        np.isfinite(prices.to_numpy()), index=frame.index, dtype=bool
    )
    valid_price = prices.notna() & finite_prices & prices.gt(0)
    valid_date = frame["_observation_date"].notna()
    valid_observation = valid_date & valid_price

    series_reports: list[dict[str, Any]] = []
    for series_id, group in frame.groupby("_series_id", sort=True, dropna=False):
        group_dates = group["_observation_date"]
        valid_group = valid_observation.loc[group.index]
        valid_dates = group_dates.loc[valid_group]
        duplicate_rows = int(valid_dates.duplicated(keep=False).sum())
        duplicate_excess = int(valid_dates.duplicated().sum())
        issues: list[str] = []
        metadata: dict[str, str | None] = {}
        metadata_values: dict[str, list[str]] = {}

        if series_id == "<missing>":
            issues.append("missing_ticker")
        for field in SERIES_METADATA_FIELDS:
            values = _unique_values(group[field])
            metadata_values[field] = values
            metadata[field] = values[0] if len(values) == 1 else None
            if not values:
                issues.append(f"missing_{field}")
            elif len(values) > 1:
                issues.append(f"inconsistent_{field}")

        invalid_date_rows = int((~valid_date.loc[group.index]).sum())
        invalid_price_rows = int((~valid_price.loc[group.index]).sum())
        if invalid_date_rows:
            issues.append("invalid_observation_dates")
        if invalid_price_rows:
            issues.append("invalid_reference_prices")
        if duplicate_excess:
            issues.append("duplicate_observation_dates")

        valid_prices = prices.loc[group.index][valid_group]
        unique_valid_dates = valid_dates.drop_duplicates().sort_values()
        series_reports.append({
            "series_id": str(series_id),
            "observation_frequency": "daily_market_observations",
            **metadata,
            "metadata_values": metadata_values,
            "row_count": int(len(group)),
            "valid_observation_count": int(valid_group.sum()),
            "invalid_date_rows": invalid_date_rows,
            "invalid_price_rows": invalid_price_rows,
            "first_observation": (
                unique_valid_dates.min().strftime("%Y-%m-%d")
                if not unique_valid_dates.empty else None
            ),
            "last_observation": (
                unique_valid_dates.max().strftime("%Y-%m-%d")
                if not unique_valid_dates.empty else None
            ),
            "distinct_observation_dates": int(unique_valid_dates.nunique()),
            "duplicate_observation_rows": duplicate_rows,
            "excess_duplicate_rows": duplicate_excess,
            "observation_interval_days": _interval_summary(valid_dates),
            "price_summary": _price_summary(valid_prices),
            "source_file_count": (
                int(group["source_file"].dropna().astype(str).nunique())
                if "source_file" in group else 0
            ),
            "source_hash_count": (
                int(group["source_hash"].dropna().astype(str).nunique())
                if "source_hash" in group else 0
            ),
            "contract_status": "needs_review" if issues else "passed",
            "issues": issues,
            "forecast_sufficiency": {
                "status": "not_evaluated",
                "reason": "History and model-performance thresholds are not configured.",
            },
        })

    invalid_date_rows = int((~valid_date).sum())
    invalid_price_rows = int((~valid_price).sum())
    has_issues = any(item["issues"] for item in series_reports)
    return {
        "schema_version": "1.0",
        "status": "needs_review" if has_issues else "passed",
        "series_key": "ticker",
        "series_count": len(series_reports),
        "row_count": int(len(frame)),
        "valid_observation_count": int(valid_observation.sum()),
        "invalid_date_rows": invalid_date_rows,
        "invalid_price_rows": invalid_price_rows,
        "forecast_sufficiency_policy": "not_configured",
        "interval_note": (
            "Intervals are calendar-day deltas between observations; market "
            "weekends and holidays are not classified as missing data."
        ),
        "series": series_reports,
    }
