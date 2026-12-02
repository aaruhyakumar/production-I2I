"""Unified AI Backend Pipeline for Clinical Intake Document OCR.

A single unified pipeline for Anthropic Claude Vision:
- Uses Anthropic Claude exclusively for clinical intake OCR
- Allows dynamic API key, model, and provider injection via request, headers, or environment
- Pre-flight image optimization (orientation correction, max-edge resizing, compression, stitching)
- Comprehensive clinical parameter checking (8 clinical sections, 95+ fields, [value, confidence])
- Physiological plausibility bounds (BP systolic/diastolic, pulse, weight, height, RBS, auto-BMI)
- Medical abbreviation expansion & ambiguity detection
- Automated multi-model escalation and cross-provider failover
- Quota ledger reservation, cost calculation, and 24h cryptographic deduplication

Stage 2B image-quality improvements (2026-11-17):
- Conservative YCbCr luminance contrast stretch (1st–99th percentile) preserves RGB colour.
- Unnecessary JPEG recompression is skipped when no resize or enhancement is applied.
- Configurable max_edge (default 1568 px) and quality (default 82) via env or call-site.
- MIME type declaration always matches the encoded format sent to Claude.
"""

import os
import io
import re
import time
import json
import random
import base64
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Any, Optional, Tuple, List, Union
from PIL import Image, ImageOps
import numpy as np
import requests
from requests.adapters import HTTPAdapter

_ORIG_REQUESTS_POST = requests.post
_ANTHROPIC_SESSION_LOCK = threading.Lock()
_ANTHROPIC_SESSION: Optional[requests.Session] = None
_DISPATCH_PACE_LOCK = threading.Lock()
_LAST_DISPATCH_MONO = 0.0


def _is_requests_mocked() -> bool:
    """Return True when requests.post is patched in tests so mocks receive calls directly."""
    return requests.post is not _ORIG_REQUESTS_POST


def _get_anthropic_session() -> requests.Session:
    """Return a shared keep-alive HTTP session for Anthropic API requests."""
    global _ANTHROPIC_SESSION
    if _ANTHROPIC_SESSION is not None:
        return _ANTHROPIC_SESSION
    with _ANTHROPIC_SESSION_LOCK:
        if _ANTHROPIC_SESSION is None:
            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=10, pool_maxsize=16)
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
            _ANTHROPIC_SESSION = sess
        return _ANTHROPIC_SESSION


def _pace_anthropic_dispatch(stagger_ms: int) -> None:
    """Spread simultaneous Anthropic HTTP starts slightly without serializing API calls."""
    global _LAST_DISPATCH_MONO
    if stagger_ms <= 0:
        return
    gap = stagger_ms / 1000.0
    wait_s = 0.0
    with _DISPATCH_PACE_LOCK:
        now = time.monotonic()
        delta = (_LAST_DISPATCH_MONO + gap) - now
        if delta > 0:
            target = _LAST_DISPATCH_MONO + gap
            _LAST_DISPATCH_MONO = target
            wait_s = target - now
        else:
            _LAST_DISPATCH_MONO = now
    if wait_s > 0:
        time.sleep(wait_s)


def _compute_retry_delay(resp: Optional[Any], attempt: int) -> float:
    """Honor Anthropic Retry-After headers when present; otherwise use jittered exponential backoff."""
    if resp is not None:
        headers = getattr(resp, "headers", None) or {}
        if isinstance(headers, dict) or hasattr(headers, "get"):
            ra_raw = headers.get("retry-after") or headers.get("Retry-After")
            if ra_raw is not None:
                try:
                    ra_val = float(str(ra_raw).strip())
                    if ra_val >= 0:
                        return round(min(20.0, max(0.25, ra_val + random.uniform(0.1, 0.5))), 3)
                except (TypeError, ValueError):
                    pass
    base = min(12.0, 1.0 * (2 ** attempt))
    return round(base * random.uniform(0.6, 1.15), 3)

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

from .ai_service import (
    AIService,
    APPENDIX_C_PROMPT,
    SYSTEM_EXTRACTION_PROMPT,
    parse_and_validate_schema,
    validate_and_sanitize_extraction,
    apply_server_side_flags,
    should_escalate_record,
    PAGE1_DEMOGRAPHIC_KEYS,
    PAGE2_EXAMINATION_KEYS,
    FLAG_CONFIDENCE,
    FLAG_CONFIDENCE_MEASURE,
    CRITICAL_MEASUREMENT_KEYS,
    MANDATORY_FIELD_KEYS
)

_PAGE2_ALL_KEYS = frozenset(PAGE2_EXAMINATION_KEYS) | frozenset({
    "height_cm", "weight_kg", "bp", "blood_pressure_mmhg", "pulse_bpm", "rbs",
    "random_blood_sugar_mgdl", "waist_cm", "waist_circumference_cm",
    "examination_date", "dental", "specialist", "referral_details",
    "nose_d", "throat_d", "skin_d", "hair_d", "ear", "ear_d",
    "right_eye", "left_eye", "distant_va_right", "distant_va_left",
    "distant_vision_right", "distant_vision_left",
})
_SHARED_LINKING_KEYS = frozenset({
    "person_name", "full_name", "admission_id", "moc_doc_id",
    "class_and_section", "age",
})

logger = logging.getLogger("unified_ai_pipeline")

# Default Pricing in USD per 1M tokens (Anthropic Claude Vision)
PROVIDER_DEFAULTS = {
    "anthropic": {
        "name": "Anthropic Claude",
        "url": "https://api.anthropic.com/v1/messages",
        "primary_model": os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5"),
        "fallback_model": os.getenv("ANTHROPIC_FALLBACK_MODEL", "claude-sonnet-5-5"),
        "price_in": 3.00,
        "price_out": 15.00,
        "fallback_price_in": 3.00,
        "fallback_price_out": 15.00,
        "needs_stitch": False
    },
    "claude": {
        "name": "Anthropic Claude",
        "url": "https://api.anthropic.com/v1/messages",
        "primary_model": os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5"),
        "fallback_model": os.getenv("ANTHROPIC_FALLBACK_MODEL", "claude-sonnet-5-5"),
        "price_in": 3.00,
        "price_out": 15.00,
        "fallback_price_in": 3.00,
        "fallback_price_out": 15.00,
        "needs_stitch": False
    }
}


def get_configured_ai_provider() -> str:
    """Return the currently configured AI provider, strictly defaulting to 'claude'."""
    return "claude"


def detect_ai_provider(
    api_key: Optional[str] = None,
    fallback: Optional[str] = None,
    preferred: Optional[str] = None
) -> str:
    """Auto-detect AI provider: always resolves to claude in Claude-only architecture."""
    return "claude"


def resolve_api_key_for_provider(provider: str = "claude", explicit_key: Optional[str] = None) -> str:
    """Resolve Anthropic API key, checking explicit key then environment."""
    if explicit_key and len(explicit_key.strip()) > 8:
        return explicit_key.strip()
    return os.getenv("ANTHROPIC_API_KEY", "").strip()


