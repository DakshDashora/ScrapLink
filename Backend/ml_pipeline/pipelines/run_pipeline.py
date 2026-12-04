"""Canonical, reproducible data-pipeline entry point.

Run from the Backend directory with:
    python -m ml_pipeline.pipelines.run_pipeline
"""

import json
import time

from ..etl.canonical import build_canonical_datasets
from ..etl.pipeline_config import (
    EDA_DIR,
    FEATURE_VERSION,
    LEAKAGE_AUDIT_PATH,
    REFERENCE_LEAKAGE_AUDIT_PATH,
    REFERENCE_SERIES_AUDIT_PATH,
    PIPELINE_MANIFEST_PATH,
    PIPELINE_VERSION,
    REPORTS_DIR,
)
from ..etl.quality_reports import build_quality_reports
from ..etl.reference_features import build_reference_price_dataset
from ..etl.series_audit import audit_reference_series
from ..etl.trainable import build_trainable_dataset
from ..etl.validation import validate_canonical_data, validate_reference_data
from ..core.logger import logger


def run_full_ml_data_pipeline() -> dict:
    started = time.time()
    logger.info("Starting ScrapLink canonical ML data pipeline")

    canonical = build_canonical_datasets()
    series_audit = audit_reference_series(canonical["reference"])
    REFERENCE_SERIES_AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REFERENCE_SERIES_AUDIT_PATH.write_text(
        json.dumps(series_audit, indent=2, sort_keys=True), encoding="utf-8"
    )
    validation = validate_canonical_data(canonical["scrap"], canonical["mcx"])
    reference_validation = validate_reference_data(canonical["reference"])
    reports = build_quality_reports(
        canonical["scrap"], canonical["mcx"], EDA_DIR, canonical["reference"]
    )
    trainable = build_trainable_dataset()
    (REPORTS_DIR / "eda" / "training_eligibility.json").write_text(
        json.dumps(trainable["eligibility"], indent=2), encoding="utf-8"
    )
    reference_trainable = build_reference_price_dataset()

    LEAKAGE_AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEAKAGE_AUDIT_PATH.write_text(
        json.dumps(trainable["leakage_audit"], indent=2), encoding="utf-8"
    )
    REFERENCE_LEAKAGE_AUDIT_PATH.write_text(
        json.dumps(reference_trainable["leakage_audit"], indent=2), encoding="utf-8"
    )
    manifest = {
        "pipeline_version": PIPELINE_VERSION,
        "feature_version": FEATURE_VERSION,
        "generation_seconds": round(time.time() - started, 3),
        "validation": validation,
        "reference_validation": reference_validation,
        "reference_series_audit": {
            "status": series_audit["status"],
            "series_count": series_audit["series_count"],
            "path": str(REFERENCE_SERIES_AUDIT_PATH),
        },
        "canonical": canonical["manifest"],
        "trainable_rows": int(len(trainable["dataset"])),
        "trainability": trainable["eligibility"],
        "trainable_path": trainable["path"],
        "reference_dataset": reference_trainable.get("metadata", {}),
        "reference_dataset_path": reference_trainable["path"],
        "model_training": "not_run",
        "reports": reports,
    }
    PIPELINE_MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    PIPELINE_MANIFEST_PATH.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    logger.info(
        "Pipeline complete: scrap=%s, mcx=%s, scrap_trainable=%s, reference_trainable=%s",
        len(canonical["scrap"]),
        len(canonical["mcx"]),
        len(trainable["dataset"]),
        len(reference_trainable["dataset"]),
    )
    return manifest


if __name__ == "__main__":
    run_full_ml_data_pipeline()
