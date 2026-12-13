from __future__ import annotations

import hashlib
import hmac
import logging
import os
import base64
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from app.config import get_settings
from app.constants import GRADE_NAMES
from app.database import get_db
from app.services.locations import healthcare_worker_id_matches_location, load_location_records

logger = logging.getLogger("drassist")

DEMO_USERS = [
    {
        "username": "worker",
        "password": "worker123",
        "role": "healthcare_worker",
        "display_name": "Community Health Worker",
        "healthcare_worker_id": "worker",
    },
    {
        "username": "doctor",
        "password": "doctor123",
        "role": "doctor",
        "display_name": "Reviewing Clinician",
        "healthcare_worker_id": None,
    },
]


def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000).hex()


def _location_key(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


def _migrate_user_locations(db, states: list[dict], districts: list[dict], taluks: list[dict]) -> None:
    old_states = {doc["state_id"]: doc for doc in db.states.find()}
    old_districts = {doc["district_id"]: doc for doc in db.districts.find()}
    old_taluks = {doc["taluk_id"]: doc for doc in db.taluks.find()}
    states_by_name = {_location_key(doc["name"]): doc for doc in states}
    districts_by_parent_and_name = {
        (doc["state_id"], _location_key(doc["name"])): doc for doc in districts
    }
    taluks_by_parent_and_name = {
        (doc["district_id"], _location_key(doc["name"])): doc for doc in taluks
    }

    for user in db.users.find({"state_id": {"$exists": True}}):
        old_state = old_states.get(user.get("state_id"))
        old_district = old_districts.get(user.get("district_id"))
        old_taluk = old_taluks.get(user.get("taluk_id"))
        state = states_by_name.get(_location_key(old_state.get("name") if old_state else None))
        if not state or not old_district or not old_taluk:
            continue
        district = districts_by_parent_and_name.get(
            (state["state_id"], _location_key(old_district.get("name")))
        )
        if not district:
            continue
        taluk = taluks_by_parent_and_name.get(
            (district["district_id"], _location_key(old_taluk.get("name")))
        )
        if taluk:
            db.users.update_one(
                {"_id": user["_id"]},
                {
                    "$set": {
                        "state_id": state["state_id"],
                        "district_id": district["district_id"],
                        "taluk_id": taluk["taluk_id"],
                    }
                },
            )


def _sync_location_data(db) -> None:
    states, districts, taluks = load_location_records()
    _migrate_user_locations(db, states, districts, taluks)
    collections = (
        (db.states, "state_id", states),
        (db.districts, "district_id", districts),
        (db.taluks, "taluk_id", taluks),
    )
    for collection, id_field, records in collections:
        collection.delete_many({})
        if records:
            collection.insert_many(records, ordered=False)


def seed_users() -> None:
    settings = get_settings()
    db = get_db()
    _sync_location_data(db)
    if not settings.seed_demo_users:
        return
    for user in DEMO_USERS:
        if db.users.find_one({"username": user["username"]}):
            continue
        salt = os.urandom(16).hex()
        doc = {
            "username": user["username"],
            "role": user["role"],
            "display_name": user["display_name"],
            "healthcare_worker_id": user.get("healthcare_worker_id"),
            "salt": salt,
            "password_hash": _hash_password(user["password"], salt),
            "created_at": datetime.now(timezone.utc),
        }
        if user.get("healthcare_worker_id"):
            doc["healthcare_worker_id_normalized"] = user["healthcare_worker_id"].strip().upper()
        else:
            doc.pop("healthcare_worker_id", None)
        db.users.insert_one(doc)
        logger.info("Seeded demo user '%s' (do not use these passwords in production)", user["username"])


def authenticate(username: str, password: str) -> dict | None:
    db = get_db()
    credential = username.strip()
    user = db.users.find_one({
        "$or": [
            {"username": credential},
            {"healthcare_worker_id_normalized": credential.upper()},
        ]
    })
    if not user:
        return None
    if user.get("status") not in (None, "active"):
        return None
    digest = _hash_password(password, user["salt"])
    if not hmac.compare_digest(digest, user["password_hash"]):
        return None
    return serialize_user(user)


def serialize_user(user: dict) -> dict:
    return {
        "username": user["username"],
        "role": user["role"],
        "display_name": user["display_name"],
        "healthcare_worker_id": user.get("healthcare_worker_id"),
    }


def create_auth_token(user: dict) -> str:
    settings = get_settings()
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": user["username"],
        "role": user["role"],
        "exp": int((datetime.now(timezone.utc) + timedelta(hours=settings.auth_token_hours)).timestamp()),
        "jti": secrets.token_urlsafe(18),
    }
    encoded_header = base64.urlsafe_b64encode(json.dumps(header, separators=(",", ":")).encode()).rstrip(b"=").decode()
    encoded_payload = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).rstrip(b"=").decode()
    signing_input = f"{encoded_header}.{encoded_payload}"
    signature = hmac.new(settings.auth_secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    encoded_signature = base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
    return f"{signing_input}.{encoded_signature}"


def verify_auth_token(token: str) -> dict | None:
    try:
        encoded_header, encoded_payload, encoded_signature = token.split(".")
        signing_input = f"{encoded_header}.{encoded_payload}"
        settings = get_settings()
        expected = hmac.new(settings.auth_secret.encode(), signing_input.encode(), hashlib.sha256).digest()
        actual = base64.urlsafe_b64decode(encoded_signature + "=" * (-len(encoded_signature) % 4))
        if not hmac.compare_digest(expected, actual):
            return None
        payload = json.loads(base64.urlsafe_b64decode(encoded_payload + "=" * (-len(encoded_payload) % 4)))
        if payload.get("exp", 0) < datetime.now(timezone.utc).timestamp():
            return None
        return payload
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError, base64.binascii.Error):
        return None


