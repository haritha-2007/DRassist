"""Separate trained binary validation of retinal fundus versus non-retinal images.

The model contract is configured explicitly:
- sigmoid: flattened output[0] is the retinal probability.
- softmax: flattened output[RETINAL_VALIDATOR_RETINAL_CLASS_INDEX] is retinal.

RETINAL_VALIDATOR_RETINAL_CLASS_INDEX must match the class index used during
binary model training and must not be assumed to be index 1.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import numpy as np
import tensorflow as tf
from PIL import Image, UnidentifiedImageError

from app.config import get_settings

logger = logging.getLogger("drassist")

INVALID_IMAGE_MESSAGE = (
    "Invalid Image! Please upload a valid retinal fundus image "
    "for diabetic retinopathy screening."
)
VALIDATION_UNAVAILABLE_MESSAGE = (
    "Retinal image validation cannot be performed because the trained "
    "retinal validator model is unavailable."
)


class RetinalValidationUnavailable(RuntimeError):
    pass


class InvalidRetinalImage(ValueError):
    pass


_model = None
_lock = threading.Lock()


def _validator_file() -> Path:
    return get_settings().retinal_validator_file


def load_validator() -> tf.keras.Model:
    global _model
    if _model is not None:
        return _model
    with _lock:
        if _model is not None:
            return _model
        path = _validator_file()
        if not path.exists():
            raise RetinalValidationUnavailable(
                f"{VALIDATION_UNAVAILABLE_MESSAGE} Configured path: {path}"
            )
        try:
            _model = tf.keras.models.load_model(path)
        except Exception as exc:
            raise RetinalValidationUnavailable(
                f"{VALIDATION_UNAVAILABLE_MESSAGE} The configured model could not be loaded."
            ) from exc
        input_shape = getattr(_model, "input_shape", None)
        output_shape = getattr(_model, "output_shape", None)
        if input_shape not in ((None, 224, 224, 3), (1, 224, 224, 3)):
            raise RetinalValidationUnavailable(
                f"{VALIDATION_UNAVAILABLE_MESSAGE} "
                f"Expected input shape (None, 224, 224, 3), received {input_shape}."
            )
        if output_shape not in ((None, 1), (1, 1)):
            raise RetinalValidationUnavailable(
                f"{VALIDATION_UNAVAILABLE_MESSAGE} "
                f"Expected sigmoid output shape (None, 1), received {output_shape}."
            )
        logger.info("Loaded retinal validator from %s", path)
        return _model


def validator_loaded() -> bool:
    try:
        load_validator()
        return True
    except RetinalValidationUnavailable:
        return False


def _retinal_probability(
    output: np.ndarray,
    output_format: str,
    retinal_class_index: int,
) -> float:
    values = np.asarray(output, dtype=np.float64).reshape(-1)
    format_name = output_format.strip().lower()

    if format_name == "sigmoid":
        if len(values) != 1:
            raise RetinalValidationUnavailable(
                f"{VALIDATION_UNAVAILABLE_MESSAGE} "
                "Sigmoid output must contain exactly one probability."
            )
        return float(values[0])

    if format_name == "softmax":
        if retinal_class_index < 0 or retinal_class_index >= len(values):
            raise RetinalValidationUnavailable(
                f"{VALIDATION_UNAVAILABLE_MESSAGE} "
                "Retinal class index is outside the softmax output."
            )
        return float(values[retinal_class_index])

    raise RetinalValidationUnavailable(
        f"{VALIDATION_UNAVAILABLE_MESSAGE} "
        f"Unsupported retinal validator output format: {output_format}"
    )


def validate_retinal_image(image_path: str | Path) -> dict:
    """Validate an already uploaded image. Never changes the existing DR pipeline."""
    path = Path(image_path)
    if not path.exists():
        raise InvalidRetinalImage(INVALID_IMAGE_MESSAGE)

    try:
        with Image.open(path) as image:
            image.verify()
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        raise InvalidRetinalImage(INVALID_IMAGE_MESSAGE) from exc

    model = load_validator()
    settings = get_settings()
    size = settings.retinal_validator_img_size
    image = tf.keras.utils.load_img(path, target_size=(size, size))
    array = tf.keras.utils.img_to_array(image)
    array = tf.keras.applications.mobilenet_v2.preprocess_input(array)
    batch = np.expand_dims(array, axis=0)

    try:
        output = np.asarray(model.predict(batch, verbose=0))
    except Exception as exc:
        raise RetinalValidationUnavailable(
            f"{VALIDATION_UNAVAILABLE_MESSAGE} The configured model failed during inference."
        ) from exc

    if output.size == 0:
        raise RetinalValidationUnavailable(
            f"{VALIDATION_UNAVAILABLE_MESSAGE} The configured model returned no result."
        )

    probability = _retinal_probability(
        output,
        settings.retinal_validator_output_format,
        settings.retinal_validator_retinal_class_index,
    )
    probability = min(max(probability, 0.0), 1.0)
    is_retinal = probability >= settings.retinal_validator_threshold
    if not is_retinal:
        raise InvalidRetinalImage(INVALID_IMAGE_MESSAGE)

    return {
        "is_retinal": True,
        "confidence": round(probability, 6),
        "threshold": round(settings.retinal_validator_threshold, 6),
    }
