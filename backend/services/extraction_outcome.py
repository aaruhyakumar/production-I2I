"""Extraction outcome classification helper (Phase D3 / E1).

Classifies provider outcomes into:
- 'settle': provider succeeded with valid extracted data
- 'definite_failure': provider rejected request before processing (safe to release)
- 'uncertain': timeout, network error, 5xx/529, partial/malformed response, or unknown (DO NOT release)
"""

import json
from typing import Any, Dict, Optional
import requests

DEFINITE_FAILURE_STATUSES = frozenset({400, 401, 403, 404, 413, 422, 429})
DEFINITE_PRE_DISPATCH_CODES = frozenset({
    "AI_NOT_CONFIGURED",
    "CLASSIFICATION_UNCERTAIN",
    "DOCUMENT_UNSUPPORTED",
    "IMAGE_UNREADABLE",
    "INVALID_REQUEST",
    "AUTH_ERROR",
    "RATE_LIMIT_PRE_DISPATCH",
})


def _extract_status_code(result: Optional[Dict[str, Any]], exc: Optional[BaseException]) -> Optional[int]:
    if isinstance(result, dict):
        code = result.get("http_status") or result.get("status_code")
        if isinstance(code, int):
            return code
    if exc is not None:
        sc = getattr(exc, "status_code", None)
        if isinstance(sc, int):
            return sc
        resp = getattr(exc, "response", None)
        rsc = getattr(resp, "status_code", None) if resp is not None else None
        if isinstance(rsc, int):
            return rsc
    return None


def classify_extraction_outcome(
    result: Optional[Dict[str, Any]] = None,
    exc: Optional[BaseException] = None,
) -> str:
    """Classify an AI extraction attempt into 'settle', 'definite_failure', or 'uncertain'."""
    if exc is not None:
        if isinstance(
            exc,
            (
                TimeoutError,
                requests.Timeout,
                requests.ConnectionError,
                ConnectionResetError,
                BrokenPipeError,
                json.JSONDecodeError,
            ),
        ):
            return "uncertain"
        status_code = _extract_status_code(result, exc)
        if status_code in DEFINITE_FAILURE_STATUSES:
            return "definite_failure"
        return "uncertain"

    if not isinstance(result, dict):
        return "uncertain"

    if result.get("success") is True and isinstance(result.get("data"), dict):
        return "settle"

    err_code = str(result.get("code") or "").strip().upper()
    if err_code in DEFINITE_PRE_DISPATCH_CODES:
        return "definite_failure"

    status_code = _extract_status_code(result, None)
    if status_code in DEFINITE_FAILURE_STATUSES and not result.get("dispatched_mid_stream"):
        return "definite_failure"

    return "uncertain"