def get_user_by_username(username: str) -> dict | None:
    return get_db().users.find_one({"username": username})


def list_states() -> list[dict]:
    return [
        {"state_id": doc["state_id"], "name": doc["name"]}
        for doc in get_db().states.find().sort("name", 1)
    ]


def list_districts(state_id: str) -> list[dict]:
    return [
        {"district_id": doc["district_id"], "name": doc["name"]}
        for doc in get_db().districts.find({"state_id": state_id}).sort("name", 1)
    ]


def list_taluks(district_id: str) -> list[dict]:
    return [
        {"taluk_id": doc["taluk_id"], "name": doc["name"]}
        for doc in get_db().taluks.find({"district_id": district_id}).sort("name", 1)
    ]


def healthcare_worker_id_exists(worker_id: str) -> bool:
    normalized_worker_id = worker_id.strip().upper()
    return get_db().users.find_one({
        "$or": [
            {"healthcare_worker_id_normalized": normalized_worker_id},
            {"username": {"$regex": f"^{re.escape(worker_id.strip())}$", "$options": "i"}},
        ]
    }) is not None


def register_healthcare_worker(payload: dict) -> dict:
    db = get_db()
    worker_id = payload["healthcare_worker_id"].strip()
    if not re.fullmatch(r"[A-Za-z]{2}-[A-Za-z]{3}-[0-9]{4}", worker_id):
        raise ValueError("Healthcare Worker ID must use STATE_CODE-DISTRICT_CODE-4_DIGITS format.")
    normalized_worker_id = worker_id.upper()
    password = payload["password"]
    if password != payload["confirm_password"]:
        raise ValueError("Passwords do not match.")
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")

    state = db.states.find_one({"state_id": payload["state_id"]})
    district = db.districts.find_one({"district_id": payload["district_id"], "state_id": payload["state_id"]})
    taluk = None
    if payload.get("taluk_id"):
        taluk = db.taluks.find_one(
            {"taluk_id": payload["taluk_id"], "district_id": payload["district_id"]}
        )
    elif db.taluks.find_one({"district_id": payload["district_id"]}):
        raise ValueError("Select a taluk belonging to the selected district.")
    if not state or not district or (payload.get("taluk_id") and not taluk):
        raise ValueError("The selected location is invalid.")

    if not healthcare_worker_id_matches_location(
        worker_id,
        payload["state_id"],
        payload["district_id"],
    ):
        raise ValueError("Healthcare Worker ID is not authorized.")
    if healthcare_worker_id_exists(worker_id):
        raise ValueError("Healthcare Worker ID already exists. Please log in.")

    salt = os.urandom(16).hex()
    doc = {
        "username": normalized_worker_id,
        "healthcare_worker_id": worker_id,
        "healthcare_worker_id_normalized": normalized_worker_id,
        "role": "healthcare_worker",
        "display_name": "Community Health Worker",
        "status": "active",
        "state_id": payload["state_id"],
        "district_id": payload["district_id"],
        "taluk_id": taluk["taluk_id"] if taluk else None,
        "salt": salt,
        "password_hash": _hash_password(password, salt),
        "created_at": datetime.now(timezone.utc),
    }
    try:
        db.users.insert_one(doc)
    except DuplicateKeyError as exc:
        raise ValueError("Healthcare Worker ID already exists. Please log in.") from exc
    return serialize_user(doc)


def create_patient(payload: dict) -> dict:
    db = get_db()
    doc = {
        **payload,
        "patient_id": uuid4().hex[:12],
        "created_at": datetime.now(timezone.utc),
    }
    db.patients.insert_one(doc)
    doc.pop("_id", None)
    return doc


def list_patients() -> list[dict]:
    items = []
    for doc in get_db().patients.find().sort("created_at", -1):
        doc.pop("_id", None)
        items.append(doc)
    return items


def get_patient(patient_id: str) -> dict | None:
    doc = get_db().patients.find_one({"patient_id": patient_id})
    if not doc:
        return None
    doc.pop("_id", None)
    return doc


def create_screening_record(patient_id: str, original_path: str, original_name: str) -> dict:
    db = get_db()
    screening_id = uuid4().hex[:12]
    doc = {
        "screening_id": screening_id,
        "patient_id": patient_id,
        "original_path": original_path,
        "original_filename": original_name,
        "gradcam_path": None,
        "quality": None,
        "prediction": None,
        "status": "UPLOADED",
        "doctor_review_status": "PENDING",
        "doctor_review": None,
        "created_at": datetime.now(timezone.utc),
        "analyzed_at": None,
    }
    db.screenings.insert_one(doc)
    doc.pop("_id", None)
    return doc


