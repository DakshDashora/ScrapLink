"""Standalone FastAPI service for cron-triggered ML pipeline jobs."""

from __future__ import annotations

import tempfile
from time import perf_counter
from pathlib import Path
from uuid import uuid4

from fastapi import Body, Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..core.database import get_db, init_database
from ..core.db_store import (
    finish_run,
    backfill_scrap_price_conversions,
    load_source_dataframes,
    persist_canonical_sources,
    persist_features,
    start_run,
)
from ..core.db_models import PipelineRun
from ..core.job_lock import job_lock
from ..core.logger import logger
from .schemas import (
    DailyIngestionResponse,
    FeatureEngineeringResponse,
    HealthResponse,
    JobStatusResponse,
    JobTriggerRequest,
    PredictionRequest,
    PredictionResponse,
    TrainingResponse,
    WeeklyAnalysisResponse,
    ForecastResponse,
    ForecastTrainingResponse,
    EmbeddingRequest,
    EmbeddingResponse,
    MatchRequest,
    MatchResponse,
    RankedMatchItem,
    TrustScoreRequest,
    TrustScoreResponse,
    TrustTrainingResponse,
)
from ..etl.canonical import build_canonical_datasets
from ..etl.analysis_reports import build_analytical_summary
from ..etl.quality_reports import build_quality_reports
from ..etl.trainable import build_trainable_dataset
from ..storage.cloudinary_reports import (
    download_analysis_report,
    upload_analysis_report,
)
from ..storage.cloudinary_models import _cloudinary, _private_download_url
from ..jobs.collect_daily import run_collection
from ..pipelines.run_pipeline import run_full_ml_data_pipeline
from ..utils import ML_JOB_TOKEN
from .predict_service import get_price_prediction
from .forecast_service import get_forecast
from ..matching.text_normalizer import build_matching_text
from ..matching.embedding_engine import (
    generate_embedding,
    generate_batch_embeddings,
    EMBEDDING_VERSION,
    EMBEDDING_DIM,
)
from ..matching.vector_matcher import rank_candidates
from ..trust.trust_service import evaluate_listing_trust
from ..trust.model import (
    TrustModelUnavailable,
    train_baseline_isolation_forest,
)

app = FastAPI(title="ScrapLink ML Pipeline Service", version="1.0.0")
logger.info("ML FastAPI application object created")


def _upload_report_with_status(
    category: str,
    run: PipelineRun,
    summary: dict,
) -> dict[str, str]:
    try:
        return upload_analysis_report(
            category,
            run.started_at,
            run.id,
            summary,
        )
    except Exception as exc:
        logger.exception(
            "Could not upload %s analysis report for run %s",
            category,
            run.id,
        )
        return {
            "status": "failed",
            "category": category,
            "run_id": str(run.id),
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
        }


def require_job_token(x_ml_job_token: str | None = Header(default=None)) -> None:
    if not ML_JOB_TOKEN or x_ml_job_token != ML_JOB_TOKEN:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid ML job token")


@app.on_event("startup")
def startup() -> None:
    started = perf_counter()
    logger.info("Application startup: beginning database initialization")
    init_database()
    logger.info("Application startup: database initialization finished")
    logger.info("Application startup complete in %.2f seconds", perf_counter() - started)


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok", service="ml_pipeline")


@app.post("/predict-price", response_model=PredictionResponse)
def predict_price(
    request: PredictionRequest,
    db: Session = Depends(get_db),
    _: None = Depends(require_job_token),
) -> PredictionResponse:
    try:
        result = get_price_prediction(**request.model_dump(exclude_none=True), db=db)
        return PredictionResponse(**result)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/forecast/{material}", response_model=ForecastResponse)
