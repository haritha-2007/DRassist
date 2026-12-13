import io
import os
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
os.environ["MONGODB_URI"] = "mongomock://localhost"
os.environ["MONGODB_DATABASE"] = "drassist_test"
os.environ["UPLOAD_DIR"] = str(ROOT / "uploads_test")
os.environ["REPORT_DIR"] = str(ROOT / "generated_reports_test")
os.environ["SEED_DEMO_USERS"] = "true"

from app.config import get_settings

get_settings.cache_clear()

from app.database import get_db
from app.main import app
from app.ml import predictor as predictor_mod
from app.services import store
from app.constants import (
    STATUS_AI_SCREENING,
    STATUS_INVALID_IMAGE_REJECTED,
)


@pytest.fixture(scope="session", autouse=True)
def _reset_db_dirs():
    get_settings().upload_path.mkdir(parents=True, exist_ok=True)
    get_settings().report_path.mkdir(parents=True, exist_ok=True)
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        login = c.post("/api/auth/login", json={"healthcare_worker_id": "worker", "password": "worker123"})
        assert login.status_code == 200
        c.headers.update({"Authorization": f"Bearer {login.json()['token']}"})
        yield c


def _gray_image_bytes(size=300):
    buf = io.BytesIO()
    Image.new("RGB", (size, size), (128, 128, 128)).save(buf, format="PNG")
    return buf.getvalue()


def _dataset_sample() -> Path | None:
    train0 = ROOT / "dataset" / "train" / "0"
    if not train0.is_dir():
        return None
    for p in train0.iterdir():
        if p.suffix.lower() in {".jpg", ".jpeg", ".png"}:
            return p
    return None


def test_health(client):
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert "status" in body
    assert "mongodb" in body
    assert "model_loaded" in body


def test_location_registration_and_login(client):
    states = client.get("/api/locations/states")
    assert states.status_code == 200
    assert len(states.json()) == 36
    state_by_name = {item["name"]: item for item in states.json()}
    assert {
        "Andhra Pradesh",
        "Karnataka",
        "Kerala",
        "Maharashtra",
        "Telangana",
        "Dadra and Nagar Haveli and Daman and Diu",
        "Lakshadweep",
    }.issubset(state_by_name)
    assert len(client.get(f"/api/locations/districts/{state_by_name['Andhra Pradesh']['state_id']}").json()) == 28
    assert len(client.get(f"/api/locations/districts/{state_by_name['Maharashtra']['state_id']}").json()) == 36
    state = state_by_name["Karnataka"]

    districts = client.get(f"/api/locations/districts/{state['state_id']}")
    assert districts.status_code == 200
    district_by_name = {item["name"]: item for item in districts.json()}
    assert len(districts.json()) == 31
    assert {"Bengaluru Urban", "Bengaluru South", "Vijayanagara", "Belagavi"}.issubset(district_by_name)
    district = district_by_name["Bengaluru Urban"]

    taluks = client.get(f"/api/locations/taluks/{district['district_id']}")
    assert taluks.status_code == 200
    assert {item["name"] for item in taluks.json()} == {
        "Anekal",
        "Bengaluru East",
        "Bengaluru North",
        "Bengaluru South",
        "Yelahanka",
    }

    mysuru = district_by_name["Mysuru"]
    mysuru_taluks = client.get(f"/api/locations/taluks/{mysuru['district_id']}")
    assert mysuru_taluks.status_code == 200
    assert mysuru_taluks.json()
    assert {item["name"] for item in mysuru_taluks.json()} != {
        item["name"] for item in taluks.json()
    }

    mumbai = client.get(
        f"/api/locations/districts/{state_by_name['Maharashtra']['state_id']}"
    )
    mumbai_district = next(item for item in mumbai.json() if item["name"] == "Mumbai")
    assert client.get(f"/api/locations/taluks/{mumbai_district['district_id']}").json() == []

    registration = {
        "state_id": state["state_id"],
        "district_id": district["district_id"],
        "taluk_id": taluks.json()[0]["taluk_id"],
        "healthcare_worker_id": "KA-BLR-0123",
        "password": "strongpass123",
        "confirm_password": "strongpass123",
    }
    mismatch = client.post(
        "/api/auth/register",
        json=registration | {"confirm_password": "different123"},
    )
    assert mismatch.status_code == 400
    assert mismatch.json()["detail"] == "Passwords do not match."

    invalid_id = client.post(
        "/api/auth/register",
        json=registration | {"healthcare_worker_id": "123"},
    )
    assert invalid_id.status_code == 422
    assert "STATE_CODE-DISTRICT_CODE-4_DIGITS" in invalid_id.json()["detail"][0]["msg"]

    created = client.post("/api/auth/register", json=registration)
    assert created.status_code == 200

    wrong_parent = client.post(
        "/api/auth/register",
        json=registration | {"district_id": mysuru["district_id"]},
    )
    assert wrong_parent.status_code == 400

    duplicate = client.post(
        "/api/auth/register",
        json=registration | {"healthcare_worker_id": "ka-blr-0123"},
    )
    assert duplicate.status_code == 400
    assert duplicate.json()["detail"] == "Healthcare Worker ID already exists. Please log in."
    logged_in = client.post(
        "/api/auth/login",
        json={"healthcare_worker_id": "ka-blr-0123", "password": "strongpass123"},
    )
    assert logged_in.status_code == 200


