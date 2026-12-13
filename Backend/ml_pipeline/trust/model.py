"""Isolation Forest training and loading for real marketplace listings."""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.ensemble import IsolationForest

from .feature_extractor import FEATURE_NAMES, extract_listing_features, to_feature_vector

ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts"
METADATA_FILENAME = "metadata.json"
MODEL_VERSION_PREFIX = "isoforest-v1.1.0"
MIN_REAL_TRAINING_RECORDS = int(
    os.getenv("ML_TRUST_MIN_TRAINING_RECORDS", "20")
)
if MIN_REAL_TRAINING_RECORDS < 5:
    raise ValueError("ML_TRUST_MIN_TRAINING_RECORDS must be at least 5")
TRAINING_SOURCE = "scrap_listings"


class TrustModelUnavailable(RuntimeError):
    """Raised when a verified real-data trust model cannot be used."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def _validated_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    validated = []
    for record in records:
        material = str(record.get("material_name") or "").strip()
        try:
            quantity = float(record.get("quantity"))
        except (TypeError, ValueError):
            continue
        if not material or not math.isfinite(quantity) or quantity <= 0:
            continue
        price = record.get("asking_price")
        if price is not None:
            try:
                price = float(price)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(price) or price < 0:
                continue
        validated.append({
            **record,
            "material_name": material,
            "quantity": quantity,
            "asking_price": price,
            "unit": str(record.get("unit") or "kg"),
        })
    return validated


def train_baseline_isolation_forest(
    records: list[dict[str, Any]],
    contamination: float = 0.10,
    random_state: int = 42,
) -> dict[str, Any]:
    """Train and persist only from validated marketplace listing records."""
    validated = _validated_records(records)
    if len(validated) < MIN_REAL_TRAINING_RECORDS:
        raise TrustModelUnavailable(
            "insufficient_real_training_data",
            f"At least {MIN_REAL_TRAINING_RECORDS} valid real listings are required; "
            f"received {len(validated)}.",
        )
    if not 0 < contamination <= 0.5:
        raise ValueError("contamination must be greater than 0 and at most 0.5")

    vectors = []
    for record in validated:
        features = extract_listing_features(
            material_name=record["material_name"],
            asking_price=record.get("asking_price"),
            quantity=record["quantity"],
            unit=record["unit"],
            category=record.get("category"),
            grade=record.get("grade"),
            description=record.get("description"),
            location=record.get("location"),
        )
        vectors.append(to_feature_vector(features))

    X = np.asarray(vectors, dtype=np.float64)
    if X.shape != (len(validated), len(FEATURE_NAMES)) or not np.isfinite(X).all():
        raise ValueError("Training features must be finite and match the feature schema")

    model = IsolationForest(
        n_estimators=100,
        contamination=contamination,
        random_state=random_state,
        n_jobs=-1,
    ).fit(X)

    version = f"{MODEL_VERSION_PREFIX}-{datetime.now(timezone.utc):%Y%m%d%H%M%S%f}"
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    model_path = ARTIFACTS_DIR / f"{version}.joblib"
    metadata_path = ARTIFACTS_DIR / METADATA_FILENAME
    temporary_model_path = model_path.with_suffix(".joblib.tmp")
    temporary_metadata_path = metadata_path.with_suffix(".json.tmp")

    metadata = {
        "model_version": version,
        "artifact_filename": model_path.name,
        "algorithm": "IsolationForest",
        "contamination": contamination,
        "n_estimators": 100,
        "feature_names": FEATURE_NAMES,
        "trained_records_count": len(validated),
        "training_source": TRAINING_SOURCE,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "active",
        "purpose": "Decision-support listing anomaly detection",
    }

    try:
        joblib.dump(model, temporary_model_path)
        temporary_metadata_path.write_text(
            json.dumps(metadata, indent=2),
            encoding="utf-8",
        )
        temporary_model_path.replace(model_path)
        temporary_metadata_path.replace(metadata_path)
    finally:
        temporary_model_path.unlink(missing_ok=True)
        temporary_metadata_path.unlink(missing_ok=True)

    return {
        "status": "trained",
        "model_version": version,
        "training_source": TRAINING_SOURCE,
        "trained_records": len(validated),
        "model_path": str(model_path),
        "metadata_path": str(metadata_path),
    }


def load_baseline_isolation_forest() -> tuple[IsolationForest, dict[str, Any]]:
    """Load only a model whose metadata proves it was trained on real listings."""
    metadata_path = ARTIFACTS_DIR / METADATA_FILENAME
    if not metadata_path.is_file():
        raise TrustModelUnavailable(
            "model_artifact_missing",
            "A trained marketplace trust model is not available.",
        )

    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TrustModelUnavailable(
            "invalid_model_metadata",
            "The marketplace trust model metadata is missing or invalid.",
        ) from exc

    if (
        metadata.get("status") != "active"
        or metadata.get("algorithm") != "IsolationForest"
        or metadata.get("training_source") != TRAINING_SOURCE
        or metadata.get("feature_names") != FEATURE_NAMES
        or not isinstance(metadata.get("trained_records_count"), int)
        or metadata["trained_records_count"] < MIN_REAL_TRAINING_RECORDS
        or not isinstance(metadata.get("model_version"), str)
        or not metadata["model_version"].startswith(MODEL_VERSION_PREFIX + "-")
    ):
        raise TrustModelUnavailable(
            "unverified_model_artifact",
            "The trust model is not verified as trained on sufficient real marketplace data.",
        )

    artifact_filename = metadata.get("artifact_filename")
    if (
        not isinstance(artifact_filename, str)
        or Path(artifact_filename).name != artifact_filename
        or not artifact_filename.startswith(MODEL_VERSION_PREFIX + "-")
        or not artifact_filename.endswith(".joblib")
    ):
        raise TrustModelUnavailable(
            "invalid_model_metadata",
            "The trust model metadata has an invalid artifact reference.",
        )
    model_path = ARTIFACTS_DIR / artifact_filename
    if not model_path.is_file():
        raise TrustModelUnavailable(
            "model_artifact_missing",
            "The trained marketplace trust model artifact is missing.",
        )

    try:
        model = joblib.load(model_path)
    except Exception as exc:
        raise TrustModelUnavailable(
            "model_artifact_unreadable",
            "The marketplace trust model artifact could not be loaded.",
        ) from exc
    return model, metadata