def forecast_price(
    material: str,
    horizon: int = 15,
    db: Session = Depends(get_db),
) -> ForecastResponse:
    try:
        return ForecastResponse(**get_forecast(material, horizon, db=db))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (FileNotFoundError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/jobs/daily-ingestion", response_model=DailyIngestionResponse)
def daily_ingestion(
    _request: JobTriggerRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    _: None = Depends(require_job_token),
) -> DailyIngestionResponse:
    try:
        lock = job_lock(db, "daily_ingestion")
        lock.__enter__()
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Daily ingestion is already running") from exc
    run = start_run(db, "daily_ingestion")
    try:
        collection = run_collection()
        canonical = build_canonical_datasets()
        persistence = persist_canonical_sources(
            db, canonical["scrap"], canonical["mcx"], canonical["reference"]
        )
        legacy_conversions = backfill_scrap_price_conversions(db)
        sources = load_source_dataframes(db)
        trainable = build_trainable_dataset(
            sources["scrap"], sources["mcx"], persist_artifacts=False
        )
        analysis_summary = build_analytical_summary(
            sources,
            trainable["dataset"],
            persistence,
            job_type="daily_ingestion",
            legacy_rows_converted=legacy_conversions,
        )
        report_reference = _upload_report_with_status(
            "daily", run, analysis_summary
        )
        details = {
            "collection": collection,
            "manifest": canonical["manifest"],
            "legacy_scrap_rows_converted": legacy_conversions,
            "analysis_report": report_reference,
        }
        finish_run(
            db,
            run,
            "succeeded",
            details=details,
            rows_read=len(canonical["scrap"]),
            rows_written=persistence["inserted"] + persistence["updated"] + legacy_conversions,
        )
        return DailyIngestionResponse(
            status="succeeded",
            run_id=run.id,
            persistence=persistence,
            details=details,
            analysis_report=report_reference,
        )
    except Exception as exc:
        logger.exception("Daily ingestion failed for run %s", run.id)
        finish_run(db, run, "failed", error_message=str(exc))
        raise HTTPException(status_code=500, detail="Daily ingestion failed") from exc
    finally:
        lock.__exit__(None, None, None)


@app.post("/jobs/feature-engineering", response_model=FeatureEngineeringResponse)
def feature_engineering(
    _request: JobTriggerRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    _: None = Depends(require_job_token),
) -> FeatureEngineeringResponse:
    try:
        lock = job_lock(db, "feature_engineering")
        lock.__enter__()
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Feature engineering is already running") from exc
    run = start_run(db, "feature_engineering")
    try:
        legacy_conversions = backfill_scrap_price_conversions(db)
        persisted_sources = load_source_dataframes(db)
        result = build_trainable_dataset(
            scrap=persisted_sources["scrap"],
            mcx=persisted_sources["mcx"],
            persist_artifacts=False,
        )
        persistence = persist_features(db, result["dataset"])
        finish_run(
            db,
            run,
            "succeeded",
            details={
                **result["eligibility"],
                "legacy_scrap_rows_converted": legacy_conversions,
            },
            rows_read=len(result["dataset"]),
            rows_written=persistence["inserted"] + persistence["updated"],
        )
        return FeatureEngineeringResponse(
            status="succeeded",
            run_id=run.id,
            persistence=persistence,
            eligibility={
                **result["eligibility"],
                "legacy_scrap_rows_converted": legacy_conversions,
            },
        )
    except Exception as exc:
        logger.exception("Feature engineering failed for run %s", run.id)
        finish_run(db, run, "failed", error_message=str(exc))
        raise HTTPException(status_code=500, detail="Feature engineering failed") from exc
    finally:
        lock.__exit__(None, None, None)


@app.post("/jobs/weekly-analysis", response_model=WeeklyAnalysisResponse)
def weekly_analysis(
    _request: JobTriggerRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    _: None = Depends(require_job_token),
) -> WeeklyAnalysisResponse:
    try:
        lock = job_lock(db, "weekly_analysis")
        lock.__enter__()
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Weekly analysis is already running") from exc
    run = start_run(db, "weekly_analysis")
    try:
        legacy_conversions = backfill_scrap_price_conversions(db)
        sources = load_source_dataframes(db)
        result = build_trainable_dataset(
            sources["scrap"], sources["mcx"], persist_artifacts=False
        )
        persistence = persist_features(db, result["dataset"])
        analysis_summary = build_analytical_summary(
            sources,
            result["dataset"],
            persistence,
            job_type="weekly_analysis",
            legacy_rows_converted=legacy_conversions,
        )
        report_reference = _upload_report_with_status(
            "weekly", run, analysis_summary
        )
        finish_run(
            db, run, "succeeded", details={
                "eligibility": result["eligibility"],
                "analysis_report": report_reference,
            },
            rows_read=len(result["dataset"]),
            rows_written=persistence["inserted"] + persistence["updated"],
        )
        return WeeklyAnalysisResponse(
            status="succeeded",
            manifest={
                "run_id": run.id,
                "source_rows": {key: len(value) for key, value in sources.items()},
                "feature_persistence": persistence,
                "eligibility": result["eligibility"],
                "legacy_scrap_rows_converted": legacy_conversions,
                "analysis_report": report_reference,
            },
            analysis_report=report_reference,
        )
    except Exception as exc:
        logger.exception("Weekly analysis failed for run %s", run.id)
        finish_run(db, run, "failed", error_message=str(exc))
        raise HTTPException(status_code=500, detail="Weekly analysis failed") from exc
    finally:
        lock.__exit__(None, None, None)


@app.post("/jobs/train", response_model=TrainingResponse)
def train(
    _request: JobTriggerRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    _: None = Depends(require_job_token),
) -> TrainingResponse:
    from ..training.retrain_model import retrain
    try:
        lock = job_lock(db, "train")
        lock.__enter__()
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Training is already running") from exc
    run = start_run(db, "train")
    try:
        legacy_conversions = backfill_scrap_price_conversions(db)
        sources = load_source_dataframes(db)
        dataset_result = build_trainable_dataset(
            sources["scrap"], sources["mcx"], persist_artifacts=False
        )
        persistence = persist_features(db, dataset_result["dataset"])
        result = retrain(dataset_result["dataset"], db=db)
        analysis_summary = build_analytical_summary(
            sources,
            dataset_result["dataset"],
            persistence,
            job_type="monthly_training",
            legacy_rows_converted=legacy_conversions,
        )
        analysis_summary["training_result"] = result
        report_reference = _upload_report_with_status(
            "monthly", run, analysis_summary
        )
        result["feature_persistence"] = persistence
        result["legacy_scrap_rows_converted"] = legacy_conversions
        result["analysis_report"] = report_reference
        finish_run(
            db,
            run,
            "succeeded",
            details=result,
            rows_written=persistence["inserted"] + persistence["updated"],
        )
        return TrainingResponse(**result)
    except Exception as exc:
        logger.exception("Training failed for run %s", run.id)
        finish_run(db, run, "failed", error_message=str(exc))
        raise HTTPException(status_code=500, detail="Training failed") from exc
    finally:
        lock.__exit__(None, None, None)


@app.post("/jobs/train-forecast", response_model=ForecastTrainingResponse)
def train_forecast(
    _request: JobTriggerRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    _: None = Depends(require_job_token),
) -> ForecastTrainingResponse:
    from ..training.forecast import retrain_forecast
    try:
        lock = job_lock(db, "train_forecast")
        lock.__enter__()
    except Exception as exc:
        raise HTTPException(
            status_code=409,
            detail="Forecast training is already running",
        ) from exc
    run = start_run(db, "train_forecast")
    try:
        sources = load_source_dataframes(db)
        result = retrain_forecast(sources["reference"], db=db)
        finish_run(
            db,
            run,
            "succeeded",
            details=result,
            rows_read=len(sources["reference"]),
            rows_written=len(result["series"]),
        )
        return ForecastTrainingResponse(**result)
    except Exception as exc:
        logger.exception("Forecast training failed for run %s", run.id)
        finish_run(db, run, "failed", error_message=str(exc))
        raise HTTPException(
            status_code=500,
            detail="Forecast training failed",
        ) from exc
    finally:
        lock.__exit__(None, None, None)


@app.post("/jobs/export-trainable-dataset")
def export_trainable_dataset(
    db: Session = Depends(get_db),
    _: None = Depends(require_job_token),
) -> dict[str, str | int]:
    try:
        sources = load_source_dataframes(db)
        result = build_trainable_dataset(
            sources["scrap"],
            sources["mcx"],
            persist_artifacts=False,
        )
        dataset = result["dataset"]
        export_columns = [
            "observation_date", "material", "scrap_type", "is_trainable",
            "price_inr_per_kg",
            *result["schema"]["feature_names"],
        ]
        export_id = uuid4().hex
        public_id = f"exports/trainable_datasets/{export_id}.csv"
        with tempfile.TemporaryDirectory(prefix="scraplink-dataset-export-") as temporary:
            csv_path = Path(temporary) / "trainable_dataset.csv"
            dataset[export_columns].to_csv(csv_path, index=False)
            uploaded = _cloudinary().uploader.upload(
                str(csv_path),
                resource_type="raw",
                type="private",
                public_id=public_id,
                overwrite=False,
                unique_filename=False,
                use_filename=False,
            )
        if uploaded.get("public_id") != public_id:
            raise RuntimeError("Cloudinary returned an unexpected dataset export ID")
        return {
            "status": "uploaded",
            "rows": int(len(dataset)),
            "download_url": _private_download_url(public_id),
            "url_expires_in_seconds": 300,
        }
    except Exception as exc:
        logger.exception("Trainable dataset export failed")
        raise HTTPException(
            status_code=500, detail="Trainable dataset export failed"
        ) from exc


@app.get("/reports/{run_id}")
def analysis_report(
    run_id: int,
    _: None = Depends(require_job_token),
    db: Session = Depends(get_db),
) -> JSONResponse:
    run = db.get(PipelineRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Pipeline run not found")
    details = run.details or {}
    reference = details.get("analysis_report")
    if not isinstance(reference, dict):
        raise HTTPException(status_code=404, detail="Analysis report is not available for this run")
    if reference.get("status") == "failed":
        raise HTTPException(
            status_code=404,
            detail=f"Analysis report upload failed: {reference.get('error', 'unknown error')}",
        )
    try:
        report = download_analysis_report(reference)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Stored analysis report is invalid") from exc
    except Exception as exc:
        logger.exception("Could not retrieve analysis report for run %s", run_id)
        raise HTTPException(status_code=502, detail="Could not retrieve analysis report") from exc
    return JSONResponse(content=report)


@app.get("/jobs/{run_id}", response_model=JobStatusResponse)
def job_status(
    run_id: int,
    _: None = Depends(require_job_token),
    db: Session = Depends(get_db),
) -> JobStatusResponse:
    run = db.get(PipelineRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Pipeline run not found")
    return JobStatusResponse(
        run_id=run.id,
        job_type=run.job_type,
        status=run.status,
        rows_read=run.rows_read,
        rows_written=run.rows_written,
        details=run.details,
        error_message=run.error_message,
        started_at=run.started_at.isoformat(),
        completed_at=run.completed_at.isoformat() if run.completed_at else None,
    )




# ==============================================================================
# SPRINT 3: Semantic Matching & Trust Anomaly Endpoints
# ==============================================================================

@app.post("/embed", response_model=EmbeddingResponse)
def embed_text(
    request: EmbeddingRequest,
    _: None = Depends(require_job_token),
) -> EmbeddingResponse:
    """Generate a 384-dimensional Sentence-BERT vector for matching text."""
    if request.text:
        text = request.text.strip()
    else:
        text = build_matching_text(
            material_name=request.material_name or "",
            category=request.category,
            grade=request.grade,
            description=request.description,
            quantity=request.quantity,
            unit=request.unit,
            location=request.location,
        )

    vec = generate_embedding(text)
    return EmbeddingResponse(
        status="success",
        model_version=EMBEDDING_VERSION,
        embedding=vec,
        dimension=len(vec),
        normalized_text=text,
    )


@app.post("/matches/rank", response_model=MatchResponse)
def rank_requirement_matches(
    request: MatchRequest,
    _: None = Depends(require_job_token),
) -> MatchResponse:
    """Compute semantic matches and apply hard constraints between requirement and listings."""
    # 1. Resolve requirement embedding
    if request.requirement_vector and len(request.requirement_vector) > 0:
        req_vec = request.requirement_vector
    elif request.requirement_text:
        req_vec = generate_embedding(request.requirement_text)
    else:
        norm_text = build_matching_text(
            material_name=request.material_name or "",
            category=request.category,
            grade=request.grade,
            description=request.description,
            quantity=request.quantity,
            unit=request.unit,
            location=request.location,
        )
        req_vec = generate_embedding(norm_text)

    # 2. Prepare candidate listings
    prepared_candidates = []
    for cand in request.candidate_listings:
        c_dict = cand.model_dump()
        if not c_dict.get("embedding"):
            c_text = build_matching_text(
                material_name=c_dict.get("material_name", ""),
                category=c_dict.get("category"),
                grade=c_dict.get("grade"),
                description=c_dict.get("description"),
                quantity=c_dict.get("quantity"),
                unit=c_dict.get("unit"),
                location=c_dict.get("location"),
            )
            c_dict["embedding"] = generate_embedding(c_text)
        prepared_candidates.append(c_dict)

    # 3. Rank candidates using cosine similarity & hard filters
    ranked = rank_candidates(
        requirement_vector=req_vec,
        candidate_listings=prepared_candidates,
        top_k=request.top_k,
        min_similarity=request.min_similarity,
        enforce_active_only=request.enforce_active_only,
    )

    ranked_items = [RankedMatchItem(**r) for r in ranked]

    return MatchResponse(
        status="success",
        total_candidates_evaluated=len(request.candidate_listings),
        matches_found=len(ranked_items),
        top_matches=ranked_items,
        model_version=EMBEDDING_VERSION,
        disclaimer="Semantic matches are decision-support suggestions based on vector similarity and active marketplace filters.",
    )


@app.post("/trust/score", response_model=TrustScoreResponse)
def score_listing_trust(
    request: TrustScoreRequest,
    _: None = Depends(require_job_token),
) -> TrustScoreResponse:
    """Evaluate listing trust and anomaly indicators via baseline Isolation Forest."""
    result = evaluate_listing_trust(
        material_name=request.material_name,
        asking_price=request.asking_price,
        quantity=request.quantity,
        unit=request.unit,
        category=request.category,
        grade=request.grade,
        description=request.description,
        location=request.location,
        benchmark_price=request.benchmark_price,
    )
    return TrustScoreResponse(**result)


@app.post("/trust/train", response_model=TrustTrainingResponse)
def train_trust_model(
    db: Session = Depends(get_db),
    _: None = Depends(require_job_token),
) -> TrustTrainingResponse:
    """Train the trust baseline from persisted marketplace listings only."""
    try:
        lock = job_lock(db, "trust_training")
        lock.__enter__()
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Trust training is already running") from exc

    try:
        try:
            rows = db.execute(text("""
                SELECT
                    listing.material_name,
                    listing.asking_price,
                    listing.quantity,
                    listing.unit::text AS unit,
                    category.name AS category,
                    listing.grade,
                    listing.description,
                    listing.location
                FROM scrap_listings AS listing
                LEFT JOIN scrap_categories AS category
                    ON category.id = listing.category_id
            """)).mappings().all()
        except SQLAlchemyError as exc:
            logger.exception("Could not load marketplace listings for trust training")
            raise HTTPException(
                status_code=503,
                detail="Marketplace listing data is unavailable for trust training",
            ) from exc

        try:
            result = train_baseline_isolation_forest(
                [dict(row) for row in rows]
            )
        except TrustModelUnavailable as exc:
            raise HTTPException(
                status_code=422,
                detail={"code": exc.reason, "message": str(exc)},
            ) from exc
        except (OSError, ValueError) as exc:
            logger.exception("Trust model training failed")
            raise HTTPException(
                status_code=500,
                detail="Trust model training failed",
            ) from exc
        return TrustTrainingResponse(**result)
    finally:
        lock.__exit__(None, None, None)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("ml_pipeline.api.service:app", host="0.0.0.0", port=8010)
