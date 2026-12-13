from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.constants import DISCLAIMER
from app.database import close_client, ensure_indexes, ping
from app.ml.predictor import model_loaded
from app.image_processing.retinal_validation import validator_loaded
from app.routes.meta import router as meta_router
from app.routes.patients import router as patients_router
from app.routes.screenings import router as screenings_router
from app.routes.bulk_screenings import router as bulk_screenings_router
from app.services.bulk_cleanup import (
    cleanup_expired_bulk_previews,
    recover_interrupted_bulk_batches,
)
from app.services.files import ensure_dirs
from app.services.store import seed_users

logger = logging.getLogger("drassist")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    ensure_dirs()
    try:
        ensure_indexes()
        seed_users()
        logger.info("MongoDB ready: %s", ping())
    except Exception:
        logger.exception("MongoDB initialization failed — start MongoDB and restart the API")
    loaded = model_loaded()
    logger.info("Keras model loaded: %s (%s)", loaded, settings.model_file)
    retinal_validator_loaded = validator_loaded()
    logger.info(
        "Retinal validator loaded: %s (%s)",
        retinal_validator_loaded,
        settings.retinal_validator_file,
    )
    cleanup_expired_bulk_previews()
    recovery = recover_interrupted_bulk_batches()
    if recovery["recovered_failed_batches"]:
        logger.warning(
            "Recovered interrupted bulk batches: %s",
            recovery["recovered_failed_batches"],
        )
    yield
    close_client()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="DRassist API",
        description=(
            "AI-assisted diabetic retinopathy screening API for rural/community healthcare. "
            + DISCLAIMER
        ),
        version="1.0.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(patients_router)
    app.include_router(screenings_router)
    app.include_router(bulk_screenings_router)
    app.include_router(meta_router)

    @app.get("/api/health")
    def health():
        mongo_ok = ping()
        loaded = model_loaded()
        retinal_validator_loaded = validator_loaded()
        status = "ok" if mongo_ok else "degraded"
        return {
            "status": status,
            "mongodb": mongo_ok,
            "model_loaded": loaded,
            "retinal_validator_loaded": retinal_validator_loaded,
            "model_path": str(settings.model_file),
            "message": DISCLAIMER,
        }

    return app


app = create_app()
