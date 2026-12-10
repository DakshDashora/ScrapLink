"""15-day market-reference LSTM forecast training and promotion."""

from __future__ import annotations

import hashlib
import json
import platform
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
import torch
from sklearn.preprocessing import StandardScaler
from sqlalchemy.orm import Session

from ..core.db_store import load_source_dataframes
from ..utils import (
    FORECAST_HORIZON_DAYS,
    FORECAST_LOOKBACK_DAYS,
    FORECAST_MAX_BASELINE_MAE_RATIO,
    MIN_FORECAST_HISTORY_ROWS,
    RANDOM_SEED,
)
from .model_registry import activate_forecast_model_version


class _LSTM(torch.nn.Module):
    def __init__(self, hidden_size: int = 32):
        super().__init__()
        self.lstm = torch.nn.LSTM(
            input_size=1,
            hidden_size=hidden_size,
            num_layers=1,
            batch_first=True,
        )
        self.output = torch.nn.Linear(hidden_size, FORECAST_HORIZON_DAYS)

    def forward(self, values: torch.Tensor) -> torch.Tensor:
        _, (hidden, _) = self.lstm(values)
        return self.output(hidden[-1])


def _mae(actual: np.ndarray, predicted: np.ndarray) -> float:
    return float(np.mean(np.abs(actual - predicted)))


def _rmse(actual: np.ndarray, predicted: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(actual - predicted))))


def _series_id(ticker: str, material: str) -> str:
    return f"{ticker}:{material}"


def _artifact_name(prefix: str, series_id: str) -> str:
    digest = hashlib.sha256(series_id.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}.{'pt' if prefix == 'forecast' else 'joblib'}"


def _prepare_series(reference: pd.DataFrame) -> list[dict[str, Any]]:
    required = {
        "observation_date",
        "ticker",
        "material",
        "reference_price",
        "source_currency",
        "source_unit",
    }
    missing = sorted(required - set(reference.columns))
    if missing:
        raise ValueError(f"Forecast source data is missing columns: {missing}")

    prepared: list[dict[str, Any]] = []
    for (ticker, material), group in reference.groupby(
        ["ticker", "material"], sort=True, dropna=False
    ):
        ticker = str(ticker).strip()
        material = str(material).strip()
        if not ticker or ticker == "<NA>" or not material or material == "<NA>":
            continue
        frame = group.copy()
        frame["observation_date"] = pd.to_datetime(
            frame["observation_date"], errors="coerce", utc=True
        ).dt.tz_localize(None).dt.normalize()
        frame["value"] = pd.to_numeric(frame["reference_price"], errors="coerce")
        frame = frame[
            frame["observation_date"].notna()
            & frame["value"].notna()
            & np.isfinite(frame["value"].to_numpy(dtype=float))
            & frame["value"].gt(0)
        ].drop_duplicates("observation_date", keep="last")
        frame = frame.sort_values("observation_date")
        if len(frame) < MIN_FORECAST_HISTORY_ROWS:
            prepared.append({
                "series_id": _series_id(ticker, material),
                "ticker": ticker,
                "material": material,
                "status": "unavailable",
                "reason": "insufficient_history",
                "valid_rows": int(len(frame)),
                "minimum_rows": MIN_FORECAST_HISTORY_ROWS,
                "currency": _first_text(frame, "source_currency"),
                "unit": _first_text(frame, "source_unit"),
            })
            continue
        prepared.append({
            "series_id": _series_id(ticker, material),
            "ticker": ticker,
            "material": material,
            "status": "eligible",
            "valid_rows": int(len(frame)),
            "dates": frame["observation_date"].tolist(),
            "values": frame["value"].to_numpy(dtype=np.float32),
            "currency": _first_text(frame, "source_currency"),
            "unit": _first_text(frame, "source_unit"),
        })
    return prepared


def _first_text(frame: pd.DataFrame, column: str) -> str | None:
    values = sorted({
        str(value).strip()
        for value in frame[column].dropna().tolist()
        if str(value).strip()
    })
    return values[0] if len(values) == 1 else None


