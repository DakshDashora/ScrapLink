"""Inference for the active 15-day market-reference LSTM forecast."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import joblib
import numpy as np
import pandas as pd
import torch
from sqlalchemy.orm import Session

from ..core.db_store import load_source_dataframes
from ..storage.cloudinary_models import download_model_artifacts
from ..training.model_registry import load_active_forecast_metadata
from ..utils import FORECAST_HORIZON_DAYS, FORECAST_LOOKBACK_DAYS


class _LSTM(torch.nn.Module):
    def __init__(self, hidden_size: int = 32):
        super().__init__()
        self.lstm = torch.nn.LSTM(1, hidden_size, batch_first=True)
        self.output = torch.nn.Linear(hidden_size, FORECAST_HORIZON_DAYS)

    def forward(self, values: torch.Tensor) -> torch.Tensor:
        _, (hidden, _) = self.lstm(values)
        return self.output(hidden[-1])


_FORECAST_CACHE: dict[str, dict[str, Any]] = {}


def _resolve_series(metadata: dict[str, Any], material: str) -> tuple[str, dict[str, Any]] | None:
    schema = metadata.get("feature_schema") or {}
    series = schema.get("series") or {}
    wanted = material.strip().casefold()
    for series_id, definition in series.items():
        if not isinstance(definition, dict):
            continue
        if str(series_id).split(":", 1)[-1].strip().casefold() == wanted:
            return str(series_id), definition
        ticker = str(series_id).split(":", 1)[0].strip().casefold()
        if ticker == wanted:
            return str(series_id), definition
    return None


def get_forecast(
    material: str,
    horizon: int = FORECAST_HORIZON_DAYS,
    *,
    db: Session,
) -> dict[str, Any]:
    if horizon != FORECAST_HORIZON_DAYS:
        raise ValueError("Only a 15-day forecast horizon is supported")
    if not material or not material.strip():
        raise ValueError("material is required")

    metadata = load_active_forecast_metadata(db)
    if metadata is None:
        return {
            "status": "unavailable",
            "reason": "no_active_forecast_model",
            "material": material.strip(),
            "horizon": FORECAST_HORIZON_DAYS,
        }

    resolved = _resolve_series(metadata, material)
    if resolved is None:
        return {
            "status": "unavailable",
            "reason": "unsupported_material",
            "material": material.strip(),
            "horizon": FORECAST_HORIZON_DAYS,
        }
    series_id, definition = resolved
    metrics = metadata.get("metrics") or {}
    series_metrics = metrics.get(series_id) or {}
    if series_metrics.get("status") != "available":
        return {
            "status": "unavailable",
            "reason": series_metrics.get("reason") or "forecast_series_not_accepted",
            "material": material.strip(),
            "horizon": FORECAST_HORIZON_DAYS,
            "model_version": metadata["version"],
        }

    version = str(metadata["version"])
    loaded = _FORECAST_CACHE.get(version)
    if loaded is None:
        directory = download_model_artifacts(metadata)
        model_file = definition.get("artifact_file")
        scaler_file = definition.get("scaler_file")
        if not isinstance(model_file, str) or not isinstance(scaler_file, str):
            raise RuntimeError("Active forecast schema has invalid artifact paths")
        model = _LSTM()
        state = torch.load(directory / model_file, map_location="cpu", weights_only=True)
        model.load_state_dict(state)
        model.eval()
        loaded = {
            "model": model,
            "scaler": joblib.load(directory / scaler_file),
        }
        _FORECAST_CACHE.clear()
        _FORECAST_CACHE[version] = loaded

    reference = load_source_dataframes(db)["reference"]
    frame = reference[
        reference["ticker"].astype(str).str.strip().str.casefold()
        == series_id.split(":", 1)[0].strip().casefold()
    ].copy()
    frame["observation_date"] = pd.to_datetime(
        frame["observation_date"], errors="coerce", utc=True
    ).dt.tz_localize(None).dt.normalize()
    frame["value"] = pd.to_numeric(frame["reference_price"], errors="coerce")
    frame = frame[
        frame["observation_date"].notna()
        & frame["value"].notna()
        & np.isfinite(frame["value"].to_numpy(dtype=float))
        & frame["value"].gt(0)
    ].drop_duplicates("observation_date", keep="last").sort_values("observation_date")

    if len(frame) < FORECAST_LOOKBACK_DAYS:
        return {
            "status": "unavailable",
            "reason": "insufficient_inference_history",
            "material": material.strip(),
            "horizon": FORECAST_HORIZON_DAYS,
            "model_version": version,
        }

    context_values = frame["value"].to_numpy(dtype=np.float32)[
        -FORECAST_LOOKBACK_DAYS:
    ]
    context_scaled = loaded["scaler"].transform(
        context_values.reshape(-1, 1)
    ).reshape(-1)
    with torch.no_grad():
        predicted_scaled = loaded["model"](
            torch.tensor(context_scaled, dtype=torch.float32).reshape(1, -1, 1)
        ).numpy().reshape(-1)
    predicted = loaded["scaler"].inverse_transform(
        predicted_scaled.reshape(-1, 1)
    ).reshape(-1)
    if not np.isfinite(predicted).all() or (predicted < 0).any():
        raise RuntimeError("Forecast model produced invalid values")

    last_date = frame["observation_date"].iloc[-1]
    currency_values = sorted({
        str(value).strip()
        for value in frame["source_currency"].dropna().tolist()
        if str(value).strip()
    })
    unit_values = sorted({
        str(value).strip()
        for value in frame["source_unit"].dropna().tolist()
        if str(value).strip()
    })
    forecast_points = [
        {
            "date": (last_date + timedelta(days=offset + 1)).strftime("%Y-%m-%d"),
            "value": round(float(value), 6),
        }
        for offset, value in enumerate(predicted)
    ]
    return {
        "status": "available",
        "material": material.strip(),
        "horizon": FORECAST_HORIZON_DAYS,
        "forecast": forecast_points,
        "currency": currency_values[0] if len(currency_values) == 1 else None,
        "unit": unit_values[0] if len(unit_values) == 1 else None,
        "source": "YahooFinance",
        "series": series_id,
        "model_version": version,
        "is_guaranteed_transaction_price": False,
    }
