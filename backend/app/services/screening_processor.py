from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from app.constants import (
    DISCLAIMER,
    STATUS_INVALID_IMAGE_REJECTED,
    STATUS_QUALITY_REJECTED,
)
from app.config import get_settings
from app.explainability.gradcam import generate_gradcam
from app.image_processing.quality import assess_image_quality
from app.image_processing.retinal_validation import (
    validate_retinal_image,
)
from app.ml.predictor import predict_grade
from app.reports.pdf_report import build_screening_pdf
from app.services import store


QUALITY_MESSAGE = (
    "Image quality is insufficient for reliable screening. "
    "Please upload or capture a clearer retinal image."
)


def process_screening(
    screening_id: str,
    image_path: str | Path,
    retinal_validator=None,
) -> dict:
    """Run the exact existing retinal, quality, DR and Grad-CAM pipeline."""
    image_path = str(image_path)
    validator = retinal_validator or validate_retinal_image
    try:
        validator(image_path)
    except Exception as exc:
        from app.image_processing.retinal_validation import (
            InvalidRetinalImage,
        )
        if isinstance(exc, InvalidRetinalImage):
            updated = store.update_screening(
                screening_id,
                {
                    "quality": None,
                    "prediction": None,
                    "status": STATUS_INVALID_IMAGE_REJECTED,
                    "gradcam_path": None,
                    "analyzed_at": datetime.now(timezone.utc),
                    "message": str(exc),
                },
            )
            return updated
        raise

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
        return updated

    prediction = predict_grade(image_path)

    gradcam_path = get_settings().upload_path / screening_id / "gradcam.png"
    try:
        generate_gradcam(image_path, gradcam_path, class_index=prediction["predicted_grade"])
        cam = str(gradcam_path)
    except Exception:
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
    return updated


def generate_success_report(screening: dict, patient: dict) -> Path:
    if not screening or not screening.get("prediction"):
        raise ValueError("Individual PDF report is available only after prediction.")
    if screening.get("status") in {
        STATUS_INVALID_IMAGE_REJECTED,
        STATUS_QUALITY_REJECTED,
    }:
        raise ValueError("Failed screenings do not receive PDF reports.")
    pdf_path = get_settings().report_path / f"{screening['screening_id']}.pdf"
    return build_screening_pdf(screening, patient, pdf_path)
