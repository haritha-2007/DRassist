from __future__ import annotations

import hashlib
import shutil
import logging
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from app.auth import role_required
from app.config import get_settings
from app.services import store
from app.services.bulk_pdf import BulkPdfError, preview_bulk_pdf
from app.services.bulk_cleanup import cleanup_expired_bulk_previews
from app.services.screening_processor import (
    generate_success_report,
    process_screening,
)

logger = logging.getLogger("drassist")

router = APIRouter(prefix="/api/bulk", tags=["bulk-screenings"])


def _public_entry(entry: dict) -> dict:
    public = dict(entry)
    public.pop("text", None)
    public.pop("preview_image_path", None)
    return public


def _authorize_batch(batch: dict, user: dict) -> None:
    if user["role"] == "admin" or user["role"] == "doctor":
        return
    if batch.get("owner_username") != user["username"]:
        raise HTTPException(status_code=403, detail="Not authorized for this bulk batch.")


def _batch_summary(batch: dict) -> dict:
    entries = batch.get("entries") or []
    summary = {
        "total_pages": batch.get("page_count", 0),
        "successfully_screened": 0,
        "invalid_retinal_images": 0,
        "poor_quality_images": 0,
        "unknown_patient_ids": 0,
        "duplicate_patient_ids": 0,
        "processing_errors": 0,
        "pending": 0,
    }
    for entry in entries:
        status = entry.get("processing_status") or entry.get("mapping_status")
        if status == "AI_SCREENING_RESULT" or status == "REQUIRES_DOCTOR_REVIEW" or status == "REVIEWED":
            summary["successfully_screened"] += 1
        elif status == "INVALID_IMAGE_REJECTED":
            summary["invalid_retinal_images"] += 1
        elif status == "QUALITY_REJECTED":
            summary["poor_quality_images"] += 1
        elif status == "UNKNOWN_PATIENT_ID":
            summary["unknown_patient_ids"] += 1
        elif status == "DUPLICATE_PATIENT_ID":
            summary["duplicate_patient_ids"] += 1
        elif status == "PROCESSING_ERROR":
            summary["processing_errors"] += 1
        elif status in {
            "PENDING",
            "MISSING_PATIENT_ID",
            "AMBIGUOUS_PATIENT_ID",
            "MISSING_RETINAL_IMAGE",
            "MULTIPLE_IMAGES",
            "IMAGE_TOO_SMALL",
            "UNREADABLE_IMAGE",
            "IMAGE_EXTRACTION_ERROR",
        }:
            summary["pending"] += 1
    return summary


def _validate_pdf_upload(file: UploadFile) -> bytes:
    filename = Path(file.filename or "").name
    if not filename or Path(filename).suffix.lower() != ".pdf":
        raise HTTPException(status_code=400, detail="Upload a valid PDF file.")
    if file.content_type not in (None, "application/pdf", "application/octet-stream"):
        raise HTTPException(status_code=400, detail="Upload a valid PDF file.")
    return b""


