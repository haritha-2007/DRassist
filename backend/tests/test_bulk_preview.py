import io
import os
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
os.environ["MONGODB_URI"] = "mongomock://localhost"
os.environ["MONGODB_DATABASE"] = "drassist_bulk_test"
os.environ["UPLOAD_DIR"] = str(ROOT / "bulk_uploads_test")
os.environ["REPORT_DIR"] = str(ROOT / "bulk_reports_test")
os.environ["BULK_PREVIEW_DIR"] = str(ROOT / "bulk_preview_test")
os.environ["SEED_DEMO_USERS"] = "true"

from app.config import get_settings

get_settings.cache_clear()

from app.main import app
from app.services import store
from app.database import get_db
from app.services.bulk_cleanup import cleanup_expired_bulk_previews


@pytest.fixture()
def client():
    with TestClient(app) as c:
        login = c.post(
            "/api/auth/login",
            json={"healthcare_worker_id": "worker", "password": "worker123"},
        )
        assert login.status_code == 200
        c.headers.update({"Authorization": f"Bearer {login.json()['token']}"})
        yield c


def _png_bytes(color=(60, 120, 180), size=(300, 300)):
    output = io.BytesIO()
    Image.new("RGB", size, color).save(output, format="PNG")
    return output.getvalue()


def _bulk_pdf(pages):
    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4)
    for page in pages:
        patient_ids = page.get("patient_ids")
        if patient_ids:
            y_text = 760
            for patient_id in patient_ids:
                pdf.drawString(72, y_text, f"Patient ID: {patient_id}")
                y_text -= 20
        elif page.get("patient_id") is not None:
            pdf.drawString(72, 760, f"Patient ID: {page['patient_id']}")
        images = page.get("images", [])
        y = 620
        for image_bytes in images:
            pdf.drawImage(
                ImageReader(io.BytesIO(image_bytes)),
                72,
                y,
                width=240,
                height=240,
                preserveAspectRatio=True,
                mask="auto",
            )
            y -= 260
        pdf.showPage()
    pdf.save()
    return output.getvalue()


def _create_patient(client, name):
    response = client.post(
        "/api/patients",
        json={"name": name, "age": 55, "gender": "female"},
    )
    assert response.status_code == 200
    return response.json()