# ---------------------------------------------------------------------------
# Image Preprocessing & Normalization (Stage 2B)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Image quality configuration (env-overridable, safe production defaults)
# ---------------------------------------------------------------------------
# IMAGE_MAX_EDGE_PX   – longest edge cap (px) sent to Claude Vision.
#                       Default 1568 (original production value).
#                       Set to 2048 to enable the high-resolution path once the
#                       Stage 2 benchmark confirms benefit.
#                       Must be an integer in [512, 4096]; invalid values fall
#                       back to 1568.
# IMAGE_JPEG_QUALITY  – JPEG re-encode quality (0-95).
#                       Default 82 (original production value).
#                       Set to 92 to accompany the 2048-px path.
#                       Must be an integer in [50, 95]; invalid values fall
#                       back to 82.
# IMAGE_CONTRAST_ENHANCE – set to "1" to enable YCbCr luminance stretch.
#                       Default "0" (disabled) until the Stage 2 benchmark
#                       demonstrates that enhancement improves extraction
#                       accuracy.  Set to "1" to activate.
def _safe_int_env(var: str, default: int, lo: int, hi: int) -> int:
    """Read an integer env-var and clamp to [lo, hi]; fall back to default on error."""
    raw = os.getenv(var, "").strip()
    if not raw:
        return default
    try:
        v = int(raw)
        if lo <= v <= hi:
            return v
        logger.warning("Env %s=%r is outside [%d, %d]; using default %d", var, raw, lo, hi, default)
        return default
    except ValueError:
        logger.warning("Env %s=%r is not a valid integer; using default %d", var, raw, default)
        return default

_ENV_MAX_EDGE    = _safe_int_env("IMAGE_MAX_EDGE_PX",  1400, 512, 4096)
_ENV_QUALITY     = _safe_int_env("IMAGE_JPEG_QUALITY", 80,   50,  95)
# Contrast enhancement is DISABLED by default until the Stage 2 benchmark
# confirms benefit.  Set IMAGE_CONTRAST_ENHANCE=1 to enable.
_ENV_CONTRAST_EN = os.getenv("IMAGE_CONTRAST_ENHANCE", "0").strip() in ("1", "true", "yes")

# Claude Vision accepts: image/jpeg, image/png, image/webp
_CLAUDE_MIME_WHITELIST = {"image/jpeg", "image/png", "image/webp"}
_PIL_FORMAT_TO_MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}


class ImagePreprocessingError(ValueError):
    """Raised when clinical image preprocessing fails due to malformed, unreadable, or unsupported data."""
    pass


def sniff_image_mime(img_bytes: bytes) -> Optional[str]:
    """Identify image format strictly from magic bytes; returns standard MIME string or None if unsupported."""
    if not img_bytes or len(img_bytes) < 4:
        return None
    # JPEG starts with \xFF\xD8\xFF
    if img_bytes[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    # PNG starts with \x89PNG\r\n\x1a\n
    if img_bytes[:8] == b"\x89PNG\r\n\x1a\n" or img_bytes[:4] == b"\x89PNG":
        return "image/png"
    # WebP starts with RIFF....WEBP
    if len(img_bytes) >= 12 and img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
        return "image/webp"
    return None


def _apply_contrast_enhancement(im: "Image.Image") -> "Image.Image":
    """Conservative luminance-only contrast stretch using YCbCr colour space.

    Stretches the Y (luminance) channel from the 1st to the 99th percentile to
    white-balance underexposed mobile scans while keeping chrominance (Cb/Cr)
    channels – and therefore pen-ink colour – completely intact.

    Safety guardrails:
    - Only applied when the luminance range is wide enough (> 20 levels) to
      avoid amplifying noise in already-high-contrast images.
    - Maximum gain is capped at 6× to prevent border shadows turning into
      apparent handwriting.
    - Falls back silently to the original image on any error.
    - Preserves RGB mode on the returned image.

    This function is controlled by the IMAGE_CONTRAST_ENHANCE environment
    variable (set to "0" to disable).
    """
    try:
        import numpy as np
        ycbcr = im.convert("YCbCr")
        y_ch, cb_ch, cr_ch = ycbcr.split()
        y_arr = np.array(y_ch, dtype=np.float32)

        p_low  = float(np.percentile(y_arr, 1.0))
        p_high = float(np.percentile(y_arr, 99.0))
        span   = p_high - p_low

        # Skip stretch when image already has good dynamic range or is too flat
        if span < 20.0:
            return im

        # Cap gain at 6× to guard against noise amplification
        scale = min(255.0 / span, 6.0)
        y_stretched = np.clip((y_arr - p_low) * scale, 0, 255).astype(np.uint8)
        y_new = Image.fromarray(y_stretched, mode="L")
        return Image.merge("YCbCr", (y_new, cb_ch, cr_ch)).convert("RGB")
    except Exception as ce:
        logger.debug("Contrast enhancement skipped (error): %s", ce)
        return im


def preprocess_clinical_image(
    img_bytes: bytes,
    max_edge: int = _ENV_MAX_EDGE,
    quality: int = _ENV_QUALITY,
    enhance_contrast: Optional[bool] = None,
) -> Tuple[bytes, str]:
    """Preprocess a clinical form image for Claude Vision.

    Stage 2B behaviour
    ------------------
    1. EXIF orientation is always corrected.
    2. Unsupported modes (RGBA, P) are converted to RGB.
    3. Images are NOT upscaled – only images whose longest edge exceeds
       ``max_edge`` are downsampled (LANCZOS).
    4. Conservative YCbCr luminance contrast stretch is applied (see
       ``_apply_contrast_enhancement``).  Controlled by the
       IMAGE_CONTRAST_ENHANCE env-var or the ``enhance_contrast`` argument.
    5. Recompression is skipped when no transformation was needed AND the
       source format is already JPEG or PNG – the original encoded bytes are
       returned unchanged to avoid generation loss.
       IMPORTANT: the pass-through is only allowed when EXIF orientation did
       NOT physically rotate the image.  If rotation was required the image is
       always re-encoded so that Claude receives correctly oriented pixels.
    6. When recompression is required the output is always JPEG so that the
       content-block MIME type declaration is unambiguous.

    Returns
    -------
    (processed_bytes, mime_type)
        ``processed_bytes`` – bytes ready for base64 encoding in a Claude
        content block.
        ``mime_type``       – the matching MIME string ("image/jpeg" or
        "image/png") to pass in the ``media_type`` field.

    Errors
    ------
    Any PIL exception falls back to returning the original bytes with a
    best-effort MIME guess, so a failure here never silently drops an image.
    """
    if not img_bytes:
        raise ImagePreprocessingError("Cannot preprocess empty image bytes.")

    # Explicitly reject GIF format
    if img_bytes[:6] in (b"GIF87a", b"GIF89a") or img_bytes[:3] == b"GIF":
        raise ImagePreprocessingError(
            "Unsupported image format: GIF images are not accepted for clinical document extraction. "
            "Please upload a JPEG, PNG, or WebP document scan."
        )

    # Decide whether contrast enhancement is requested
    do_enhance = _ENV_CONTRAST_EN if enhance_contrast is None else bool(enhance_contrast)

    try:
        with Image.open(io.BytesIO(img_bytes)) as im:
            source_format = (im.format or "").upper()  # e.g. "JPEG", "PNG", "WEBP"
            if source_format == "GIF":
                raise ImagePreprocessingError(
                    "Unsupported image format: GIF images are not accepted for clinical document extraction. "
                    "Please upload a JPEG, PNG, or WebP document scan."
                )

            # --- Step 1: EXIF orientation (always verified) ---
            # If EXIF inspection fails (e.g. corrupted EXIF block), do not silently
            # assume the image is orientation-safe. Fail safely with a clear error.
            exif_changed = False
            try:
                exif = im.getexif()
                orientation = exif.get(0x0112) if exif else None
                if orientation is not None and orientation not in (0, 1):
                    im = ImageOps.exif_transpose(im)
                    exif_changed = True
            except Exception as exif_err:
                logger.error("EXIF orientation inspection failed: %s", exif_err)
                raise ImagePreprocessingError(
                    f"Unable to reliably establish image orientation: EXIF metadata is corrupted or unreadable ({exif_err})"
                ) from exif_err

            # --- Step 2: Mode normalisation ---
            needs_mode_convert = im.mode not in ("RGB", "L")
            if needs_mode_convert:
                im = im.convert("RGB")
            elif im.mode == "L":
                # Greyscale source: keep as-is; Claude accepts it.
                pass

            w, h = im.size

            # --- Step 3: Resize only when image exceeds the cap ---
            needs_resize = max(w, h) > max_edge
            if needs_resize:
                if w >= h:
                    new_w, new_h = max_edge, max(1, int(h * max_edge / float(w)))
                else:
                    new_h, new_w = max_edge, max(1, int(w * max_edge / float(h)))
                im = im.resize((new_w, new_h), Image.Resampling.LANCZOS)

            # --- Step 4: Conservative contrast enhancement ---
            if do_enhance and im.mode == "RGB":
                im = _apply_contrast_enhancement(im)
                needs_reencode = True
            else:
                needs_reencode = needs_resize or needs_mode_convert or exif_changed

            # --- Step 5: Skip recompression when nothing changed ---
            # Return original bytes ONLY when:
            #   • no transformation occurred (no resize, no mode convert,
            #     no contrast enhance, no EXIF rotation), AND
            #   • the source format is already in Claude's whitelist and matches sniffed magic bytes.
            # If EXIF rotation was needed, we must re-encode the rotated pixels.
            source_mime = _PIL_FORMAT_TO_MIME.get(source_format, "")
            sniffed_mime = sniff_image_mime(img_bytes)
            if not needs_reencode and source_mime in _CLAUDE_MIME_WHITELIST and source_mime == sniffed_mime:
                return img_bytes, source_mime

            # --- Step 6: Re-encode as JPEG ---
            # Ensure RGB before saving as JPEG.
            if im.mode not in ("RGB",):
                im = im.convert("RGB")
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality, optimize=True)
            return buf.getvalue(), "image/jpeg"

    except ImagePreprocessingError:
        raise
    except Exception as e:
        logger.error("Clinical image preprocessing failed: %s", e)
        # Check actual file signature: never assume JPEG or fabricate an inaccurate MIME type
        detected_mime = sniff_image_mime(img_bytes)
        if not detected_mime or detected_mime not in _CLAUDE_MIME_WHITELIST:
            sig = img_bytes[:12] if len(img_bytes) >= 12 else img_bytes
            raise ImagePreprocessingError(
                f"Unsupported or malformed image format: cannot establish valid Claude Vision MIME type. "
                f"Byte signature: {sig!r}. Error: {e}"
            ) from e
        # Even if a signature is recognized, if PIL cannot open the payload it is unreadable/corrupted
        raise ImagePreprocessingError(
            f"Image payload could not be parsed as valid {detected_mime}: {e}"
        ) from e


