"""Safe digital-PDF preview extraction for bulk patient screening."""

from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PdfReadError


PATIENT_ID_PATTERN = re.compile(
    r"(?im)\bPatient\s*ID\s*[:=\-]\s*([0-9A-Fa-f]{12})\b"
)


class BulkPdfError(ValueError):
    pass


def extract_patient_ids(text: str) -> list[str]:
    return [match.lower() for match in PATIENT_ID_PATTERN.findall(text or "")]


def decode_and_save_page_images(
    reader: PdfReader,
    page_index: int,
    output_dir: Path,
) -> tuple[list[Path], str | None]:
    page = reader.pages[page_index]
    try:
        image_entries = list(page.images)
    except Exception as exc:
        return [], f"Unable to enumerate embedded images: {type(exc).__name__}: {exc}"

    if len(image_entries) == 0:
        return [], None
    if len(image_entries) != 1:
        return [], "MULTIPLE_IMAGES"

    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"page_{page_index + 1}.png"
    try:
        image_object = image_entries[0]
        pil_image = image_object.image
        if pil_image.mode not in {"RGB", "RGBA", "L"}:
            pil_image = pil_image.convert("RGB")
        width, height = pil_image.size
        if width < 32 or height < 32:
            return [], "IMAGE_TOO_SMALL"
        pil_image.save(output_path, format="PNG")
        with Image.open(output_path) as saved:
            saved.verify()
        return [output_path], None
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
        KeyError,
        AttributeError,
    ) as exc:
        output_path.unlink(missing_ok=True)
        return [], f"UNREADABLE_IMAGE: {type(exc).__name__}: {exc}"


def preview_bulk_pdf(pdf_path: Path, batch_dir: Path) -> dict:
    try:
        reader = PdfReader(str(pdf_path), strict=True)
    except (PdfReadError, OSError, ValueError) as exc:
        raise BulkPdfError(f"Invalid or malformed PDF: {type(exc).__name__}: {exc}") from exc

    if reader.is_encrypted:
        raise BulkPdfError("Encrypted PDFs are not supported.")

    page_entries = []
    for page_index, page in enumerate(reader.pages):
        text = page.extract_text(extraction_mode="layout") or ""
        matches = extract_patient_ids(text)
        unique_ids = list(dict.fromkeys(matches))

        page_dir = batch_dir / f"page_{page_index + 1}"
        image_paths, image_error = decode_and_save_page_images(
            reader,
            page_index,
            page_dir,
        )

        patient_id = unique_ids[0] if len(matches) == 1 and len(unique_ids) == 1 else None

        if len(matches) == 0:
            id_status = "MISSING_PATIENT_ID"
        elif len(matches) != 1 or len(unique_ids) != 1:
            id_status = "AMBIGUOUS_PATIENT_ID"
        else:
            id_status = "PATIENT_ID_FOUND"

        if image_error == "MULTIPLE_IMAGES":
            image_status = "MULTIPLE_IMAGES"
        elif image_error == "IMAGE_TOO_SMALL":
            image_status = "IMAGE_TOO_SMALL"
        elif image_error and str(image_error).startswith("UNREADABLE_IMAGE"):
            image_status = "UNREADABLE_IMAGE"
        elif image_error:
            image_status = "IMAGE_EXTRACTION_ERROR"
        elif len(image_paths) == 0:
            image_status = "MISSING_RETINAL_IMAGE"
        else:
            image_status = "ONE_IMAGE_FOUND"

        page_entries.append(
            {
                "page_number": page_index + 1,
                "patient_id": patient_id,
                "id_status": id_status,
                "image_status": image_status,
                "image_count": len(image_paths) if len(image_paths) <= 1 else 2,
                "preview_image_path": str(image_paths[0]) if len(image_paths) == 1 else None,
                "text": text,
            }
        )

    return {"page_count": len(reader.pages), "entries": page_entries}
