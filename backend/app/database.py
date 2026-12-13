import logging
from functools import lru_cache

from pymongo import MongoClient
from pymongo.database import Database

from app.config import get_settings

logger = logging.getLogger("drassist")

_client: MongoClient | None = None


def get_client() -> MongoClient:
    global _client
    if _client is not None:
        return _client

    settings = get_settings()
    uri = settings.mongodb_uri
    if uri.startswith("mongomock"):
        import mongomock

        _client = mongomock.MongoClient()
        logger.info("Using mongomock in-memory MongoDB")
        return _client

    _client = MongoClient(uri, serverSelectionTimeoutMS=8000)
    return _client


def get_db() -> Database:
    settings = get_settings()
    return get_client()[settings.mongodb_database]


def ensure_indexes() -> None:
    db = get_db()
    db.patients.create_index("patient_id", unique=True)
    db.screenings.create_index("screening_id", unique=True)
    db.screenings.create_index("patient_id")
    db.screenings.create_index("status")
    db.bulk_batches.create_index("batch_id", unique=True)
    db.bulk_batches.create_index("source_sha256")
    db.bulk_batches.create_index("status")
    db.bulk_batches.create_index("updated_at")
    db.bulk_batches.create_index("owner_username")
    db.doctor_reviews.create_index("screening_id")
    db.users.create_index("username", unique=True)
    db.users.create_index("healthcare_worker_id", unique=True, sparse=True)
    for user in db.users.find():
        worker_id = user.get("healthcare_worker_id")
        if isinstance(worker_id, str) and worker_id.strip():
            db.users.update_one(
                {"_id": user["_id"]},
                {"$set": {"healthcare_worker_id_normalized": worker_id.strip().upper()}},
            )
        else:
            db.users.update_one(
                {"_id": user["_id"]},
                {"$unset": {"healthcare_worker_id_normalized": ""}},
            )
    for worker in db.authorized_workers.find():
        worker_id = worker.get("worker_id")
        if isinstance(worker_id, str) and worker_id.strip():
            db.authorized_workers.update_one(
                {"_id": worker["_id"]},
                {"$set": {"worker_id_normalized": worker_id.strip().upper()}},
            )
    db.users.create_index("healthcare_worker_id_normalized", unique=True, sparse=True)
    db.authorized_workers.create_index("worker_id_normalized", unique=True, sparse=True)
    db.authorized_workers.create_index("worker_id", unique=True)
    db.states.create_index("state_id", unique=True)
    db.districts.create_index("district_id", unique=True)
    db.districts.create_index("state_id")
    db.taluks.create_index("taluk_id", unique=True)
    db.taluks.create_index("district_id")


def ping() -> bool:
    try:
        get_client().admin.command("ping")
        return True
    except Exception as exc:
        logger.warning("MongoDB ping failed: %s", exc)
        return False


def close_client() -> None:
    global _client
    if _client is not None:
        _client.close()
        _client = None


@lru_cache
def collections_ready() -> bool:
    return True
