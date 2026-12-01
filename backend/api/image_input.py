"""Server-side validation and preprocessing for uploaded food-label images."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from io import BytesIO

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from backend.services.image.preprocess import preprocess_image


MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
MAX_IMAGE_DIMENSION = 6_000
STORAGE_FULL_MAX_DIMENSION = 1_600
STORAGE_THUMB_MAX_DIMENSION = 320
ALLOWED_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png"}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class ImageInputError(ValueError):
    """Validation error safe to map to a client-visible upload error."""

    def __init__(self, message: str, category: str = "invalid_image") -> None:
        super().__init__(message)
        self.category = category


@dataclass(frozen=True)
class PreparedImage:
    """Validated, normalized image data passed to server-side OCR only."""

    filename: str
    mime_type: str
    image_bytes: bytes
    width: int
    height: int


@dataclass(frozen=True)
class StorageImageVariants:
    """EXIF-stripped, WebP-compressed full and thumbnail variants for storage."""

    full_bytes: bytes
    thumb_bytes: bytes
    mime_type: str
    width: int
    height: int
    sha256: str


def _open_validated_rgb_image(image_bytes: bytes) -> Image.Image:
    """Decode validated bytes, apply EXIF orientation, and return a clean RGB copy."""
    try:
        with Image.open(BytesIO(image_bytes)) as source:
            source.verify()
        with Image.open(BytesIO(image_bytes)) as source:
            if source.format not in ALLOWED_FORMATS:
                raise ImageInputError("Only JPEG and PNG image files are supported.", "unsupported_image")
            _validate_dimensions(*source.size)
            oriented = ImageOps.exif_transpose(source)
            if oriented.mode in ("RGBA", "LA") or (oriented.mode == "P" and "transparency" in oriented.info):
                rgba = oriented.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.split()[3])
                return canvas
            return oriented.convert("RGB")
    except ImageInputError:
        raise
    except UnidentifiedImageError as error:
        if not image_bytes.startswith(PNG_SIGNATURE):
            raise ImageInputError("Uploaded file is not a valid image.") from error
        decoded = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
        if decoded is None:
            raise ImageInputError("Uploaded file is not a valid image.") from error
        height, width = decoded.shape[:2]
        _validate_dimensions(width, height)
        return Image.fromarray(cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB))
    except (OSError, Image.DecompressionBombError) as error:
        raise ImageInputError("Uploaded file is not a valid image.") from error


def _encode_webp_variant(image: Image.Image, max_dimension: int, quality: int) -> tuple[bytes, int, int]:
    resampling = getattr(Image, "Resampling", Image).LANCZOS
    copy_img = image.copy()
    copy_img.thumbnail((max_dimension, max_dimension), resampling)
    # Build a fresh pixel-only Image so no EXIF, GPS, or ICC metadata survives.
    stripped = Image.frombytes("RGB", copy_img.size, copy_img.tobytes())
    buf = BytesIO()
    stripped.save(buf, format="WEBP", quality=quality, method=4)
    return buf.getvalue(), stripped.width, stripped.height


def prepare_storage_variants(image_bytes: bytes) -> StorageImageVariants:
    """Create EXIF-stripped WebP display and thumbnail variants for user storage."""
    if not image_bytes:
        raise ImageInputError("Uploaded image is empty.")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ImageInputError(f"Uploaded image exceeds the {MAX_IMAGE_BYTES // 1024 // 1024} MB limit.")

    rgb = _open_validated_rgb_image(image_bytes)
    full_bytes, full_w, full_h = _encode_webp_variant(rgb, STORAGE_FULL_MAX_DIMENSION, quality=82)
    thumb_bytes, _, _ = _encode_webp_variant(rgb, STORAGE_THUMB_MAX_DIMENSION, quality=75)
    return StorageImageVariants(
        full_bytes=full_bytes,
        thumb_bytes=thumb_bytes,
        mime_type="image/webp",
        width=full_w,
        height=full_h,
        sha256=hashlib.sha256(full_bytes).hexdigest(),
    )


def prepare_uploaded_image(filename: str | None, image_bytes: bytes) -> PreparedImage:
    """Validate an image and return preprocessed JPEG bytes for OCR.

    MIME types supplied by a browser are intentionally not trusted. Pillow verifies
    the actual bytes, and the output is always a normalized JPEG generated on the
    server. No image contents or secrets are sent to the frontend.
    """
    if not image_bytes:
        raise ImageInputError("Uploaded image is empty.")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ImageInputError(f"Uploaded image exceeds the {MAX_IMAGE_BYTES // 1024 // 1024} MB limit.")

    try:
        with Image.open(BytesIO(image_bytes)) as source:
            source.verify()
        with Image.open(BytesIO(image_bytes)) as source:
            image_format = source.format
            if image_format not in ALLOWED_FORMATS:
                raise ImageInputError("Only JPEG and PNG image files are supported.", "unsupported_image")
            _validate_dimensions(*source.size)
            processed = preprocess_image(source)
    except ImageInputError:
        raise
    except UnidentifiedImageError as error:
        if not image_bytes.startswith(PNG_SIGNATURE):
            raise ImageInputError("Uploaded file is not a valid image.") from error
        decoded = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
        if decoded is None:
            raise ImageInputError("Uploaded file is not a valid image.") from error
        height, width = decoded.shape[:2]
        _validate_dimensions(width, height)
        processed = preprocess_image(Image.fromarray(cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB)))
    except (OSError, Image.DecompressionBombError) as error:
        raise ImageInputError("Uploaded file is not a valid image.") from error

    output = BytesIO()
    processed.save(output, format="JPEG", quality=95)
    safe_filename = filename or "food-label.jpg"
    return PreparedImage(
        filename=safe_filename,
        mime_type="image/jpeg",
        image_bytes=output.getvalue(),
        width=processed.width,
        height=processed.height,
    )


def _validate_dimensions(width: int, height: int) -> None:
    if width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION:
        raise ImageInputError(
            f"Uploaded image exceeds the {MAX_IMAGE_DIMENSION}px dimension limit."
        )
    if width * height > MAX_IMAGE_PIXELS:
        raise ImageInputError(
            f"Uploaded image exceeds the {MAX_IMAGE_PIXELS:,}-pixel limit."
        )
