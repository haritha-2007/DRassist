GRADE_NAMES = {
    0: "No DR",
    1: "Mild NPDR",
    2: "Moderate NPDR",
    3: "Severe NPDR",
    4: "Proliferative DR",
}

GRADE_DESCRIPTIONS = {
    0: "No diabetic retinopathy detected by the screening model.",
    1: "Screening result consistent with mild non-proliferative DR.",
    2: "Screening result consistent with moderate non-proliferative DR.",
    3: "Screening result consistent with severe non-proliferative DR.",
    4: "Screening result consistent with proliferative DR.",
}

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}
ALLOWED_MIME_TYPES = {"image/jpeg", "image/png", "image/jpg"}

STATUS_QUALITY_REJECTED = "QUALITY_REJECTED"
STATUS_INVALID_IMAGE_REJECTED = "INVALID_IMAGE_REJECTED"
STATUS_AI_SCREENING = "AI_SCREENING_RESULT"
STATUS_REQUIRES_REVIEW = "REQUIRES_DOCTOR_REVIEW"
STATUS_REVIEWED = "REVIEWED"
STATUS_PROCESSING_ERROR = "PROCESSING_ERROR"

REVIEW_PENDING = "PENDING"
REVIEW_REVIEWED = "REVIEWED"

DISCLAIMER = (
    "This is an AI-assisted screening and decision-support result. "
    "It is not a definitive medical diagnosis and does not replace an ophthalmologist. "
    "Clinical interpretation by a qualified healthcare professional is recommended."
)
