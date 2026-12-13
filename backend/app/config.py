from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        extra="ignore",
        protected_namespaces=(),
    )

    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_database: str = "drassist"

    model_path: str = str(ROOT / "model" / "drassist_mobilenetv2.keras")
    retinal_validator_path: str = "model/retinal_validator.keras"
    retinal_validator_threshold: float = 0.996161937713623
    retinal_validator_img_size: int = 224
    retinal_validator_output_format: str = "sigmoid"
    retinal_validator_retinal_class_index: int = 0
    img_size: int = 224

    confidence_threshold: float = 0.55
    quality_min_score: float = 0.45
    quality_min_laplacian: float = 40.0
    quality_brightness_min: float = 18.0
    quality_brightness_max: float = 230.0
    quality_contrast_min: float = 12.0
    quality_min_side: int = 224

    upload_dir: str = str(ROOT / "uploads")
    report_dir: str = str(ROOT / "generated_reports")
    bulk_preview_dir: str = str(ROOT / "bulk_preview")
    bulk_pdf_max_mb: int = 25
    bulk_pdf_max_pages: int = 100
    bulk_preview_expiry_hours: int = 24
    max_upload_mb: int = 15

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000"
    log_level: str = "INFO"
    seed_demo_users: bool = True
    auth_secret: str = "change-this-development-secret"
    auth_token_hours: int = 8

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def model_file(self) -> Path:
        path = Path(self.model_path)
        return path if path.is_absolute() else ROOT / path

    @property
    def retinal_validator_file(self) -> Path:
        path = Path(self.retinal_validator_path)
        return path if path.is_absolute() else ROOT / path

    @property
    def upload_path(self) -> Path:
        path = Path(self.upload_dir)
        return path if path.is_absolute() else ROOT / path

    @property
    def report_path(self) -> Path:
        path = Path(self.report_dir)
        return path if path.is_absolute() else ROOT / path

    @property
    def bulk_preview_path(self) -> Path:
        path = Path(self.bulk_preview_dir)
        return path if path.is_absolute() else ROOT / path


@lru_cache
def get_settings() -> Settings:
    return Settings()
