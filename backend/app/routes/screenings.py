from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from app.config import get_settings
from app.constants import (
    DISCLAIMER,
    STATUS_INVALID_IMAGE_REJECTED,
    STATUS_QUALITY_REJECTED,
)
from app.explainability.gradcam import generate_gradcam
from app.image_processing.quality import assess_image_quality
from app.image_processing.retinal_validation import (
    INVALID_IMAGE_MESSAGE,
    InvalidRetinalImage,
    RetinalValidationUnavailable,
    validate_retinal_image,
)
from app.ml.predictor import predict_grade
from app.reports.pdf_report import build_screening_pdf
from app.schemas.models import DoctorReviewIn
from app.services import store
from app.services.files import new_screening_dir, save_upload, validate_upload
from app.auth import role_required

logger = logging.getLogger("drassist")
router = APIRouter(prefix="/api/screenings", tags=["screenings"])

QUALITY_MESSAGE = (
    "Image quality is insufficient for reliable screening. "
    "Please upload or capture a clearer retinal image."
)


def _public_url(path: str | None, kind: str, screening_id: str) -> str | None:
    if not path or not Path(path).exists():
        return None
    if kind == "original":
        return f"/api/screenings/{screening_id}/image"
    return f"/api/screenings/{screening_id}/gradcam"


def serialize_screening(doc: dict) -> dict:
    sid = doc["screening_id"]
    return {
        **doc,
        "original_image_url": _public_url(doc.get("original_path"), "original", sid),
        "gradcam_image_url": _public_url(doc.get("gradcam_path"), "gradcam", sid),
        "disclaimer": DISCLAIMER,
        "gradcam_caption": (
            "Highlighted regions represent image areas that contributed to the model prediction."
        ),
    }


def _screening_or_404(screening_id: str) -> dict:
    doc = store.get_screening(screening_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Screening not found.")
    return doc


@router.post("/upload")
async def upload_screening(
    patient_id: str = Form(...),
    file: UploadFile = File(...),
    user: dict = Depends(role_required("healthcare_worker", "admin")),
):
    patient = store.get_patient(patient_id)
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found.")
    ext = validate_upload(file)
    folder = new_screening_dir()
    saved = await save_upload(file, folder, ext)
    record = store.create_screening_record(patient_id, str(saved), Path(file.filename or "image").name)
    # Keep original under screening_id folder for stable paths
    dest_dir = get_settings().upload_path / record["screening_id"]
    dest_dir.mkdir(parents=True, exist_ok=True)
    final_path = dest_dir / saved.name
    Path(saved).replace(final_path)
    try:
        folder.rmdir()
    except OSError:
        pass
    record = store.update_screening(record["screening_id"], {"original_path": str(final_path)})
    return serialize_screening(record)


@router.post("/{screening_id}/analyze")
def analyze_screening(
    screening_id: str,
    user: dict = Depends(role_required("healthcare_worker", "admin")),
):
    doc = _screening_or_404(screening_id)
    image_path = doc.get("original_path")
    if not image_path or not Path(image_path).exists():
        raise HTTPException(status_code=400, detail="Original image is missing.")

    try:
        validate_retinal_image(image_path)
    except InvalidRetinalImage as exc:
        updated = store.update_screening(
            screening_id,
            {
                "quality": None,
                "prediction": None,
                "status": STATUS_INVALID_IMAGE_REJECTED,
                "gradcam_path": None,
                "analyzed_at": datetime.now(timezone.utc),
                "message": INVALID_IMAGE_MESSAGE,
            },
        )
        payload = serialize_screening(updated)
        payload["message"] = INVALID_IMAGE_MESSAGE
        return payload
    except RetinalValidationUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    quality = assess_image_quality(image_path)
    if not quality["passed"]:
        updated = store.update_screening(
            screening_id,
            {
                "quality": quality,
                "status": STATUS_QUALITY_REJECTED,
                "prediction": None,
                "analyzed_at": datetime.now(timezone.utc),
                "message": QUALITY_MESSAGE,
            },
        )
        payload = serialize_screening(updated)
        payload["message"] = QUALITY_MESSAGE
        return payload

    try:
        prediction = predict_grade(image_path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Prediction failed")
        raise HTTPException(status_code=500, detail="Screening model failed to analyze this image.") from exc

    gradcam_path = get_settings().upload_path / screening_id / "gradcam.png"
    try:
        generate_gradcam(image_path, gradcam_path, class_index=prediction["predicted_grade"])
        cam = str(gradcam_path)
    except Exception:
        logger.exception("Grad-CAM failed")
        cam = None

    updated = store.update_screening(
        screening_id,
        {
            "quality": quality,
            "prediction": prediction,
            "status": prediction["status"],
            "gradcam_path": cam,
            "analyzed_at": datetime.now(timezone.utc),
            "message": None,
        },
    )
    return serialize_screening(updated)


@router.get("/{screening_id}")
def get_screening(
    screening_id: str,
    user: dict = Depends(role_required("healthcare_worker", "doctor", "admin")),
):
    return serialize_screening(_screening_or_404(screening_id))


@router.get("")
def list_screenings(
    user: dict = Depends(role_required("healthcare_worker", "doctor", "admin")),
):
    return [serialize_screening(doc) for doc in store.list_screenings(50)]


@router.get("/{screening_id}/image")
def get_original_image(
    screening_id: str,
    user: dict = Depends(role_required("healthcare_worker", "doctor", "admin")),
):
    doc = _screening_or_404(screening_id)
    path = doc.get("original_path")
    if not path or not Path(path).exists():
        raise HTTPException(status_code=404, detail="Image not found.")
    return FileResponse(path)


@router.get("/{screening_id}/gradcam")
def get_gradcam(
    screening_id: str,
    user: dict = Depends(role_required("healthcare_worker", "doctor", "admin")),
):
    doc = _screening_or_404(screening_id)
    path = doc.get("gradcam_path")
    if not path or not Path(path).exists():
        raise HTTPException(status_code=404, detail="Grad-CAM image is not available.")
    return FileResponse(path, media_type="image/png")


@router.post("/{screening_id}/doctor-review")
def doctor_review(
    screening_id: str,
    payload: DoctorReviewIn,
    user: dict = Depends(role_required("doctor", "admin")),
):
    doc = _screening_or_404(screening_id)
    if doc.get("status") == STATUS_INVALID_IMAGE_REJECTED:
        raise HTTPException(status_code=400, detail=INVALID_IMAGE_MESSAGE)
    if doc.get("status") == STATUS_QUALITY_REJECTED:
        raise HTTPException(status_code=400, detail="Cannot review a quality-rejected image.")
    review = store.save_doctor_review(screening_id, payload.model_dump())
    updated = store.get_screening(screening_id)
    return serialize_screening(updated) | {"doctor_review": review}


@router.get("/{screening_id}/report")
def screening_report(
    screening_id: str,
    user: dict = Depends(role_required("healthcare_worker", "doctor", "admin")),
):
    doc = _screening_or_404(screening_id)
    if doc.get("status") == STATUS_INVALID_IMAGE_REJECTED:
        raise HTTPException(status_code=400, detail=INVALID_IMAGE_MESSAGE)
    patient = store.get_patient(doc["patient_id"])
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found.")
    pdf_path = get_settings().report_path / f"{screening_id}.pdf"
    build_screening_pdf(doc, patient, pdf_path)
    return FileResponse(
        pdf_path,
        media_type="application/pdf",
        filename=f"DRassist-{screening_id}.pdf",
    )