def update_screening(screening_id: str, updates: dict) -> dict | None:
    get_db().screenings.update_one({"screening_id": screening_id}, {"$set": updates})
    return get_screening(screening_id)


def create_bulk_batch(
    *,
    batch_id: str,
    source_filename: str,
    source_sha256: str,
    page_count: int,
    entries: list[dict],
    status: str,
    owner_username: str,
) -> dict:
    doc = {
        "batch_id": batch_id,
        "source_filename": source_filename,
        "source_sha256": source_sha256,
        "page_count": page_count,
        "entries": entries,
        "status": status,
        "owner_username": owner_username,
        "created_at": datetime.now(timezone.utc),
        "updated_at": datetime.now(timezone.utc),
    }
    get_db().bulk_batches.insert_one(doc)
    doc.pop("_id", None)
    return doc


def get_bulk_batch(batch_id: str) -> dict | None:
    doc = get_db().bulk_batches.find_one({"batch_id": batch_id})
    if not doc:
        return None
    doc.pop("_id", None)
    return doc


def update_bulk_batch(batch_id: str, updates: dict) -> dict | None:
    updates["updated_at"] = datetime.now(timezone.utc)
    get_db().bulk_batches.update_one(
        {"batch_id": batch_id},
        {"$set": updates},
    )
    return get_bulk_batch(batch_id)


def claim_bulk_batch(batch_id: str) -> tuple[bool, dict | None]:
    db = get_db()
    result = db.bulk_batches.update_one(
        {
            "batch_id": batch_id,
            "status": "PREVIEW_READY",
        },
        {
            "$set": {
                "status": "PROCESSING",
                "updated_at": datetime.now(timezone.utc),
            }
        },
    )
    return bool(getattr(result, "modified_count", 0)), get_bulk_batch(batch_id)


def get_screening(screening_id: str) -> dict | None:
    doc = get_db().screenings.find_one({"screening_id": screening_id})
    if not doc:
        return None
    doc.pop("_id", None)
    return doc


def list_screenings(limit: int = 20) -> list[dict]:
    items = []
    for doc in get_db().screenings.find(
        {"status": {"$nin": ["INVALID_IMAGE_REJECTED"]}}
    ).sort("created_at", -1).limit(limit):
        doc.pop("_id", None)
        items.append(doc)
    return items


def patient_history(patient_id: str) -> list[dict]:
    items = []
    for doc in get_db().screenings.find(
        {
            "patient_id": patient_id,
            "status": {"$nin": ["INVALID_IMAGE_REJECTED"]},
        }
    ).sort("created_at", 1):
        pred = doc.get("prediction") or {}
        review = doc.get("doctor_review") or {}
        items.append(
            {
                "screening_id": doc["screening_id"],
                "created_at": doc["created_at"],
                "status": doc.get("status"),
                "predicted_grade": pred.get("predicted_grade"),
                "confidence": pred.get("confidence"),
                "doctor_reviewed_grade": review.get("reviewed_grade"),
                "doctor_review_status": doc.get("doctor_review_status", "PENDING"),
            }
        )
    return items


def save_doctor_review(screening_id: str, payload: dict) -> dict:
    review = {
        "screening_id": screening_id,
        "reviewer": payload["reviewer"],
        "reviewed_grade": payload["reviewed_grade"],
        "reviewed_grade_name": GRADE_NAMES[payload["reviewed_grade"]],
        "comments": payload.get("comments") or "",
        "status": payload.get("status") or "REVIEWED",
        "timestamp": datetime.now(timezone.utc),
    }
    db = get_db()
    db.doctor_reviews.insert_one(dict(review))
    # Do not overwrite historical AI prediction fields.
    db.screenings.update_one(
        {"screening_id": screening_id},
        {
            "$set": {
                "doctor_review": review,
                "doctor_review_status": review["status"],
                "status": "REVIEWED" if review["status"] == "REVIEWED" else "REQUIRES_DOCTOR_REVIEW",
            }
        },
    )
    return review


def dashboard_stats() -> dict:
    db = get_db()
    return {
        "total_patients": db.patients.count_documents({}),
        "total_screenings": db.screenings.count_documents(
            {"status": {"$nin": ["INVALID_IMAGE_REJECTED"]}}
        ),
        "pending_doctor_reviews": db.screenings.count_documents(
            {"status": "REQUIRES_DOCTOR_REVIEW", "doctor_review_status": "PENDING"}
        ),
        "quality_rejected": db.screenings.count_documents({"status": "QUALITY_REJECTED"}),
    }


def review_queue() -> list[dict]:
    items = []
    query = {
        "$or": [
            {"status": "REQUIRES_DOCTOR_REVIEW"},
            {"status": "AI_SCREENING_RESULT", "doctor_review_status": "PENDING"},
        ]
    }
    for doc in get_db().screenings.find(query).sort("created_at", -1):
        doc.pop("_id", None)
        items.append(doc)
    return items