def test_valid_two_patient_pdf_preview(client):
    patient_a = _create_patient(client, "Bulk Patient A")
    patient_b = _create_patient(client, "Bulk Patient B")
    pdf_bytes = _bulk_pdf(
        [
            {"patient_id": patient_a["patient_id"], "images": [_png_bytes((220, 40, 40))]},
            {"patient_id": patient_b["patient_id"], "images": [_png_bytes((40, 180, 220))]},
        ]
    )

    before = len(store.list_screenings(100))
    response = client.post(
        "/api/bulk/preview",
        files={"file": ("two_patients.pdf", pdf_bytes, "application/pdf")},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["page_count"] == 2
    assert len(body["entries"]) == 2

    first, second = body["entries"]
    assert first["page_number"] == 1
    assert first["patient_id"] == patient_a["patient_id"]
    assert first["patient_name"] == "Bulk Patient A"
    assert first["mapping_status"] == "READY"
    assert first["validation_status"] == "READY_FOR_REVIEW"
    assert second["page_number"] == 2
    assert second["patient_id"] == patient_b["patient_id"]
    assert second["patient_name"] == "Bulk Patient B"
    assert second["mapping_status"] == "READY"
    assert second["validation_status"] == "READY_FOR_REVIEW"
    assert "preview_image_path" not in first
    assert "preview_image_path" not in second
    assert "text" not in first
    assert "text" not in second
    assert len(store.list_screenings(100)) == before

    preview_a = client.get(
        f"/api/bulk/{body['batch_id']}/preview-image/1"
    )
    preview_b = client.get(
        f"/api/bulk/{body['batch_id']}/preview-image/2"
    )
    assert preview_a.status_code == 200
    assert preview_b.status_code == 200
    assert preview_a.content != preview_b.content

    status = client.get(f"/api/bulk/{body['batch_id']}")
    assert status.status_code == 200
    assert status.json()["status"] == "PREVIEW_READY"


def test_unknown_duplicate_missing_id_and_missing_image(client):
    patient = _create_patient(client, "Preview Only Patient")
    duplicate_pdf = _bulk_pdf(
        [
            {"patient_id": patient["patient_id"], "images": [_png_bytes()]},
            {"patient_id": patient["patient_id"], "images": [_png_bytes((80, 80, 180))]},
        ]
    )
    duplicate = client.post(
        "/api/bulk/preview",
        files={"file": ("duplicate.pdf", duplicate_pdf, "application/pdf")},
    )
    assert duplicate.status_code == 200
    assert all(
        entry["mapping_status"] == "DUPLICATE_PATIENT_ID"
        for entry in duplicate.json()["entries"]
    )

    unknown_pdf = _bulk_pdf(
        [{"patient_id": "deadbeefcafe", "images": [_png_bytes()]}]
    )
    unknown = client.post(
        "/api/bulk/preview",
        files={"file": ("unknown.pdf", unknown_pdf, "application/pdf")},
    )
    assert unknown.status_code == 200
    assert unknown.json()["entries"][0]["mapping_status"] == "UNKNOWN_PATIENT_ID"

    missing_id_pdf = _bulk_pdf([{"patient_id": None, "images": [_png_bytes()] }])
    missing_id = client.post(
        "/api/bulk/preview",
        files={"file": ("missing_id.pdf", missing_id_pdf, "application/pdf")},
    )
    assert missing_id.status_code == 200
    assert missing_id.json()["entries"][0]["mapping_status"] == "MISSING_PATIENT_ID"

    missing_image_pdf = _bulk_pdf(
        [{"patient_id": patient["patient_id"], "images": []}]
    )
    missing_image = client.post(
        "/api/bulk/preview",
        files={"file": ("missing_image.pdf", missing_image_pdf, "application/pdf")},
    )
    assert missing_image.status_code == 200
    assert missing_image.json()["entries"][0]["image_status"] == "MISSING_RETINAL_IMAGE"
    assert missing_image.json()["entries"][0]["validation_status"] == "MISSING_RETINAL_IMAGE"


def test_multiple_patient_ids_are_ambiguous(client):
    patient_a = _create_patient(client, "Ambiguous Patient A")
    patient_b = _create_patient(client, "Ambiguous Patient B")
    ambiguous_pdf = _bulk_pdf(
        [
            {
                "patient_ids": [patient_a["patient_id"], patient_b["patient_id"]],
                "images": [_png_bytes()],
            }
        ]
    )
    ambiguous = client.post(
        "/api/bulk/preview",
        files={"file": ("ambiguous.pdf", ambiguous_pdf, "application/pdf")},
    )
    assert ambiguous.status_code == 200
    entry = ambiguous.json()["entries"][0]
    assert entry["patient_id"] is None
    assert entry["mapping_status"] == "AMBIGUOUS_PATIENT_ID"
    assert entry["validation_status"] == "AMBIGUOUS_PATIENT_ID"
    assert "preview_image_path" not in entry
    assert "text" not in entry


def test_multiple_images_and_invalid_pdf(client):
    patient = _create_patient(client, "Multiple Image Patient")
    multiple_pdf = _bulk_pdf(
        [
            {
                "patient_id": patient["patient_id"],
                "images": [_png_bytes(), _png_bytes((250, 120, 50))],
            }
        ]
    )
    multiple = client.post(
        "/api/bulk/preview",
        files={"file": ("multiple.pdf", multiple_pdf, "application/pdf")},
    )
    assert multiple.status_code == 200
    entry = multiple.json()["entries"][0]
    assert entry["image_status"] == "MULTIPLE_IMAGES"
    assert entry["validation_status"] == "MULTIPLE_IMAGES"

    invalid = client.post(
        "/api/bulk/preview",
        files={"file": ("invalid.pdf", b"not-a-pdf", "application/pdf")},
    )
    assert invalid.status_code == 400


def test_confirm_valid_two_patient_batch_is_idempotent(client, monkeypatch):
    import app.routes.bulk_screenings as bulk_route

    patient_a = _create_patient(client, "Confirm Patient A")
    patient_b = _create_patient(client, "Confirm Patient B")
    pdf_bytes = _bulk_pdf(
        [
            {"patient_id": patient_a["patient_id"], "images": [_png_bytes()]},
            {"patient_id": patient_b["patient_id"], "images": [_png_bytes((50, 100, 200))]},
        ]
    )
    preview = client.post(
        "/api/bulk/preview",
        files={"file": ("confirm_two.pdf", pdf_bytes, "application/pdf")},
    )
    assert preview.status_code == 200
    batch_id = preview.json()["batch_id"]

    calls = []

    def fake_process(screening_id, image_path):
        calls.append(screening_id)
        return store.update_screening(
            screening_id,
            {
                "quality": {"valid": True, "passed": True, "score": 0.8},
                "prediction": {
                    "predicted_grade": 1,
                    "grade_name": "Mild NPDR",
                    "confidence": 0.9,
                    "class_probabilities": {
                        "0": 0.02,
                        "1": 0.9,
                        "2": 0.03,
                        "3": 0.03,
                        "4": 0.02,
                    },
                    "status": "AI_SCREENING_RESULT",
                },
                "status": "AI_SCREENING_RESULT",
                "gradcam_path": None,
                "message": None,
            },
        )

    monkeypatch.setattr(bulk_route, "process_screening", fake_process)

    first = client.post(f"/api/bulk/{batch_id}/confirm")
    assert first.status_code == 200
    assert first.json()["status"] == "COMPLETED"
    assert first.json()["summary"]["successfully_screened"] == 2
    assert len(calls) == 2

    second = client.post(f"/api/bulk/{batch_id}/confirm")
    assert second.status_code == 200
    assert second.json()["status"] == "COMPLETED"
    assert all(
        "preview_image_url" not in entry
        for entry in second.json()["entries"]
    )
    assert len(calls) == 2

    for entry in first.json()["entries"]:
        assert entry["patient_id"] in {patient_a["patient_id"], patient_b["patient_id"]}
        assert entry["screening_id"]
        assert entry["report_url"]
        screening_id = entry["screening_id"]
        screening = store.get_screening(screening_id)
        assert screening["patient_id"] == entry["patient_id"]
        report = client.get(f"/api/screenings/{screening_id}/report")
        assert report.status_code == 200
        assert report.headers["content-type"].startswith("application/pdf")


def test_confirm_skips_unknown_and_duplicate_ids(client, monkeypatch):
    import app.routes.bulk_screenings as bulk_route

    patient = _create_patient(client, "Skipped Patient")
    pdf_bytes = _bulk_pdf(
        [
            {"patient_id": "deadbeefcafe", "images": [_png_bytes()]},
            {"patient_id": patient["patient_id"], "images": [_png_bytes()]},
            {"patient_id": patient["patient_id"], "images": [_png_bytes((10, 20, 30))]},
        ]
    )
    preview = client.post(
        "/api/bulk/preview",
        files={"file": ("skipped.pdf", pdf_bytes, "application/pdf")},
    )
    batch_id = preview.json()["batch_id"]

    calls = []
    monkeypatch.setattr(
        bulk_route,
        "process_screening",
        lambda screening_id, image_path: calls.append(screening_id),
    )

    confirmed = client.post(f"/api/bulk/{batch_id}/confirm")
    assert confirmed.status_code == 200
    assert confirmed.json()["summary"]["unknown_patient_ids"] == 1
    assert confirmed.json()["summary"]["duplicate_patient_ids"] == 2
    assert confirmed.json()["summary"]["successfully_screened"] == 0
    assert calls == []


def test_confirm_continues_after_patient_processing_failure(client, monkeypatch):
    import app.routes.bulk_screenings as bulk_route

    patient_a = _create_patient(client, "Failure Patient")
    patient_b = _create_patient(client, "Success Patient")
    pdf_bytes = _bulk_pdf(
        [
            {"patient_id": patient_a["patient_id"], "images": [_png_bytes()]},
            {"patient_id": patient_b["patient_id"], "images": [_png_bytes((20, 80, 160))]},
        ]
    )
    preview = client.post(
        "/api/bulk/preview",
        files={"file": ("one_failure.pdf", pdf_bytes, "application/pdf")},
    )
    batch_id = preview.json()["batch_id"]

    def fake_process(screening_id, image_path):
        screening = store.get_screening(screening_id)
        if screening["patient_id"] == patient_a["patient_id"]:
            raise RuntimeError("Patient-specific processing failure")
        return store.update_screening(
            screening_id,
            {
                "quality": {"valid": True, "passed": True, "score": 0.8},
                "prediction": {
                    "predicted_grade": 0,
                    "grade_name": "No DR",
                    "confidence": 0.95,
                    "class_probabilities": {
                        "0": 0.95,
                        "1": 0.02,
                        "2": 0.01,
                        "3": 0.01,
                        "4": 0.01,
                    },
                    "status": "AI_SCREENING_RESULT",
                },
                "status": "AI_SCREENING_RESULT",
                "gradcam_path": None,
                "message": None,
            },
        )

    monkeypatch.setattr(bulk_route, "process_screening", fake_process)
    confirmed = client.post(f"/api/bulk/{batch_id}/confirm")
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "COMPLETED_WITH_ERRORS"
    assert confirmed.json()["summary"]["successfully_screened"] == 1
    assert confirmed.json()["summary"]["processing_errors"] == 1
    statuses = {
        entry["processing_status"]
        for entry in confirmed.json()["entries"]
    }
    assert "PROCESSING_ERROR" in statuses
    assert "AI_SCREENING_RESULT" in statuses


def test_confirm_invalid_and_quality_rejected_images(client, monkeypatch):
    import app.routes.bulk_screenings as bulk_route

    patient_a = _create_patient(client, "Invalid Retinal Patient")
    patient_b = _create_patient(client, "Poor Quality Patient")
    pdf_bytes = _bulk_pdf(
        [
            {"patient_id": patient_a["patient_id"], "images": [_png_bytes()]},
            {"patient_id": patient_b["patient_id"], "images": [_png_bytes((100, 100, 100))]},
        ]
    )
    preview = client.post(
        "/api/bulk/preview",
        files={"file": ("validation_failures.pdf", pdf_bytes, "application/pdf")},
    )
    batch_id = preview.json()["batch_id"]

    def fake_process(screening_id, image_path):
        screening = store.get_screening(screening_id)
        if screening["patient_id"] == patient_a["patient_id"]:
            return store.update_screening(
                screening_id,
                {
                    "quality": None,
                    "prediction": None,
                    "status": "INVALID_IMAGE_REJECTED",
                    "gradcam_path": None,
                    "message": "Invalid Image!",
                },
            )
        return store.update_screening(
            screening_id,
            {
                "quality": {"valid": True, "passed": False, "score": 0.2},
                "prediction": None,
                "status": "QUALITY_REJECTED",
                "gradcam_path": None,
                "message": "Poor-quality image",
            },
        )

    monkeypatch.setattr(bulk_route, "process_screening", fake_process)
    confirmed = client.post(f"/api/bulk/{batch_id}/confirm")
    assert confirmed.status_code == 200
    assert confirmed.json()["summary"]["invalid_retinal_images"] == 1
    assert confirmed.json()["summary"]["poor_quality_images"] == 1
    assert confirmed.json()["summary"]["successfully_screened"] == 0


def test_expired_preview_cleanup_and_active_processing_is_preserved():
    db = get_db()
    root = get_settings().bulk_preview_path
    root.mkdir(parents=True, exist_ok=True)

    expired_id = "a" * 32
    active_id = "b" * 32
    expired_dir = root / expired_id
    active_dir = root / active_id
    expired_dir.mkdir(parents=True, exist_ok=True)
    active_dir.mkdir(parents=True, exist_ok=True)

    db.bulk_batches.insert_many(
        [
            {
                "batch_id": expired_id,
                "status": "PREVIEW_READY",
                "updated_at": datetime.now(timezone.utc) - timedelta(hours=48),
                "entries": [{"page_number": 1}],
            },
            {
                "batch_id": active_id,
                "status": "PROCESSING",
                "updated_at": datetime.now(timezone.utc),
                "entries": [{"page_number": 1}],
            },
        ]
    )

    result = cleanup_expired_bulk_previews()
    assert expired_id in result["expired_previews"]
    assert not expired_dir.exists()
    assert active_dir.exists()
    assert db.bulk_batches.find_one({"batch_id": expired_id})["status"] == "EXPIRED"
    assert db.bulk_batches.find_one({"batch_id": active_id})["status"] == "PROCESSING"


def test_bulk_preview_and_confirm_reject_unowned_worker(client):
    patient = _create_patient(client, "Owned Batch Patient")
    pdf_bytes = _bulk_pdf(
        [{"patient_id": patient["patient_id"], "images": [_png_bytes()]}]
    )
    preview = client.post(
        "/api/bulk/preview",
        files={"file": ("owned.pdf", pdf_bytes, "application/pdf")},
    )
    assert preview.status_code == 200
    batch_id = preview.json()["batch_id"]

    db = get_db()
    salt = "different-worker-salt"
    db.users.insert_one(
        {
            "username": "worker2",
            "role": "healthcare_worker",
            "display_name": "Different Worker",
            "status": "active",
            "salt": salt,
            "password_hash": store._hash_password("strongpass123", salt),
        }
    )
    login = client.post(
        "/api/auth/login",
        json={"healthcare_worker_id": "worker2", "password": "strongpass123"},
    )
    assert login.status_code == 200
    client.headers.update(
        {"Authorization": f"Bearer {login.json()['token']}"}
    )

    status_response = client.get(f"/api/bulk/{batch_id}")
    confirm_response = client.post(f"/api/bulk/{batch_id}/confirm")
    assert status_response.status_code == 403
    assert confirm_response.status_code == 403