def retrain_forecast(
    reference: pd.DataFrame | None = None,
    *,
    db: Session | None = None,
) -> dict[str, Any]:
    if reference is None:
        if db is None:
            raise RuntimeError("A database session is required to load forecast history")
        reference = load_source_dataframes(db)["reference"]

    torch.manual_seed(RANDOM_SEED)
    np.random.seed(RANDOM_SEED)

    series_reports: dict[str, dict[str, Any]] = {}
    series_artifacts: dict[str, dict[str, str]] = {}
    promoted: dict[str, Any] | None = None

    with tempfile.TemporaryDirectory(prefix="scraplink-forecast-") as temporary:
        directory = Path(temporary)
        for series in _prepare_series(reference):
            series_id = series["series_id"]
            if series["status"] != "eligible":
                series_reports[series_id] = series
                continue

            values = series["values"]
            dates = series["dates"]
            n = len(values)
            train_end = int(n * 0.70)
            validation_end = int(n * 0.85)
            train_end = max(train_end, FORECAST_LOOKBACK_DAYS + FORECAST_HORIZON_DAYS)
            validation_end = max(validation_end, train_end + FORECAST_HORIZON_DAYS)
            test_start = validation_end
            if n - test_start < FORECAST_HORIZON_DAYS:
                series_reports[series_id] = {
                    **series,
                    "status": "unavailable",
                    "reason": "insufficient_chronological_test_window",
                }
                continue

            scaler = StandardScaler()
            train_values = values[:train_end].reshape(-1, 1)
            scaler.fit(train_values)
            scaled = scaler.transform(values.reshape(-1, 1)).reshape(-1)

            X, y = [], []
            for end in range(
                FORECAST_LOOKBACK_DAYS,
                train_end - FORECAST_HORIZON_DAYS + 1,
            ):
                X.append(scaled[end - FORECAST_LOOKBACK_DAYS:end])
                y.append(scaled[end:end + FORECAST_HORIZON_DAYS])
            if not X:
                series_reports[series_id] = {
                    **series,
                    "status": "unavailable",
                    "reason": "insufficient_training_windows",
                }
                continue

            model = _LSTM()
            optimizer = torch.optim.Adam(model.parameters(), lr=0.003)
            loss_function = torch.nn.MSELoss()
            X_tensor = torch.tensor(np.asarray(X, dtype=np.float32)).unsqueeze(-1)
            y_tensor = torch.tensor(np.asarray(y, dtype=np.float32))

            model.train()
            for _ in range(40):
                optimizer.zero_grad()
                predicted = model(X_tensor)
                loss = loss_function(predicted, y_tensor)
                loss.backward()
                optimizer.step()

            context = scaled[
                max(0, test_start - FORECAST_LOOKBACK_DAYS):test_start
            ]
            if len(context) != FORECAST_LOOKBACK_DAYS:
                series_reports[series_id] = {
                    **series,
                    "status": "unavailable",
                    "reason": "insufficient_inference_context",
                }
                continue
            model.eval()
            with torch.no_grad():
                lstm_scaled = model(
                    torch.tensor(context, dtype=torch.float32).reshape(1, -1, 1)
                ).numpy().reshape(-1)
            lstm_forecast = scaler.inverse_transform(
                lstm_scaled.reshape(-1, 1)
            ).reshape(-1)

            actual = values[test_start:test_start + FORECAST_HORIZON_DAYS]
            baseline_value = values[test_start - 1]
            baseline = np.repeat(baseline_value, FORECAST_HORIZON_DAYS)
            lstm_mae = _mae(actual, lstm_forecast)
            lstm_rmse = _rmse(actual, lstm_forecast)
            baseline_mae = _mae(actual, baseline)
            baseline_rmse = _rmse(actual, baseline)
            passed = (
                baseline_mae > 0
                and np.isfinite(lstm_mae)
                and np.isfinite(lstm_rmse)
                and lstm_mae <= baseline_mae * FORECAST_MAX_BASELINE_MAE_RATIO
            )

            model_file = _artifact_name("forecast", series_id)
            scaler_file = _artifact_name("scaler", series_id)
            torch.save(model.state_dict(), directory / model_file)
            joblib.dump(scaler, directory / scaler_file)

            series_reports[series_id] = {
                "series_id": series_id,
                "ticker": series["ticker"],
                "material": series["material"],
                "status": "available" if passed else "unavailable",
                "reason": None if passed else "failed_acceptance_gate",
                "valid_rows": int(n),
                "currency": series["currency"],
                "unit": series["unit"],
                "split": {
                    "train_end": dates[train_end - 1].strftime("%Y-%m-%d"),
                    "validation_end": dates[validation_end - 1].strftime("%Y-%m-%d"),
                    "test_start": dates[test_start].strftime("%Y-%m-%d"),
                    "test_end": dates[test_start + FORECAST_HORIZON_DAYS - 1].strftime("%Y-%m-%d"),
                },
                "metrics": {
                    "lstm_mae": lstm_mae,
                    "lstm_rmse": lstm_rmse,
                    "naive_mae": baseline_mae,
                    "naive_rmse": baseline_rmse,
                    "baseline_mae_ratio": (
                        lstm_mae / baseline_mae if baseline_mae > 0 else None
                    ),
                },
                "acceptance": {
                    "minimum_history_rows": MIN_FORECAST_HISTORY_ROWS,
                    "maximum_baseline_mae_ratio": FORECAST_MAX_BASELINE_MAE_RATIO,
                    "passed": passed,
                },
            }
            if passed:
                series_artifacts[series_id] = {
                    "artifact_file": model_file,
                    "scaler_file": scaler_file,
                }

        (directory / "metadata.json").write_text(
            json.dumps({
                "model_type": "15-day-market-reference-lstm",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "runtime": {
                    "python": platform.python_version(),
                    "torch": torch.__version__,
                    "numpy": np.__version__,
                    "pandas": pd.__version__,
                    "sklearn": __import__("sklearn").__version__,
                },
                "series": series_reports,
            }, indent=2),
            encoding="utf-8",
        )
        (directory / "metrics.json").write_text(
            json.dumps(series_reports, indent=2),
            encoding="utf-8",
        )
        feature_schema = {
            "model_type": "15-day-market-reference-lstm",
            "model_contract_version": "forecast-1.0",
            "feature_version": "reference-lag-30-v1",
            "horizon_days": FORECAST_HORIZON_DAYS,
            "lookback_days": FORECAST_LOOKBACK_DAYS,
            "series": series_artifacts,
        }
        (directory / "feature_schema.json").write_text(
            json.dumps(feature_schema, indent=2),
            encoding="utf-8",
        )

        passed_series = {
            series_id: report
            for series_id, report in series_reports.items()
            if report["status"] == "available"
        }
        if not passed_series:
            return {
                "status": "skipped",
                "reason": "no_series_passed_acceptance",
                "series": series_reports,
            }

        if db is None:
            raise RuntimeError("A database session is required to promote forecast artifacts")
        version = f"forecast-lstm-v1-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
        promoted = activate_forecast_model_version(
            db,
            version,
            directory,
            metrics=series_reports,
            feature_schema=feature_schema,
        )

    return {
        "status": "promoted",
        "version": promoted["version"],
        "series": series_reports,
    }