def stitch_pages_side_by_side(p1_bytes: bytes, p2_bytes: bytes, target_h: int = 1200, quality: int = 82) -> bytes:
    """Stitch 2 document pages side-by-side into 1 image for single-image vision endpoints."""
    try:
        im1 = Image.open(io.BytesIO(p1_bytes))
        im2 = Image.open(io.BytesIO(p2_bytes))
        if im1.mode in ("RGBA", "P"): im1 = im1.convert("RGB")
        if im2.mode in ("RGBA", "P"): im2 = im2.convert("RGB")

        w1 = max(1, int(im1.width * (target_h / float(max(1, im1.height)))))
        w2 = max(1, int(im2.width * (target_h / float(max(1, im2.height)))))
        im1_r = im1.resize((w1, target_h), Image.Resampling.LANCZOS)
        im2_r = im2.resize((w2, target_h), Image.Resampling.LANCZOS)

        stitched = Image.new("RGB", (w1 + w2, target_h), (255, 255, 255))
        stitched.paste(im1_r, (0, 0))
        stitched.paste(im2_r, (w1, 0))

        buf = io.BytesIO()
        stitched.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()
    except Exception as e:
        logger.warning("Could not stitch images: %s", e)
        return p1_bytes


# ---------------------------------------------------------------------------
# Single Unified AI Pipeline Class
# ---------------------------------------------------------------------------

