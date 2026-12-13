from datetime import datetime
import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


class PatientCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    age: int = Field(ge=0, le=120)
    gender: Literal["female", "male", "other", "unspecified"] = "unspecified"
    phone: Optional[str] = Field(default=None, max_length=32)
    location: Optional[str] = Field(default=None, max_length=160)
    diabetes_type: Optional[str] = Field(default=None, max_length=40)
    diabetes_duration_years: Optional[int] = Field(default=None, ge=0, le=100)
    notes: Optional[str] = Field(default=None, max_length=2000)


class PatientOut(PatientCreate):
    patient_id: str
    created_at: datetime


class LoginRequest(BaseModel):
    username: Optional[str] = None
    healthcare_worker_id: Optional[str] = None
    password: str

    def credential(self) -> str:
        return (self.healthcare_worker_id or self.username or "").strip()


class LoginResponse(BaseModel):
    username: str
    role: str
    display_name: str
    token: str
    healthcare_worker_id: Optional[str] = None


class RegistrationRequest(BaseModel):
    state_id: str = Field(min_length=1, max_length=40)
    district_id: str = Field(min_length=1, max_length=40)
    taluk_id: Optional[str] = Field(default=None, max_length=40)
    healthcare_worker_id: str
    password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)

    @field_validator("healthcare_worker_id")
    @classmethod
    def validate_healthcare_worker_id(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[A-Za-z]{2}-[A-Za-z]{3}-[0-9]{4}", value):
            raise ValueError(
                "Healthcare Worker ID must use STATE_CODE-DISTRICT_CODE-4_DIGITS format."
            )
        return value


class QualityMetrics(BaseModel):
    valid: bool
    score: float
    blur_laplacian: float
    brightness: float
    contrast: float
    width: int
    height: int
    retinal_visibility: float
    reasons: list[str] = []
    passed: bool


class PredictionOut(BaseModel):
    predicted_grade: int
    grade_name: str
    confidence: float
    class_probabilities: dict[str, float]
    status: str


class DoctorReviewIn(BaseModel):
    reviewer: str = Field(min_length=1, max_length=80)
    reviewed_grade: int = Field(ge=0, le=4)
    comments: str = Field(default="", max_length=4000)
    status: Literal["PENDING", "REVIEWED"] = "REVIEWED"


class DoctorReviewOut(DoctorReviewIn):
    screening_id: str
    timestamp: datetime
    reviewed_grade_name: str


class ScreeningOut(BaseModel):
    screening_id: str
    patient_id: str
    original_image_url: Optional[str] = None
    gradcam_image_url: Optional[str] = None
    quality: Optional[QualityMetrics] = None
    prediction: Optional[PredictionOut] = None
    status: str
    doctor_review_status: str
    doctor_review: Optional[DoctorReviewOut] = None
    created_at: datetime
    analyzed_at: Optional[datetime] = None
    message: Optional[str] = None
    disclaimer: str


class HistoryItem(BaseModel):
    screening_id: str
    created_at: datetime
    status: str
    predicted_grade: Optional[int] = None
    confidence: Optional[float] = None
    doctor_reviewed_grade: Optional[int] = None
    doctor_review_status: str


class DashboardStats(BaseModel):
    total_patients: int
    total_screenings: int
    pending_doctor_reviews: int
    quality_rejected: int


class HealthOut(BaseModel):
    status: str
    mongodb: bool
    model_loaded: bool
    retinal_validator_loaded: bool
    model_path: str
    message: str