@router.post("/preview")
async def preview_bulk(
    file: UploadFile = File(...),
    user: dict = Depends(role_required("healthcare_worker", "doctor", "admin")),
):
    cleanup_expired_bulk_previews()
    _validate_pdf_upload(file)
    settings = get_settings()
    max_bytes = settings.bulk_pdf_max_mb * 1024 * 1024
    pdf_bytes = await file.read(max_bytes + 1)
    if len(pdf_bytes) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Bulk PDF exceeds {settings.bulk_pdf_max_mb} MB.",
        )
    if not pdf_bytes:
        raise HTTPException(status_code=400, detail="Empty PDF.")
    if not pdf_bytes.startswith(b"%PDF-"):
        raise HTTPException(status_code=400, detail="Invalid PDF file.")

    batch_id = uuid4().hex
    batch_dir = settings.bulk_preview_path / batch_id
    batch_dir.mkdir(parents=True, exist_ok=False)
    pdf_path = batch_dir / "source.pdf"
    pdf_path.write_bytes(pdf_bytes)

    try:
        preview = preview_bulk_pdf(pdf_path, batch_dir)
    except BulkPdfError as exc:
        shutil.rmtree(batch_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        shutil.rmtree(batch_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail="Unable to process PDF.") from exc

    if preview["page_count"] == 0:
        shutil.rmtree(batch_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail="PDF has no pages.")
    if preview["page_count"] > settings.bulk_pdf_max_pages:
        shutil.rmtree(batch_dir, ignore_errors=True)
        raise HTTPException(
            status_code=400,
            detail=f"PDF exceeds the {settings.bulk_pdf_max_pages}-page limit.",
        )

    id_counts: dict[str, int] = {}
    for entry in preview["entries"]:
        patient_id = entry["patient_id"]
        if patient_id:
            id_counts[patient_id] = id_counts.get(patient_id, 0) + 1

    for entry in preview["entries"]:
        patient_id = entry["patient_id"]
        patient = store.get_patient(patient_id) if patient_id else None
        entry["patient_name"] = patient.get("name") if patient else None

        if entry["id_status"] == "MISSING_PATIENT_ID":
            entry["mapping_status"] = "MISSING_PATIENT_ID"
        elif entry["id_status"] == "AMBIGUOUS_PATIENT_ID":
            entry["mapping_status"] = "AMBIGUOUS_PATIENT_ID"
        elif patient_id and id_counts.get(patient_id, 0) > 1:
            entry["mapping_status"] = "DUPLICATE_PATIENT_ID"
        elif not patient:
            entry["mapping_status"] = "UNKNOWN_PATIENT_ID"
        else:
            entry["mapping_status"] = "READY"

        if entry["image_status"] != "ONE_IMAGE_FOUND":
            entry["validation_status"] = entry["image_status"]
        elif entry["mapping_status"] != "READY":
            entry["validation_status"] = entry["mapping_status"]
        else:
            entry["validation_status"] = "READY_FOR_REVIEW"

        if entry["preview_image_path"]:
            entry["preview_image_url"] = (
                f"/api/bulk/{batch_id}/preview-image/{entry['page_number']}"
            )

    source_hash = hashlib.sha256(pdf_bytes).hexdigest()
    batch = store.create_bulk_batch(
        batch_id=batch_id,
        source_filename=Path(file.filename or "bulk.pdf").name,
        source_sha256=source_hash,
        page_count=preview["page_count"],
        entries=preview["entries"],
        status="PREVIEW_READY",
        owner_username=user["username"],
    )
    return {
        "batch_id": batch_id,
        "source_filename": batch["source_filename"],
        "page_count": preview["page_count"],
        "status": "PREVIEW_READY",
        "entries": [_public_entry(entry) for entry in preview["entries"]],
    }


@router.get("/{batch_id}")
def get_bulk_preview(
    batch_id: str,
    user: dict = Depends(role_required("healthcare_worker", "doctor", "admin")),
):
    cleanup_expired_bulk_previews()
    batch = store.get_bulk_batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Bulk batch not found.")
    _authorize_batch(batch, user)
    if batch["status"] == "EXPIRED":
        raise HTTPException(status_code=410, detail="Bulk preview has expired.")
    return {
        "batch_id": batch["batch_id"],
        "source_filename": batch["source_filename"],
        "page_count": batch["page_count"],
        "status": batch["status"],
        "entries": [_public_entry(entry) for entry in batch["entries"]],
        "summary": batch.get("summary") or _batch_summary(batch),
    }


@router.post("/{batch_id}/confirm")
def confirm_bulk(
    batch_id: str,
    user: dict = Depends(role_required("healthcare_worker", "doctor", "admin")),
):
    cleanup_expired_bulk_previews()
    batch = store.get_bulk_batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Bulk batch not found.")
    _authorize_batch(batch, user)
    if batch["status"] == "EXPIRED":
        raise HTTPException(status_code=410, detail="Bulk preview has expired.")

    if batch["status"] in {"COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED"}:
        return {
            "batch_id": batch["batch_id"],
            "source_filename": batch["source_filename"],
            "page_count": batch["page_count"],
            "status": batch["status"],
            "entries": [_public_entry(entry) for entry in batch["entries"]],
            "summary": batch.get("summary") or _batch_summary(batch),
        }
    if batch["status"] == "PROCESSING":
        return {
            "batch_id": batch["batch_id"],
            "source_filename": batch["source_filename"],
            "page_count": batch["page_count"],
            "status": batch["status"],
            "entries": [_public_entry(entry) for entry in batch["entries"]],
            "summary": batch.get("summary") or _batch_summary(batch),
        }

    claimed, claimed_batch = store.claim_bulk_batch(batch_id)
    if not claimed or not claimed_batch:
        batch = store.get_bulk_batch(batch_id)
        return {
            "batch_id": batch["batch_id"],
            "source_filename": batch["source_filename"],
            "page_count": batch["page_count"],
            "status": batch["status"],
            "entries": [_public_entry(entry) for entry in batch["entries"]],
            "summary": batch.get("summary") or _batch_summary(batch),
        }

    batch = claimed_batch
    entries = [dict(entry) for entry in batch["entries"]]
    fatal_processing_errors = 0

    for entry in entries:
        mapping_status = entry.get("mapping_status")
        if mapping_status != "READY":
            entry["processing_status"] = mapping_status
            entry["screening_id"] = None
            entry["prediction"] = None
            entry["confidence"] = None
            entry["report_url"] = None
            continue

        preview_path = entry.get("preview_image_path")
        if not preview_path or not Path(preview_path).exists():
            entry["processing_status"] = "PROCESSING_ERROR"
            entry["screening_id"] = None
            entry["prediction"] = None
            entry["confidence"] = None
            entry["report_url"] = None
            entry["message"] = "Extracted image is unavailable."
            fatal_processing_errors += 1
            continue

        patient_id = entry["patient_id"]
        patient = store.get_patient(patient_id)
        if not patient:
            entry["processing_status"] = "UNKNOWN_PATIENT_ID"
            entry["screening_id"] = None
            entry["prediction"] = None
            entry["confidence"] = None
            entry["report_url"] = None
            continue

        try:
            settings = get_settings()
            folder = settings.upload_path / "bulk-" / batch_id
            folder.mkdir(parents=True, exist_ok=True)
            screening_record = store.create_screening_record(
                patient_id,
                str(folder / f"page-{entry['page_number']}.png"),
                f"bulk-page-{entry['page_number']}.png",
            )
            screening_id = screening_record["screening_id"]
            final_dir = settings.upload_path / screening_id
            final_dir.mkdir(parents=True, exist_ok=True)
            final_path = final_dir / "original.png"
            shutil.copy2(preview_path, final_path)
            screening_record = store.update_screening(
                screening_id,
                {"original_path": str(final_path)},
            )

            screening = process_screening(screening_id, final_path)
            prediction = screening.get("prediction")
            entry["screening_id"] = screening_id
            entry["processing_status"] = screening["status"]
            entry["prediction"] = (
                prediction.get("predicted_grade") if prediction else None
            )
            entry["confidence"] = prediction.get("confidence") if prediction else None
            entry["doctor_review_status"] = screening.get("doctor_review_status")
            entry["message"] = screening.get("message")

            if prediction and screening["status"] not in {
                "INVALID_IMAGE_REJECTED",
                "QUALITY_REJECTED",
                "PROCESSING_ERROR",
            }:
                try:
                    generate_success_report(screening, patient)
                    entry["report_url"] = f"/api/screenings/{screening_id}/report"
                except Exception as exc:
                    logger.exception(
                        "Bulk report generation failed for patient %s",
                        patient_id,
                    )
                    fatal_processing_errors += 1
                    entry["processing_status"] = "PROCESSING_ERROR"
                    entry["report_url"] = None
                    entry["message"] = f"Report generation failed: {type(exc).__name__}"
                    store.update_screening(
                        screening_id,
                        {
                            "status": "PROCESSING_ERROR",
                            "message": entry["message"],
                        },
                    )
            else:
                entry["report_url"] = None
        except Exception as exc:
            fatal_processing_errors += 1
            logger.exception(
                "Bulk screening failed for patient %s",
                patient_id,
            )
            entry["processing_status"] = "PROCESSING_ERROR"
            entry["screening_id"] = locals().get("screening_id")
            entry["prediction"] = None
            entry["confidence"] = None
            entry["report_url"] = None
            entry["message"] = f"Processing failed: {type(exc).__name__}: {exc}"
            screening_id = locals().get("screening_id")
            if screening_id:
                store.update_screening(
                    screening_id,
                    {
                        "status": "PROCESSING_ERROR",
                        "prediction": None,
                        "gradcam_path": None,
                        "message": entry["message"],
                        "analyzed_at": datetime.now(timezone.utc),
                    },
                )

    summary = _batch_summary(
        {"page_count": batch["page_count"], "entries": entries}
    )
    has_errors = (
        fatal_processing_errors > 0
        or summary["invalid_retinal_images"] > 0
        or summary["poor_quality_images"] > 0
        or summary["unknown_patient_ids"] > 0
        or summary["duplicate_patient_ids"] > 0
        or summary["pending"] > 0
    )
    final_status = "COMPLETED_WITH_ERRORS" if has_errors else "COMPLETED"
    for entry in entries:
        entry.pop("preview_image_path", None)
        entry.pop("text", None)
        entry.pop("preview_image_url", None)
    updated = store.update_bulk_batch(
        batch_id,
        {
            "status": final_status,
            "entries": entries,
            "summary": summary,
        },
    )

    batch_dir = get_settings().bulk_preview_path / batch_id
    shutil.rmtree(batch_dir, ignore_errors=True)

    return {
        "batch_id": updated["batch_id"],
        "source_filename": updated["source_filename"],
        "page_count": updated["page_count"],
        "status": updated["status"],
        "entries": [_public_entry(entry) for entry in updated["entries"]],
        "summary": updated["summary"],
    }


@router.get("/{batch_id}/preview-image/{page_number}")
def get_bulk_preview_image(
    batch_id: str,
    page_number: int,
    user: dict = Depends(role_required("healthcare_worker", "doctor", "admin")),
):
    cleanup_expired_bulk_previews()
    batch = store.get_bulk_batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Bulk batch not found.")
    _authorize_batch(batch, user)
    if batch["status"] == "EXPIRED":
        raise HTTPException(status_code=410, detail="Bulk preview has expired.")
    if page_number < 1 or page_number > batch["page_count"]:
        raise HTTPException(status_code=404, detail="Preview page not found.")
    entry = next(
        (
            item
            for item in batch["entries"]
            if item["page_number"] == page_number
        ),
        None,
    )
    if not entry or not entry.get("preview_image_path"):
        raise HTTPException(status_code=404, detail="Preview image not found.")
    path = Path(entry["preview_image_path"])
    if not path.exists():
        raise HTTPException(status_code=404, detail="Preview image not found.")
    return FileResponse(path, media_type="image/png")