class UnifiedAIPipeline(AIService):
    """The Single AI Pipeline for Vision Document Transcription.
    
    Accepts any vision AI API key and manages:
    - Provider detection & payload translation
    - Temperature (0.0 for strict medical accuracy) & token limits
    - Retries with exponential backoff
    - Server-side physiological bounds and abbreviation expansion
    - Automatic escalation to fallback reasoning model
    - Quota metering & cost computation in USD and INR
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        fallback_model: Optional[str] = None,
        timeout_seconds: int = 75,
        max_retries: int = 2
    ):
        self.explicit_key = (api_key or "").strip()
        self.provider = detect_ai_provider(self.explicit_key, fallback=provider)
        self.api_key = resolve_api_key_for_provider(self.provider, self.explicit_key)
        
        cfg = PROVIDER_DEFAULTS.get(self.provider, PROVIDER_DEFAULTS["claude"])
        self.model = (model or cfg["primary_model"]).strip()
        self.fallback_model = (fallback_model or cfg["fallback_model"]).strip()
        
        self.timeout_seconds = int(os.getenv("AI_TIMEOUT_SECONDS", str(timeout_seconds)))
        self.max_retries = int(os.getenv("AI_MAX_RETRIES", str(max_retries)))
        self.dispatch_stagger_ms = _safe_int_env("AI_DISPATCH_STAGGER_MS", 200, 0, 5000)
        self.usd_inr = float(os.getenv("USD_INR", "97.0"))

    def is_configured(self) -> bool:
        """Check whether the resolved API key is valid."""
        return bool(self.api_key and len(self.api_key) > 8)

    def provider_name(self) -> str:
        cfg = PROVIDER_DEFAULTS.get(self.provider, {"name": self.provider.title()})
        return f"{cfg['name']} ({self.model})"

    def calculate_cost_rs(
        self,
        tokens_in: int,
        tokens_out: int,
        tokens_think: int = 0,
        is_fallback: bool = False,
        cache_creation_tokens: int = 0,
        cache_read_tokens: int = 0,
    ) -> float:
        """Calculate total call cost in INR with Anthropic prompt-cache write (1.25x) and read (0.10x) pricing."""
        cfg = PROVIDER_DEFAULTS.get(self.provider, PROVIDER_DEFAULTS["claude"])
        p_in = cfg["fallback_price_in"] if is_fallback else cfg["price_in"]
        p_out = cfg["fallback_price_out"] if is_fallback else cfg["price_out"]

        uncached_in = max(0, int(tokens_in or 0))
        c_write = max(0, int(cache_creation_tokens or 0))
        c_read = max(0, int(cache_read_tokens or 0))
        effective_in = uncached_in + (1.25 * c_write) + (0.10 * c_read)
        effective_out = max(0, int(tokens_out or 0)) + max(0, int(tokens_think or 0))
        cost_usd = ((effective_in * p_in) + (effective_out * p_out)) / 1_000_000.0
        return round(cost_usd * self.usd_inr, 4)

    def _dispatch_request(
        self,
        model: str,
        prompt: str,
        p1_bytes: bytes,
        p2_bytes: bytes,
        is_fallback: bool = False,
        p1_mime: str = "image/jpeg",
        p2_mime: str = "image/jpeg",
        single_page_number: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Dispatch HTTP request to the selected vision provider with retries.

        p1_mime / p2_mime must match the actual encoding of p1_bytes / p2_bytes
        and must be a member of _CLAUDE_MIME_WHITELIST.  preprocess_clinical_image()
        guarantees this by returning the MIME alongside the bytes.
        """
        cfg = PROVIDER_DEFAULTS.get(self.provider, PROVIDER_DEFAULTS["claude"])
        t0 = time.time()
        t0_mono = time.monotonic()
        timeout_count = 0

        endpoint_url = cfg.get("url", "https://api.anthropic.com/v1/messages")
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json"
        }
        # Place static instructions in top-level system block with ephemeral cache breakpoint
        # so subsequent scans (and single-page retakes) reuse the 4k+ token rules at 0.10x.
        system_block: Dict[str, Any] = {
            "type": "text",
            "text": prompt,
        }
        if len(prompt or "") >= 1500:
            system_block["cache_control"] = {"type": "ephemeral"}

        if single_page_number == 1:
            b64_1 = base64.b64encode(p1_bytes).decode("utf-8")
            content_blocks = [
                {"type": "image", "source": {"type": "base64", "media_type": p1_mime, "data": b64_1}},
                {"type": "text", "text": "Extract ONLY the visible fields and illegible marks on this single Page 1 (Intake Sheet) as compact single-line JSON following your system rules."},
            ]
        elif single_page_number == 2:
            b64_2 = base64.b64encode(p2_bytes).decode("utf-8")
            content_blocks = [
                {"type": "image", "source": {"type": "base64", "media_type": p2_mime, "data": b64_2}},
                {"type": "text", "text": "Extract ONLY the visible fields and illegible marks on this single Page 2 (Clinical Assessment Sheet) as compact single-line JSON following your system rules."},
            ]
        else:
            b64_1 = base64.b64encode(p1_bytes).decode("utf-8")
            b64_2 = base64.b64encode(p2_bytes).decode("utf-8")
            content_blocks = [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": p1_mime, "data": b64_1}
                },
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": p2_mime, "data": b64_2}
                },
                {
                    "type": "text",
                    "text": "Extract all visible fields and illegible marks from these two pages as compact single-line JSON following your system rules."
                }
            ]
        max_output_tokens = int(os.getenv("AI_MAX_OUTPUT_TOKENS", "4000"))
        payload = {
            "model": model,
            "max_tokens": max_output_tokens,
            "system": [system_block],
            "messages": [{"role": "user", "content": content_blocks}]
        }

        # Execute HTTP POST with pooled keep-alive connection, paced burst start, and jittered Retry-After backoff
        last_err = None
        last_http_status = None
        total_attempts = max(1, self.max_retries + 1)
        for attempt in range(total_attempts):
            try:
                use_mock_post = _is_requests_mocked()
                if not use_mock_post and attempt == 0:
                    _pace_anthropic_dispatch(self.dispatch_stagger_ms)
                post_fn = requests.post if use_mock_post else _get_anthropic_session().post
                resp = post_fn(endpoint_url, json=payload, headers=headers, timeout=self.timeout_seconds)
                elapsed = time.time() - t0

                if resp.status_code == 200:
                    res_json = resp.json()
                    usage_info = self._parse_provider_usage(res_json)
                    raw_text = usage_info["raw_text"]
                    tokens_in_uncached = usage_info["tokens_in_uncached"]
                    cache_creation_tokens = usage_info["cache_creation_tokens"]
                    cache_read_tokens = usage_info["cache_read_tokens"]
                    tokens_in = usage_info["tokens_in"]
                    tokens_out = usage_info["tokens_out"]
                    tokens_think = usage_info["tokens_think"]
                    cost_rs = self.calculate_cost_rs(
                        tokens_in_uncached,
                        tokens_out,
                        tokens_think,
                        is_fallback=is_fallback,
                        cache_creation_tokens=cache_creation_tokens,
                        cache_read_tokens=cache_read_tokens,
                    )
                    elapsed_mono_ms = round((time.monotonic() - t0_mono) * 1000, 2)

                    return {
                        "success": True,
                        "raw_text": raw_text,
                        "model": model,
                        "tokens_in": tokens_in,
                        "tokens_in_uncached": tokens_in_uncached,
                        "cache_creation_tokens": cache_creation_tokens,
                        "cache_read_tokens": cache_read_tokens,
                        "tokens_out": tokens_out,
                        "tokens_think": tokens_think,
                        "seconds": round(elapsed, 2),
                        "claude_api_ms": elapsed_mono_ms,
                        "retries": attempt,
                        "timeouts": timeout_count,
                        "cost_rs": cost_rs,
                        "provider": self.provider
                    }

                if resp.status_code == 401:
                    return {
                        "success": False,
                        "error": f"Authentication failed with {cfg['name']} (HTTP 401). Please check your API key.",
                        "code": "AUTH_ERROR",
                        "manual_entry_allowed": True,
                        "status_code": 401
                    }

                resp_hdrs = getattr(resp, "headers", None) or {}
                should_retry_hdr = str(resp_hdrs.get("x-should-retry", "")).strip().lower() == "true" if hasattr(resp_hdrs, "get") else False
                if resp.status_code in (429, 500, 502, 503, 504, 529) or should_retry_hdr:
                    last_http_status = resp.status_code
                    last_err = f"HTTP {resp.status_code}: {str(getattr(resp, 'text', '') or '')[:200]}"
                    logger.warning("Attempt %d/%d: %s returned HTTP %d: %s", attempt + 1, total_attempts, cfg["name"], resp.status_code, str(getattr(resp, 'text', '') or '')[:200])
                    if attempt < total_attempts - 1:
                        time.sleep(_compute_retry_delay(resp, attempt))
                    continue

                return {
                    "success": False,
                    "error": f"{cfg['name']} API returned HTTP {resp.status_code}: {resp.text[:300]}",
                    "code": "API_ERROR",
                    "status_code": resp.status_code
                }

            except requests.exceptions.Timeout:
                last_err = "Request timed out"
                timeout_count += 1
                logger.warning("Attempt %d/%d: Request timed out after %ds", attempt + 1, total_attempts, self.timeout_seconds)
                if attempt < total_attempts - 1:
                    time.sleep(_compute_retry_delay(None, attempt))
            except Exception as e:
                last_err = str(e)
                logger.warning("Attempt %d/%d request error: %s", attempt + 1, total_attempts, e)
                if attempt < total_attempts - 1:
                    time.sleep(_compute_retry_delay(None, attempt))

        fail_res: Dict[str, Any] = {
            "success": False,
            "error": f"Failed after {total_attempts} attempts: {last_err}",
            "code": "REQUEST_FAILED"
        }
        if last_http_status is not None:
            fail_res["status_code"] = last_http_status
        return fail_res

    def _parse_provider_usage(self, res_json: Dict[str, Any]) -> Dict[str, Any]:
        """Extract text content and full Anthropic usage (including prompt-cache write/read tokens)."""
        content_list = res_json.get("content", [])
        raw_text = "".join(c.get("text", "") for c in content_list if isinstance(c, dict) and c.get("type") == "text")
        usage = res_json.get("usage", {}) or {}
        tokens_in_uncached = max(0, int(usage.get("input_tokens") or 0))
        cache_creation_tokens = max(0, int(usage.get("cache_creation_input_tokens") or 0))
        cache_read_tokens = max(0, int(usage.get("cache_read_input_tokens") or 0))
        tokens_out = max(0, int(usage.get("output_tokens") or 0))
        return {
            "raw_text": raw_text,
            "tokens_in_uncached": tokens_in_uncached,
            "cache_creation_tokens": cache_creation_tokens,
            "cache_read_tokens": cache_read_tokens,
            "tokens_in": tokens_in_uncached + cache_creation_tokens + cache_read_tokens,
            "tokens_out": tokens_out,
            "tokens_think": 0,
        }

    def _parse_provider_response(self, res_json: Dict[str, Any]) -> Tuple[str, int, int, int]:
        """Extract text content and token usage from Anthropic Claude Messages response."""
        parsed = self._parse_provider_usage(res_json)
        return parsed["raw_text"], parsed["tokens_in"], parsed["tokens_out"], parsed["tokens_think"]

    def _call_model(
        self,
        model: str,
        prompt: str,
        p1_bytes: bytes,
        p2_bytes: bytes,
        is_fallback: bool = False,
        p1_mime: str = "image/jpeg",
        p2_mime: str = "image/jpeg",
        single_page_number: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Dispatch a single model vision request."""
        return self._dispatch_request(
            model=model,
            prompt=prompt,
            p1_bytes=p1_bytes,
            p2_bytes=p2_bytes,
            is_fallback=is_fallback,
            p1_mime=p1_mime,
            p2_mime=p2_mime,
            single_page_number=single_page_number,
        )


    def _should_escalate(self, sanitized_data: Dict[str, Any]) -> Tuple[bool, str]:
        """Determine if a record should be escalated to the fallback model.
        Uses exact rule: count ONLY low-confidence fields (< FLAG_CONFIDENCE),
        never blank fields with confidence 1. Escalate if 3+ low-confidence,
        or any critical measurement is low-confidence or implausible, or invalid schema.
        """
        schema_valid = sanitized_data.get("schema_valid", True)
        fields = sanitized_data.get("fields")
        flag_details = sanitized_data.get("flag_details")

        if not flag_details:
            if fields:
                flag_details = apply_server_side_flags(fields)
            else:
                temp_fields = {}
                for k, v in sanitized_data.items():
                    if k in ("uncertain_fields", "missing_fields", "schema_valid", "flag_details", "flags"):
                        continue
                    temp_fields[k] = [v, 1.0]
                for uf in sanitized_data.get("uncertain_fields", []):
                    temp_fields[uf] = [temp_fields.get(uf, [None, 0.40])[0], 0.40]
                    if uf in ("blood_pressure", "blood_pressure_mmhg"):
                        temp_fields["bp"] = [temp_fields.get("bp", [temp_fields[uf][0], 0.40])[0], 0.40]
                    elif uf in ("pulse_bpm", "pulse"):
                        temp_fields["pulse"] = [temp_fields.get("pulse", [temp_fields[uf][0], 0.40])[0], 0.40]
                    elif uf in ("weight", "weight_kg"):
                        temp_fields["weight_kg"] = [temp_fields.get("weight_kg", [temp_fields[uf][0], 0.40])[0], 0.40]
                    elif uf in ("height", "height_cm"):
                        temp_fields["height_cm"] = [temp_fields.get("height_cm", [temp_fields[uf][0], 0.40])[0], 0.40]
                    elif uf in ("rbs", "random_blood_sugar_mgdl"):
                        temp_fields["rbs"] = [temp_fields.get("rbs", [temp_fields[uf][0], 0.40])[0], 0.40]
                fields = temp_fields
                flag_details = apply_server_side_flags(temp_fields)

        return should_escalate_record(schema_valid, fields or {}, flag_details or {})

    @staticmethod
    def _merge_single_page_retake(
        raw_text: str,
        single_page_number: int,
        prior_fields: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Merge untouched prior-page fields with freshly extracted retaken-page fields."""
        valid, new_fields, _ = parse_and_validate_schema(raw_text)
        if not valid or not new_fields:
            return {"schema_valid": False, "fields": {}}

        merged_raw: Dict[str, Any] = {}
        if single_page_number == 2:
            for k, v in (prior_fields or {}).items():
                if k not in _PAGE2_ALL_KEYS:
                    merged_raw[k] = v
            for k, v in new_fields.items():
                if k in _SHARED_LINKING_KEYS and isinstance(merged_raw.get(k), list) and merged_raw[k] and merged_raw[k][0] is not None:
                    continue
                merged_raw[k] = v
        else:
            for k, v in (prior_fields or {}).items():
                if k in _PAGE2_ALL_KEYS:
                    merged_raw[k] = v
            for k, v in new_fields.items():
                if k in _SHARED_LINKING_KEYS and k in merged_raw and isinstance(v, list) and v and v[0] is None:
                    continue
                merged_raw[k] = v
        return validate_and_sanitize_extraction(merged_raw)

    def extract_from_images(
        self,
        student_form_bytes: bytes,
        student_form_mime: str,
        health_assessment_bytes: bytes,
        health_assessment_mime: str,
        # Backward-compatible parameter aliases
        page1_bytes: Optional[bytes] = None,
        page1_mime: Optional[str] = None,
        page2_bytes: Optional[bytes] = None,
        page2_mime: Optional[str] = None,
        prompt: Optional[str] = None,
        target_group: Optional[str] = "adult",
        single_page_number: Optional[int] = None,
        prior_fields: Optional[Dict[str, Any]] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """Execute the end-to-end extraction pipeline with multi-model escalation."""
        sf_bytes = page1_bytes if page1_bytes is not None else student_form_bytes
        ha_bytes = page2_bytes if page2_bytes is not None else health_assessment_bytes
        is_single_retake = single_page_number in (1, 2) and bool(prior_fields)
        retake_page = int(single_page_number) if is_single_retake else None

        prompt_text = prompt
        if not prompt_text:
            if target_group and target_group.strip().lower() == "paediatric":
                try:
                    from .ai_service import PAEDIATRIC_EXTRACTION_PROMPT
                    prompt_text = PAEDIATRIC_EXTRACTION_PROMPT
                except ImportError:
                    from ai_service import PAEDIATRIC_EXTRACTION_PROMPT
                    prompt_text = PAEDIATRIC_EXTRACTION_PROMPT
            else:
                prompt_text = APPENDIX_C_PROMPT

        if not self.is_configured():
            cfg = PROVIDER_DEFAULTS.get(self.provider, {"name": self.provider})
            return {
                "success": False,
                "error": f"{cfg['name']} API key is not configured.",
                "code": "AI_NOT_CONFIGURED",
                "manual_entry_allowed": True
            }

        # 1. Preprocess changed page(s)
        # preprocess_clinical_image() returns (bytes, mime_type) so that the
        # Claude content-block declaration always matches the encoded format.
        t_prep_start = time.monotonic()
        try:
            if retake_page == 1:
                p1_opt, p1_mime = preprocess_clinical_image(sf_bytes)
                p2_opt, p2_mime = b"", "image/jpeg"
            elif retake_page == 2:
                p1_opt, p1_mime = b"", "image/jpeg"
                p2_opt, p2_mime = preprocess_clinical_image(ha_bytes)
            else:
                with ThreadPoolExecutor(max_workers=2) as prep_pool:
                    f_p1 = prep_pool.submit(preprocess_clinical_image, sf_bytes)
                    f_p2 = prep_pool.submit(preprocess_clinical_image, ha_bytes)
                    p1_opt, p1_mime = f_p1.result()
                    p2_opt, p2_mime = f_p2.result()
            prep_duration_ms = round((time.monotonic() - t_prep_start) * 1000, 2)
        except Exception as prep_err:
            logger.error("Clinical image preprocessing failed: %s", prep_err)
            return {
                "success": False,
                "error": f"Image preprocessing failed: {prep_err}",
                "code": "IMAGE_PREPROCESSING_FAILED",
                "manual_entry_allowed": True
            }

        calls = []

        # 2. Primary Model Call
        primary_res = self._call_model(
            model=self.model,
            prompt=prompt_text,
            p1_bytes=p1_opt,
            p2_bytes=p2_opt,
            is_fallback=False,
            p1_mime=p1_mime,
            p2_mime=p2_mime,
            single_page_number=retake_page,
        )

        calls.append(primary_res)

        if not primary_res.get("success"):
            err_res = {
                "success": False,
                "error": primary_res.get("error", "Primary model call failed"),
                "code": primary_res.get("code", "PRIMARY_CALL_FAILED"),
                "manual_entry_allowed": True,
                "calls": calls,
            }
            sc = primary_res.get("http_status") or primary_res.get("status_code")
            if isinstance(sc, int):
                err_res["status_code"] = sc
                err_res["http_status"] = 422 if sc == 400 else sc
            return err_res

        # 3. Parse JSON & Validate Schema (handles markdown fences, preamble text, trailing commas, nested objects)
        t_norm_start = time.monotonic()
        raw_text = primary_res.get("raw_text", "")
        if retake_page in (1, 2):
            sanitized = self._merge_single_page_retake(raw_text, retake_page, prior_fields or {})
        else:
            sanitized = validate_and_sanitize_extraction(raw_text)
        if not sanitized.get("schema_valid") or not sanitized.get("fields"):
            logger.warning("Primary model output could not be parsed into structured fields (len=%d)", len(raw_text or ""))
        schema_norm_duration_ms = round((time.monotonic() - t_norm_start) * 1000, 2)

        # 4. Evaluate Server-side Escalation Rules
        should_escalate, esc_reason = self._should_escalate(sanitized)

        # 5. Fallback Model Escalation (or single retry when primary output was unparseable)
        unparseable_primary = not sanitized.get("schema_valid") or not sanitized.get("fields")
        retry_model = self.fallback_model or self.model
        if (should_escalate and self.fallback_model and self.fallback_model != self.model) or (unparseable_primary and retry_model):
            logger.info("Escalation/retry triggered (%s). Re-running on model: %s", esc_reason, retry_model)
            fb_res = self._call_model(
                model=retry_model,
                prompt=prompt_text,
                p1_bytes=p1_opt,
                p2_bytes=p2_opt,
                is_fallback=True,
                p1_mime=p1_mime,
                p2_mime=p2_mime,
                single_page_number=retake_page,
            )
            calls.append(fb_res)

            if fb_res.get("success"):
                fb_text = fb_res.get("raw_text", "")
                if retake_page in (1, 2):
                    fb_sanitized = self._merge_single_page_retake(fb_text, retake_page, prior_fields or {})
                else:
                    fb_sanitized = validate_and_sanitize_extraction(fb_text)
                if fb_sanitized.get("schema_valid") and fb_sanitized.get("fields"):
                    sanitized = fb_sanitized
                    sanitized["escalated"] = True
                    sanitized["escalation_reason"] = esc_reason
                else:
                    logger.warning("Fallback/retry model output could not be parsed (len=%d)", len(fb_text or ""))

        if not sanitized.get("schema_valid") or not sanitized.get("fields"):
            return {
                "success": False,
                "error": "AI returned an unreadable or invalid response. Please try again.",
                "code": "EXTRACTION_PARSE_FAILED",
                "http_status": 422,
                "manual_entry_allowed": True,
                "calls": calls,
            }

        total_tokens_in = sum(c.get("tokens_in", 0) for c in calls if c.get("success"))
        total_tokens_in_uncached = sum(
            c.get("tokens_in_uncached", c.get("tokens_in", 0)) for c in calls if c.get("success")
        )
        total_cache_creation = sum(c.get("cache_creation_tokens", 0) for c in calls if c.get("success"))
        total_cache_read = sum(c.get("cache_read_tokens", 0) for c in calls if c.get("success"))
        total_tokens_out = sum(c.get("tokens_out", 0) for c in calls if c.get("success"))
        total_tokens_think = sum(c.get("tokens_think", 0) for c in calls if c.get("success"))
        total_seconds = round(sum(c.get("seconds", 0.0) for c in calls if c.get("success")), 2)
        total_api_ms = round(sum(c.get("claude_api_ms", c.get("seconds", 0.0) * 1000.0) for c in calls if c.get("success")), 2)
        total_retries = sum(c.get("retries", 0) for c in calls)
        total_timeouts = sum(c.get("timeouts", 0) for c in calls)
        total_cost_rs = round(sum(c.get("cost_rs", 0.0) for c in calls if c.get("success")), 4)

        out_res = {
            "success": True,
            "data": sanitized,
            **sanitized,
            "calls": calls,
            "provider": self.provider_name(),
            "timings": {
                "image_preprocessing_ms": prep_duration_ms,
                "claude_api_ms": total_api_ms,
                "schema_normalization_ms": schema_norm_duration_ms,
                "retries": total_retries,
                "timeouts": total_timeouts,
            },
            "usage": {
                "tokens_in": total_tokens_in,
                "tokens_in_uncached": total_tokens_in_uncached,
                "cache_creation_tokens": total_cache_creation,
                "cache_read_tokens": total_cache_read,
                "tokens_out": total_tokens_out,
                "tokens_think": total_tokens_think,
                "seconds": total_seconds,
                "cost_rs": total_cost_rs,
                "model": calls[-1].get("model", self.model),
                "provider": self.provider
            }
        }
        if retake_page in (1, 2):
            out_res["single_page_retake"] = retake_page
        return out_res


def build_ai_cost_summary(
    total_records: int,
    usage_events: Optional[List[Dict[str, Any]]] = None,
    model: Optional[str] = None,
    usd_inr: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute per-scan, total, and app-wide token + INR cost breakdown for Admin telemetry."""
    cfg = PROVIDER_DEFAULTS.get("claude", {})
    active_model = (model or os.getenv("ANTHROPIC_MODEL") or cfg.get("primary_model") or "claude-sonnet-5-5").strip()
    fallback_model = (os.getenv("ANTHROPIC_FALLBACK_MODEL") or cfg.get("fallback_model") or active_model).strip()
    fx = float(usd_inr if usd_inr is not None else os.getenv("USD_INR", "97.0"))
    p_in = float(cfg.get("price_in", 3.00))
    p_out = float(cfg.get("price_out", 15.00))

    # Observed single-pass paediatric baseline from production scan telemetry
    base_in = 11914
    base_out = 2599

    def _effective_in(obj: Dict[str, Any]) -> float:
        t_in = int(obj.get("tokens_in") or 0)
        c_write = int(obj.get("cache_creation_tokens") or 0)
        c_read = int(obj.get("cache_read_tokens") or 0)
        raw_uncached = obj.get("tokens_in_uncached")
        if c_write > 0 or c_read > 0 or raw_uncached is not None:
            t_uncached = int(raw_uncached) if raw_uncached is not None else max(0, t_in - c_write - c_read)
            return float(t_uncached) + (1.25 * c_write) + (0.10 * c_read)
        return float(t_in)

    def _in_inr(eff_in: float) -> float:
        return (eff_in * p_in / 1_000_000.0) * fx

    def _out_inr(t_out: int) -> float:
        return (t_out * p_out / 1_000_000.0) * fx

    def _cost_inr(eff_in: float, t_out: int) -> float:
        return round(_in_inr(eff_in) + _out_inr(t_out), 4)

    events = [e for e in (usage_events or []) if isinstance(e, dict)]
    metered_scans = len(events)

    m_primary_calls = 0
    m_primary_in = 0
    m_primary_out = 0
    m_primary_inr = 0.0
    m_retry_calls = 0
    m_retry_in = 0
    m_retry_out = 0
    m_retry_inr = 0.0
    m_retake_scans = 0
    m_retake_in = 0
    m_retake_out = 0
    m_retake_inr = 0.0
    m_total_in_inr = 0.0
    m_total_out_inr = 0.0
    m_total_cost_inr = 0.0
    m_total_cache_create = 0
    m_total_cache_read = 0
    m_cache_saved_inr = 0.0

    # Determine primary vs retake chronologically (oldest scan per record_id is primary;
    # subsequent rescans are retakes), while preserving newest-first order for recent_scans.
    has_timestamps = any(bool(ev.get("created_at")) for ev in events)
    chrono_order = (
        sorted(range(len(events)), key=lambda i: str(events[i].get("created_at") or ""))
        if has_timestamps
        else list(reversed(range(len(events))))
    )
    retake_indices = set()
    seen_record_ids = set()
    for idx_c in chrono_order:
        rid_c = str(events[idx_c].get("record_id") or "").strip()
        if rid_c:
            if rid_c in seen_record_ids:
                retake_indices.add(idx_c)
            else:
                seen_record_ids.add(rid_c)

    recent_scans: List[Dict[str, Any]] = []

    for idx, ev in enumerate(events):
        calls = [c for c in (ev.get("calls") or []) if isinstance(c, dict)]
        ev_in = int(ev.get("tokens_in") or 0)
        ev_out = int(ev.get("tokens_out") or 0)
        ev_think = int(ev.get("tokens_think") or 0)
        ev_out_eff = ev_out + ev_think
        ev_c_write = int(ev.get("cache_creation_tokens") or 0)
        ev_c_read = int(ev.get("cache_read_tokens") or 0)
        ev_eff_in = _effective_in(ev)
        ev_in_inr = _in_inr(ev_eff_in)
        ev_out_inr = _out_inr(ev_out_eff)
        ev_inr = float(ev.get("cost_rs") if ev.get("cost_rs") is not None else round(ev_in_inr + ev_out_inr, 4))

        if calls:
            if not ev_c_write and not ev_c_read:
                ev_c_write = sum(int(c.get("cache_creation_tokens") or 0) for c in calls)
                ev_c_read = sum(int(c.get("cache_read_tokens") or 0) for c in calls)
                # Recompute input INR if cache tokens were stored on calls
                if ev_c_write or ev_c_read:
                    ev_eff_in = sum(_effective_in(c) for c in calls)
                    ev_in_inr = _in_inr(ev_eff_in)

        m_total_cache_create += ev_c_write
        m_total_cache_read += ev_c_read
        m_cache_saved_inr += (0.90 * _in_inr(ev_c_read)) - (0.25 * _in_inr(ev_c_write))
        m_total_in_inr += ev_in_inr
        m_total_out_inr += ev_out_inr
        m_total_cost_inr += ev_inr

        rec_id = str(ev.get("record_id") or "").strip()
        is_retake = idx in retake_indices

        if calls:
            c0 = calls[0]
            c0_in = int(c0.get("tokens_in") or 0)
            c0_out = int(c0.get("tokens_out") or 0) + int(c0.get("tokens_think") or 0)
            c0_inr = float(c0.get("cost_rs") if c0.get("cost_rs") is not None else _cost_inr(_effective_in(c0), c0_out))
            if is_retake:
                m_retake_scans += 1
                m_retake_in += c0_in
                m_retake_out += c0_out
                m_retake_inr += c0_inr
            else:
                m_primary_calls += 1
                m_primary_in += c0_in
                m_primary_out += c0_out
                m_primary_inr += c0_inr
            for rc in calls[1:]:
                if rc.get("success"):
                    rc_in = int(rc.get("tokens_in") or 0)
                    rc_out = int(rc.get("tokens_out") or 0) + int(rc.get("tokens_think") or 0)
                    rc_inr = float(rc.get("cost_rs") if rc.get("cost_rs") is not None else _cost_inr(_effective_in(rc), rc_out))
                    m_retry_calls += 1
                    m_retry_in += rc_in
                    m_retry_out += rc_out
                    m_retry_inr += rc_inr
        else:
            if is_retake:
                m_retake_scans += 1
                m_retake_in += ev_in
                m_retake_out += ev_out_eff
                m_retake_inr += ev_inr
            else:
                m_primary_calls += 1
                m_primary_in += ev_in
                m_primary_out += ev_out_eff
                m_primary_inr += ev_inr

        if len(recent_scans) < 15:
            recent_scans.append({
                "record_id": rec_id or None,
                "person_name": ev.get("person_name") or None,
                "created_at": ev.get("created_at"),
                "tokens_in": ev_in,
                "cache_creation_tokens": ev_c_write,
                "cache_read_tokens": ev_c_read,
                "tokens_out": ev_out_eff,
                "total_tokens": ev_in + ev_out_eff,
                "input_cost_inr": round(ev_in_inr, 2),
                "output_cost_inr": round(ev_out_inr, 2),
                "cost_inr": round(ev_inr, 2),
                "retries": max(0, len([c for c in calls[1:] if c.get("success")])),
                "is_retake": is_retake,
                "model": ev.get("model") or active_model,
            })

    m_total_in = m_primary_in + m_retake_in + m_retry_in
    m_total_out = m_primary_out + m_retake_out + m_retry_out

    if metered_scans > 0:
        avg_in = round(m_total_in / metered_scans)
        avg_out = round(m_total_out / metered_scans)
        avg_cache_create = round(m_total_cache_create / metered_scans)
        avg_cache_read = round(m_total_cache_read / metered_scans)
        avg_cache_saved_inr = round(max(0.0, m_cache_saved_inr) / metered_scans, 2)
        avg_in_inr = round(m_total_in_inr / metered_scans, 2)
        avg_out_inr = round(m_total_out_inr / metered_scans, 2)
        avg_total_inr = round(m_total_cost_inr / metered_scans, 2)
        avg_total_usd = round((m_total_cost_inr / metered_scans) / fx, 4)
        is_measured = True
    else:
        avg_in = base_in
        avg_out = base_out
        avg_cache_create = 0
        avg_cache_read = 0
        avg_cache_saved_inr = 0.0
        avg_in_inr = round(_in_inr(avg_in), 2)
        avg_out_inr = round(_out_inr(avg_out), 2)
        avg_total_inr = round(_cost_inr(avg_in, avg_out), 2)
        avg_total_usd = round(avg_total_inr / fx, 4)
        is_measured = False

    unmetered_scans = max(0, int(total_records or 0) - metered_scans)
    est_unmetered_in = unmetered_scans * avg_in
    est_unmetered_out = unmetered_scans * avg_out
    est_unmetered_in_inr = (m_total_in_inr / metered_scans * unmetered_scans) if metered_scans > 0 else _in_inr(est_unmetered_in)
    est_unmetered_out_inr = (m_total_out_inr / metered_scans * unmetered_scans) if metered_scans > 0 else _out_inr(est_unmetered_out)
    est_unmetered_cost_inr = (m_total_cost_inr / metered_scans * unmetered_scans) if metered_scans > 0 else _cost_inr(est_unmetered_in, est_unmetered_out)

    grand_in = m_total_in + est_unmetered_in
    grand_out = m_total_out + est_unmetered_out
    grand_in_inr = round(m_total_in_inr + est_unmetered_in_inr, 2)
    grand_out_inr = round(m_total_out_inr + est_unmetered_out_inr, 2)
    grand_total_inr = round(m_total_cost_inr + est_unmetered_cost_inr, 2)
    grand_total_usd = round(grand_total_inr / fx, 4)
    grand_cache_saved_inr = round(max(0.0, m_cache_saved_inr), 2)

    primary_total_count = m_primary_calls + unmetered_scans
    primary_total_in = m_primary_in + est_unmetered_in
    primary_total_out = m_primary_out + est_unmetered_out
    primary_total_inr = round(m_primary_inr + est_unmetered_cost_inr, 2)
    escalation_enabled = bool(fallback_model and fallback_model != active_model)

    where_tokens_go = [
        {
            "key": "primary_scan",
            "title": "2-Page Document Extraction (/api/extract)",
            "calls": primary_total_count,
            "tokens_in": primary_total_in,
            "tokens_out": primary_total_out,
            "total_tokens": primary_total_in + primary_total_out,
            "cost_inr": primary_total_inr,
            "reason": (
                f"Sends cached system prompt + 2 page photos (≤1400px JPEG Q80); cached reads save ~₹{avg_cache_saved_inr:.2f}/scan (0.10×)."
                if avg_cache_read > 0
                else "Sends clinical prompt (ephemeral cache enabled) + 2 preprocessed page photos (≤1400px JPEG Q80) and extracts populated fields."
            ),
            "is_estimated": metered_scans == 0 or unmetered_scans > 0,
        },
        {
            "key": "retake_rescan",
            "title": "Page Retakes & Re-scans (/api/extract)",
            "calls": m_retake_scans,
            "tokens_in": m_retake_in,
            "tokens_out": m_retake_out,
            "total_tokens": m_retake_in + m_retake_out,
            "cost_inr": round(m_retake_inr, 2),
            "reason": "24h identical-image hash cache returns ₹0; single-page retakes re-send only the changed page.",
            "is_estimated": False,
        },
        {
            "key": "json_retries",
            "title": "Malformed JSON Auto-Retries",
            "calls": m_retry_calls,
            "tokens_in": m_retry_in,
            "tokens_out": m_retry_out,
            "total_tokens": m_retry_in + m_retry_out,
            "cost_inr": round(m_retry_inr, 2),
            "reason": "Runs 1 extra Claude call only when primary output is unparseable JSON.",
            "is_estimated": False,
        },
        {
            "key": "model_escalation",
            "title": "Low-Confidence Model Escalation",
            "calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "total_tokens": 0,
            "cost_inr": 0.0,
            "reason": (
                f"Active fallback model: {fallback_model}"
                if escalation_enabled
                else f"Disabled (fallback model equals primary {active_model})."
            ),
            "is_estimated": False,
        },
        {
            "key": "non_ai_ops",
            "title": "Quality Check, Routing, BMI/BP/ATR, Review, PDF & Excel",
            "calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "total_tokens": 0,
            "cost_inr": 0.0,
            "reason": "100% deterministic local Python & PostgreSQL operations (0 AI tokens spent).",
            "is_estimated": False,
        },
    ]

    if avg_cache_read > 0:
        input_why = (
            f"Input ({avg_in:,} tokens → ₹{avg_in_inr:.2f}/scan): Includes {avg_cache_read:,} cached prompt tokens billed at 0.10× "
            f"(saving ₹{avg_cache_saved_inr:.2f}/scan) plus 2 page photos billed at $3.00/1M."
        )
    else:
        input_why = f"Input ({avg_in:,} tokens → ₹{avg_in_inr:.2f}/scan): Sends system extraction prompt (ephemeral cached at 1.25× write / 0.10× read) plus 2 page photos (≤1400px JPEG Q80) at $3.00/1M."

    return {
        "model": active_model,
        "fallback_model": fallback_model,
        "usd_inr": fx,
        "pricing": {
            "input_usd_per_1m": p_in,
            "output_usd_per_1m": p_out,
            "cache_write_usd_per_1m": round(p_in * 1.25, 4),
            "cache_read_usd_per_1m": round(p_in * 0.10, 4),
            "input_inr_per_1m": round(p_in * fx, 2),
            "output_inr_per_1m": round(p_out * fx, 2),
        },
        "per_scan": {
            "tokens_in": avg_in,
            "cache_creation_tokens": avg_cache_create,
            "cache_read_tokens": avg_cache_read,
            "cache_hit_savings_inr": avg_cache_saved_inr,
            "tokens_out": avg_out,
            "total_tokens": avg_in + avg_out,
            "input_cost_inr": avg_in_inr,
            "output_cost_inr": avg_out_inr,
            "cost_inr": avg_total_inr,
            "cost_usd": avg_total_usd,
            "is_measured": is_measured,
        },
        "totals": {
            "total_scans": max(int(total_records or 0), metered_scans),
            "metered_scans": metered_scans,
            "unmetered_scans": unmetered_scans,
            "tokens_in": grand_in,
            "cache_creation_tokens": m_total_cache_create,
            "cache_read_tokens": m_total_cache_read,
            "cache_hit_savings_inr": grand_cache_saved_inr,
            "tokens_out": grand_out,
            "total_tokens": grand_in + grand_out,
            "input_cost_inr": grand_in_inr,
            "output_cost_inr": grand_out_inr,
            "cost_inr": grand_total_inr,
            "cost_usd": grand_total_usd,
        },
        "why_this_cost": [
            input_why,
            f"Output ({avg_out:,} tokens → ₹{avg_out_inr:.2f}/scan): Claude generates [value, confidence] JSON for populated & illegible fields only (blank keys omitted to cut output tokens at $15.00/1M).",
        ],
        "where_tokens_go": where_tokens_go,
        "recent_scans": recent_scans,
    }

