"""Validated file upload helper supporting local disk and Cloudinary free tier."""
from pathlib import Path
import uuid

from django.conf import settings
from django.core.files.storage import default_storage
from django.utils.html import escape
from PIL import Image, UnidentifiedImageError
from rest_framework.exceptions import ValidationError

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
RAW_EXTENSIONS = {".pdf", ".txt", ".csv", ".zip"}
ALLOWED_EXTENSIONS = IMAGE_EXTENSIONS | RAW_EXTENSIONS

PILLOW_FORMAT_MAP = {
    ".jpg": {"JPEG"},
    ".jpeg": {"JPEG"},
    ".png": {"PNG"},
    ".gif": {"GIF"},
    ".webp": {"WEBP"},
}


def validate_uploaded_file(uploaded_file) -> tuple[str, bool]:
    """Validate size, extension, and magic bytes/structure. Returns (ext, is_image)."""
    if uploaded_file is None:
        raise ValidationError({"file": "No file was provided."})

    max_bytes = getattr(settings, "MAX_UPLOAD_SIZE_BYTES", 5 * 1024 * 1024)
    if uploaded_file.size == 0:
        raise ValidationError({"file": "Uploaded file is empty."})
    if uploaded_file.size > max_bytes:
        raise ValidationError(
            {"file": f"File exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB."}
        )

    ext = Path(uploaded_file.name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValidationError(
            {
                "file": (
                    f"Unsupported file type '{ext or 'none'}'. "
                    f"Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
                )
            }
        )

    is_image = ext in IMAGE_EXTENSIONS
    if is_image:
        try:
            with Image.open(uploaded_file) as img:
                img.verify()
                detected_format = (img.format or "").upper()
            if detected_format not in PILLOW_FORMAT_MAP[ext]:
                raise ValidationError({"file": "Image file content does not match its extension."})
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise ValidationError({"file": "Uploaded file is not a valid image."}) from exc
        finally:
            uploaded_file.seek(0)
    else:
        header = uploaded_file.read(4096)
        uploaded_file.seek(0)
        if ext == ".pdf" and not header.startswith(b"%PDF-"):
            raise ValidationError({"file": "Invalid PDF file signature."})
        elif ext == ".zip" and not header.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            raise ValidationError({"file": "Invalid ZIP archive signature."})
        elif ext in {".txt", ".csv"}:
            if b"\x00" in header:
                raise ValidationError({"file": "Binary content is not allowed in text/CSV uploads."})
            try:
                header.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValidationError({"file": "Text/CSV file must be valid UTF-8."}) from exc

    return ext, is_image


def save_uploaded_file(uploaded_file) -> dict:
    """Validate and store upload in Cloudinary (prod) or local MEDIA_ROOT (dev)."""
    ext, is_image = validate_uploaded_file(uploaded_file)
    safe_key = f"chat_uploads/{uuid.uuid4().hex}{ext}"

    if getattr(settings, "CLOUDINARY_URL", "") and not is_image:
        # MediaCloudinaryStorage rejects non-images; RawMediaCloudinaryStorage handles PDFs/zips/text.
        from cloudinary_storage.storage import RawMediaCloudinaryStorage

        storage = RawMediaCloudinaryStorage()
    else:
        storage = default_storage

    saved_path = storage.save(safe_key, uploaded_file)
    file_url = storage.url(saved_path)

    return {
        "file_url": file_url,
        "file_name": escape(Path(uploaded_file.name).name),
        "is_image": is_image,
        "size": uploaded_file.size,
    }
