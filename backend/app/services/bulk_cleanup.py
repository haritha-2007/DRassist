from __future__ import annotations

import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.config import get_settings
from app.database import get_db


BATCH_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


def _safe_batch_dir(root: Path, batch_id: str) -> Path | None:
    if not BATCH_ID_PATTERN.fullmatch(batch_id):
        return None
    root_resolved = root.resolve()
    candidate = (root_resolved / batch_id).resolve()
    if candidate.parent != root_resolved:
        return None
    return candidate


def _utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def cleanup_expired_bulk_previews() -> dict:
    settings = get_settings()
    root = settings.bulk_preview_path.resolve()
    root.mkdir(parents=True, exist_ok=True)
    expiry_hours = max(1, settings.bulk_preview_expiry_hours)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=expiry_hours)
    db = get_db()
    deleted: list[str] = []
    expired: list[str] = []

    for child in root.iterdir():
        if not child.is_dir():
            continue
        batch_id = child.name
        safe_dir = _safe_batch_dir(root, batch_id)
        if safe_dir is None:
            continue
        batch = db.bulk_batches.find_one({"batch_id": batch_id})
        if batch:
            status = batch.get("status")
            if status == "PROCESSING":
                continue
            updated_at = batch.get("updated_at")
            if status in {"COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED", "EXPIRED"}:
                shutil.rmtree(safe_dir, ignore_errors=True)
                deleted.append(batch_id)
                continue
            is_expired = not isinstance(updated_at, datetime)
            if isinstance(updated_at, datetime):
                is_expired = _utc_datetime(updated_at) < cutoff
            if status == "PREVIEW_READY" and is_expired:
                entries = batch.get("entries") or []
                for entry in entries:
                    entry["processing_status"] = "EXPIRED"
                db.bulk_batches.update_one(
                    {"batch_id": batch_id},
                    {
                        "$set": {
                            "status": "EXPIRED",
                            "entries": entries,
                            "updated_at": datetime.now(timezone.utc),
                        }
                    },
                )
                shutil.rmtree(safe_dir, ignore_errors=True)
                expired.append(batch_id)
                continue
        else:
            try:
                directory_time = datetime.fromtimestamp(
                    safe_dir.stat().st_mtime,
                    tz=timezone.utc,
                )
            except OSError:
                continue
            if directory_time < cutoff:
                shutil.rmtree(safe_dir, ignore_errors=True)
                deleted.append(batch_id)

    return {
        "deleted_completed_or_orphaned": deleted,
        "expired_previews": expired,
    }


def recover_interrupted_bulk_batches() -> dict:
    db = get_db()
    interrupted = list(db.bulk_batches.find({"status": "PROCESSING"}))
    recovered: list[str] = []
    settings = get_settings()
    root = settings.bulk_preview_path.resolve()

    for batch in interrupted:
        batch_id = batch["batch_id"]
        entries = batch.get("entries") or []
        for entry in entries:
            if not entry.get("processing_status"):
                entry["processing_status"] = "PROCESSING_ERROR"
                entry["screening_id"] = None
                entry["prediction"] = None
                entry["confidence"] = None
                entry["report_url"] = None
                entry["message"] = "Batch interrupted by application restart."
        db.bulk_batches.update_one(
            {"batch_id": batch_id},
            {
                "$set": {
                    "status": "FAILED",
                    "entries": entries,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
        safe_dir = _safe_batch_dir(root, batch_id)
        if safe_dir is not None:
            shutil.rmtree(safe_dir, ignore_errors=True)
        recovered.append(batch_id)

    return {"recovered_failed_batches": recovered}
