from __future__ import annotations

import logging
import re
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, UploadFile

from app.config import get_settings
from app.constants import ALLOWED_IMAGE_EXTENSIONS

logger = logging.getLogger("drassist")

SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def ensure_dirs() -> None:
    settings = get_settings()
    settings.upload_path.mkdir(parents=True, exist_ok=True)
    settings.report_path.mkdir(parents=True, exist_ok=True)
    settings.bulk_preview_path.mkdir(parents=True, exist_ok=True)


def validate_upload(file: UploadFile) -> str:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename.")
    name = Path(file.filename).name
    if ".." in name or "/" in name or "\\" in name:
        raise HTTPException(status_code=400, detail="Invalid filename.")
    ext = Path(name).suffix.lower()
    if ext == ".jpeg":
        ext = ".jpg"
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Unsupported file type. Upload a JPG or PNG retinal image.",
        )
    return ext


async def save_upload(file: UploadFile, screening_dir: Path, ext: str) -> Path:
    settings = get_settings()
    max_bytes = settings.max_upload_mb * 1024 * 1024
    screening_dir.mkdir(parents=True, exist_ok=True)
    dest = screening_dir / f"original{ext}"
    size = 0
    with dest.open("wb") as out:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                out.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=413,
                    detail=f"File exceeds {settings.max_upload_mb} MB limit.",
                )
            out.write(chunk)
    if size == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Empty file.")
    logger.info("Saved upload (%s bytes) to generated path under uploads/", size)
    return dest


def new_screening_dir() -> Path:
    folder = get_settings().upload_path / uuid4().hex
    folder.mkdir(parents=True, exist_ok=True)
    return folder
