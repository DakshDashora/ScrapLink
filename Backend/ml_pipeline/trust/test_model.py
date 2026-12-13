import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import model
from ..api.schemas import TrustScoreResponse
from .trust_service import evaluate_listing_trust


def _marketplace_records(count=25):
    return [
        {
            "material_name": f"Steel Scrap {index % 3}",
            "asking_price": 30 + index,
            "quantity": 500 + index * 100,
            "unit": "kg",
            "category": "Steel",
            "grade": "Mixed",
            "description": f"Marketplace listing {index}",
            "location": {"city": "Delhi", "latitude": 28.7, "longitude": 77.1},
        }
        for index in range(count)
    ]


class TrustModelTests(unittest.TestCase):
    def test_training_rejects_insufficient_real_records(self):
        with self.assertRaises(model.TrustModelUnavailable) as caught:
            model.train_baseline_isolation_forest(_marketplace_records(4))

        self.assertEqual(caught.exception.reason, "insufficient_real_training_data")

    def test_missing_model_is_explicitly_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(model, "ARTIFACTS_DIR", Path(directory)):
                with self.assertRaises(model.TrustModelUnavailable) as caught:
                    model.load_baseline_isolation_forest()

        self.assertEqual(caught.exception.reason, "model_artifact_missing")

    def test_seed_or_legacy_metadata_is_not_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / model.METADATA_FILENAME).write_text(
                json.dumps({
                    "model_version": "isoforest-v1.0.0-20261021",
                    "algorithm": "IsolationForest",
                    "trained_records_count": 19,
                    "status": "active",
                }),
                encoding="utf-8",
            )
            with patch.object(model, "ARTIFACTS_DIR", root):
                with self.assertRaises(model.TrustModelUnavailable) as caught:
                    model.load_baseline_isolation_forest()

        self.assertEqual(caught.exception.reason, "unverified_model_artifact")

    def test_training_records_provenance_and_loads_model(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(model, "ARTIFACTS_DIR", Path(directory)):
                result = model.train_baseline_isolation_forest(_marketplace_records())
                loaded_model, metadata = model.load_baseline_isolation_forest()

        self.assertEqual(result["training_source"], "scrap_listings")
        self.assertEqual(metadata["trained_records_count"], 25)
        self.assertEqual(metadata["training_source"], "scrap_listings")
        self.assertIsNotNone(loaded_model)

    def test_scoring_returns_unavailable_without_verified_model(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(model, "ARTIFACTS_DIR", Path(directory)):
                result = evaluate_listing_trust(
                    material_name="Steel Scrap",
                    asking_price=40,
                    quantity=1000,
                )

        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["reason"], "model_artifact_missing")
        self.assertIsNone(result["anomaly_score"])
        response = TrustScoreResponse(**result)
        self.assertEqual(response.status, "unavailable")


if __name__ == "__main__":
    unittest.main()