def test_existing_five_digit_worker_id_returns_duplicate_error(client):
    states = {item["name"]: item for item in client.get("/api/locations/states").json()}
    state = states["Karnataka"]
    districts = client.get(f"/api/locations/districts/{state['state_id']}").json()
    district = next(item for item in districts if item["name"] == "Bengaluru Urban")
    worker_id = "KA-BLR-00123"
    db = get_db()
    existing = db.users.find_one({"healthcare_worker_id_normalized": worker_id})
    if existing is None:
        db.users.insert_one({
            "username": worker_id,
            "healthcare_worker_id": worker_id,
            "healthcare_worker_id_normalized": worker_id,
            "role": "healthcare_worker",
            "status": "active",
        })

    before_count = db.users.count_documents(
        {"healthcare_worker_id_normalized": worker_id}
    )
    response = client.post(
        "/api/auth/register",
        json={
            "state_id": state["state_id"],
            "district_id": district["district_id"],
            "healthcare_worker_id": worker_id,
            "password": "strongpass123",
            "confirm_password": "strongpass123",
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Healthcare Worker ID already exists. Please log in."
    assert db.users.count_documents(
        {"healthcare_worker_id_normalized": worker_id}
    ) == before_count


def test_healthcare_worker_id_authorization_uses_location_codes(client):
    states = {item["name"]: item for item in client.get("/api/locations/states").json()}

    def registration_for(state_name, district_name, worker_id):
        state = states[state_name]
        districts = client.get(f"/api/locations/districts/{state['state_id']}").json()
        district = next(
            item for item in districts
            if item["name"].casefold() == district_name.casefold()
        )
        taluks = client.get(f"/api/locations/taluks/{district['district_id']}").json()
        taluk = (
            next(
                (item for item in taluks if item["name"].casefold().startswith("vijayawada")),
                taluks[0],
            )
            if taluks
            else None
        )
        return {
            "state_id": state["state_id"],
            "district_id": district["district_id"],
            "taluk_id": taluk["taluk_id"] if taluk else None,
            "healthcare_worker_id": worker_id,
            "password": "strongpass123",
            "confirm_password": "strongpass123",
        }

    cases = (
        ("Karnataka", "Bengaluru Urban", "KA-BLR-0001"),
        ("Karnataka", "Bengaluru Urban", "KA-BLR-1234"),
        ("Karnataka", "Mysuru", "KA-MYS-5678"),
        ("Telangana", "Hyderabad", "TS-HYD-1234"),
        ("Andhra Pradesh", "Ntr", "AP-VJA-4567"),
        ("Tamil Nadu", "Chennai", "TN-CHN-7890"),
    )
    for state_name, district_name, worker_id in cases:
        response = client.post(
            "/api/auth/register",
            json=registration_for(state_name, district_name, worker_id),
        )
        assert response.status_code == 200, response.json()

    blr_registration = registration_for("Karnataka", "Bengaluru Urban", "KA-BLR-2345")
    mismatched_location = client.post(
        "/api/auth/register",
        json=blr_registration | {"healthcare_worker_id": "KA-MYS-2345"},
    )
    assert mismatched_location.status_code == 400
    assert mismatched_location.json()["detail"] == "Healthcare Worker ID is not authorized."

    unknown_location_code = client.post(
        "/api/auth/register",
        json=blr_registration | {"healthcare_worker_id": "ZZ-XXX-2345"},
    )
    assert unknown_location_code.status_code == 400
    assert unknown_location_code.json()["detail"] == "Healthcare Worker ID is not authorized."

    five_digit_suffix = client.post(
        "/api/auth/register",
        json=blr_registration | {"healthcare_worker_id": "KA-BLR-00123"},
    )
    assert five_digit_suffix.status_code == 422


def test_patient_create_and_get(client):
    res = client.post(
        "/api/patients",
        json={"name": "Test Patient", "age": 54, "gender": "female", "location": "Test PHC"},
    )
    assert res.status_code == 200
    patient = res.json()
    assert patient["patient_id"]
    got = client.get(f"/api/patients/{patient['patient_id']}")
    assert got.status_code == 200
    assert got.json()["name"] == "Test Patient"


def test_invalid_image_upload(client):
    patient = client.post("/api/patients", json={"name": "Img Patient", "age": 40, "gender": "male"}).json()
    res = client.post(
        "/api/screenings/upload",
        data={"patient_id": patient["patient_id"]},
        files={"file": ("notes.txt", b"not-an-image", "text/plain")},
    )
    assert res.status_code == 400


def test_valid_upload_and_quality_reject(client, monkeypatch):
    import app.routes.screenings as screenings_route

    monkeypatch.setattr(
        screenings_route,
        "validate_retinal_image",
        lambda _: {"is_retinal": True, "confidence": 0.99, "threshold": 0.90},
    )
    patient = client.post("/api/patients", json={"name": "Quality Patient", "age": 60, "gender": "male"}).json()
    res = client.post(
        "/api/screenings/upload",
        data={"patient_id": patient["patient_id"]},
        files={"file": ("flat.png", _gray_image_bytes(), "image/png")},
    )
    assert res.status_code == 200
    screening_id = res.json()["screening_id"]
    analyzed = client.post(f"/api/screenings/{screening_id}/analyze")
    assert analyzed.status_code == 200
    body = analyzed.json()
    assert body["status"] == "QUALITY_REJECTED"
    assert body["prediction"] is None
    assert "insufficient" in (body.get("message") or "").lower()


def test_history_empty_then_filled(client):
    patient = client.post("/api/patients", json={"name": "Hist Patient", "age": 33, "gender": "other"}).json()
    hist = client.get(f"/api/patients/{patient['patient_id']}/history")
    assert hist.status_code == 200
    assert hist.json()["history"] == []
    client.post(
        "/api/screenings/upload",
        data={"patient_id": patient["patient_id"]},
        files={"file": ("flat.png", _gray_image_bytes(), "image/png")},
    )
    hist2 = client.get(f"/api/patients/{patient['patient_id']}/history")
    assert len(hist2.json()["history"]) == 1


def test_valid_image_screening_if_model_present(client, monkeypatch):
    import app.routes.screenings as screenings_route

    monkeypatch.setattr(
        screenings_route,
        "validate_retinal_image",
        lambda _: {"is_retinal": True, "confidence": 0.99, "threshold": 0.90},
    )
    sample = _dataset_sample()
    if sample is None:
        pytest.skip("dataset image not available")

    model_file = get_settings().model_file
    if not model_file.exists():
        pytest.skip("trained model not available yet")

    predictor_mod._model = None
    patient = client.post("/api/patients", json={"name": "Screen Patient", "age": 58, "gender": "female"}).json()
    data = sample.read_bytes()
    mime = "image/png" if sample.suffix.lower() == ".png" else "image/jpeg"
    uploaded = client.post(
        "/api/screenings/upload",
        data={"patient_id": patient["patient_id"]},
        files={"file": (sample.name, data, mime)},
    )
    assert uploaded.status_code == 200
    sid = uploaded.json()["screening_id"]
    analyzed = client.post(f"/api/screenings/{sid}/analyze")
    assert analyzed.status_code == 200
    body = analyzed.json()
    pred = body.get("prediction")
    if body["status"] == "QUALITY_REJECTED":
        pytest.skip("sample image rejected by quality gate")
    assert pred is not None
    assert pred["predicted_grade"] in range(5)
    assert 0 <= pred["confidence"] <= 1
    assert set(pred["class_probabilities"]) == {"0", "1", "2", "3", "4"}
    got = client.get(f"/api/screenings/{sid}")
    assert got.status_code == 200

    doctor_login = client.post(
        "/api/auth/login",
        json={"healthcare_worker_id": "doctor", "password": "doctor123"},
    )
    assert doctor_login.status_code == 200
    client.headers.update({"Authorization": f"Bearer {doctor_login.json()['token']}"})
    review = client.post(
        f"/api/screenings/{sid}/doctor-review",
        json={"reviewer": "Dr Test", "reviewed_grade": 1, "comments": "Prototype review", "status": "REVIEWED"},
    )
    assert review.status_code == 200
    assert review.json()["doctor_review"]["reviewed_grade"] == 1
    # AI prediction must remain
    assert review.json()["prediction"]["predicted_grade"] == pred["predicted_grade"]

    report = client.get(f"/api/screenings/{sid}/report")
    assert report.status_code == 200
    assert report.headers["content-type"].startswith("application/pdf")
    assert report.content[:4] == b"%PDF"


def test_validator_sigmoid_output_mapping():
    from app.image_processing.retinal_validation import _retinal_probability

    probability = _retinal_probability(
        np.array([[0.96]], dtype=np.float32),
        output_format="sigmoid",
        retinal_class_index=0,
    )
    assert probability == pytest.approx(0.96)


def test_validator_softmax_output_mapping():
    from app.image_processing.retinal_validation import _retinal_probability

    probability = _retinal_probability(
        np.array([[0.12, 0.88]], dtype=np.float32),
        output_format="softmax",
        retinal_class_index=1,
    )
    assert probability == pytest.approx(0.88)


def test_validator_softmax_reversed_class_mapping():
    from app.image_processing.retinal_validation import _retinal_probability

    probability = _retinal_probability(
        np.array([[0.91, 0.09]], dtype=np.float32),
        output_format="softmax",
        retinal_class_index=0,
    )
    assert probability == pytest.approx(0.91)


def test_invalid_retinal_image_rejected_without_prediction_or_pdf(client, monkeypatch):
    import app.routes.screenings as screenings_route
    from app.image_processing.retinal_validation import InvalidRetinalImage

    monkeypatch.setattr(
        screenings_route,
        "validate_retinal_image",
        lambda _: (_ for _ in ()).throw(InvalidRetinalImage(
            "Invalid Image! Please upload a valid retinal fundus image "
            "for diabetic retinopathy screening."
        )),
    )

    patient = client.post(
        "/api/patients",
        json={"name": "Invalid Patient", "age": 45, "gender": "female"},
    ).json()
    uploaded = client.post(
        "/api/screenings/upload",
        data={"patient_id": patient["patient_id"]},
        files={"file": ("scenery.png", _gray_image_bytes(), "image/png")},
    )
    assert uploaded.status_code == 200
    sid = uploaded.json()["screening_id"]

    analyzed = client.post(f"/api/screenings/{sid}/analyze")
    assert analyzed.status_code == 200
    body = analyzed.json()
    assert body["status"] == STATUS_INVALID_IMAGE_REJECTED
    assert body["prediction"] is None
    assert body["quality"] is None
    assert body["gradcam_image_url"] is None
    assert "Invalid Image!" in body["message"]

    history = client.get(f"/api/patients/{patient['patient_id']}/history")
    assert history.status_code == 200
    assert history.json()["history"] == []

    pdf = client.get(f"/api/screenings/{sid}/report")
    assert pdf.status_code == 400
    assert "Invalid Image!" in pdf.json()["detail"]


def test_retinal_validator_unavailable_does_not_modify_record(client, monkeypatch):
    import app.routes.screenings as screenings_route
    from app.image_processing.retinal_validation import RetinalValidationUnavailable

    monkeypatch.setattr(
        screenings_route,
        "validate_retinal_image",
        lambda _: (_ for _ in ()).throw(RetinalValidationUnavailable(
            "Retinal image validation cannot be performed."
        )),
    )

    patient = client.post(
        "/api/patients",
        json={"name": "Unavailable Validator Patient", "age": 50, "gender": "male"},
    ).json()
    uploaded = client.post(
        "/api/screenings/upload",
        data={"patient_id": patient["patient_id"]},
        files={"file": ("image.png", _gray_image_bytes(), "image/png")},
    )
    sid = uploaded.json()["screening_id"]

    analyzed = client.post(f"/api/screenings/{sid}/analyze")
    assert analyzed.status_code == 503
    assert "cannot be performed" in analyzed.json()["detail"]

    record = store.get_screening(sid)
    assert record["status"] == "UPLOADED"
    assert record["prediction"] is None
    assert record["quality"] is None


def test_trained_validator_accepts_real_rfmid_retinal_image(tmp_path):
    import app.image_processing.retinal_validation as retinal_mod

    archive_path = Path(
        r"D:\Honey\datasets_external\drassist\archives"
        r"\retinal-disease-classification.zip"
    )
    if not archive_path.exists():
        pytest.skip("RFMiD archive not available")

    with zipfile.ZipFile(archive_path, "r") as archive:
        member = next(
            entry for entry in archive.infolist()
            if entry.filename.startswith("Test_Set/Test_Set/Test/")
            and entry.filename.lower().endswith(".png")
        )
        image_path = tmp_path / "rfmid_retinal.png"
        image_path.write_bytes(archive.read(member))

    retinal_mod._model = None
    result = retinal_mod.validate_retinal_image(image_path)
    assert result["is_retinal"] is True
    assert result["confidence"] >= get_settings().retinal_validator_threshold


def test_trained_validator_rejects_real_face_image(tmp_path):
    import app.image_processing.retinal_validation as retinal_mod

    archive_path = Path(
        r"D:\Honey\datasets_external\drassist\archives"
        r"\face-mask-detection.zip"
    )
    if not archive_path.exists():
        pytest.skip("Face Mask archive not available")

    with zipfile.ZipFile(archive_path, "r") as archive:
        member = next(
            entry for entry in archive.infolist()
            if entry.filename.startswith("images/")
            and entry.filename.lower().endswith(".png")
        )
        image_path = tmp_path / "face.png"
        image_path.write_bytes(archive.read(member))

    retinal_mod._model = None
    try:
        retinal_mod.validate_retinal_image(image_path)
    except retinal_mod.InvalidRetinalImage as exc:
        assert "Invalid Image!" in str(exc)
    else:
        pytest.fail("A real face image was accepted as retinal")


def test_corrupted_image_is_invalid_before_quality_assessment(client):
    patient = client.post(
        "/api/patients",
        json={"name": "Corrupt Patient", "age": 40, "gender": "other"},
    ).json()
    uploaded = client.post(
        "/api/screenings/upload",
        data={"patient_id": patient["patient_id"]},
        files={"file": ("corrupt.png", b"not-a-real-png", "image/png")},
    )
    assert uploaded.status_code == 200

    analyzed = client.post(f"/api/screenings/{uploaded.json()['screening_id']}/analyze")
    assert analyzed.status_code == 200
    body = analyzed.json()
    assert body["status"] == STATUS_INVALID_IMAGE_REJECTED
    assert body["prediction"] is None
    assert "Invalid Image!" in body["message"]


def test_invalid_record_does_not_overwrite_previous_valid_record(client, monkeypatch):
    import app.routes.screenings as screenings_route
    from app.image_processing.retinal_validation import InvalidRetinalImage

    patient = client.post(
        "/api/patients",
        json={"name": "Preservation Patient", "age": 55, "gender": "female"},
    ).json()

    valid_upload = client.post(
        "/api/screenings/upload",
        data={"patient_id": patient["patient_id"]},
        files={"file": ("valid.png", _gray_image_bytes(), "image/png")},
    ).json()
    valid_prediction = {
        "predicted_grade": 2,
        "grade_name": "Moderate NPDR",
        "confidence": 0.81,
        "class_probabilities": {
            "0": 0.04,
            "1": 0.05,
            "2": 0.81,
            "3": 0.06,
            "4": 0.04,
        },
        "status": STATUS_AI_SCREENING,
    }
    store.update_screening(
        valid_upload["screening_id"],
        {"status": STATUS_AI_SCREENING, "prediction": valid_prediction},
    )

    monkeypatch.setattr(
        screenings_route,
        "validate_retinal_image",
        lambda _: (_ for _ in ()).throw(InvalidRetinalImage(
            "Invalid Image! Please upload a valid retinal fundus image "
            "for diabetic retinopathy screening."
        )),
    )
    invalid_upload = client.post(
        "/api/screenings/upload",
        data={"patient_id": patient["patient_id"]},
        files={"file": ("face.png", _gray_image_bytes(), "image/png")},
    ).json()
    invalid_result = client.post(
        f"/api/screenings/{invalid_upload['screening_id']}/analyze"
    )
    assert invalid_result.status_code == 200

    preserved = store.get_screening(valid_upload["screening_id"])
    assert preserved["status"] == STATUS_AI_SCREENING
    assert preserved["prediction"] == valid_prediction
