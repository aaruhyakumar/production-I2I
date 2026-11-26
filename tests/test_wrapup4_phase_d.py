"""Wrap-up 4 Phase D checks: reviewDirty, isExtracting, Discard prompt, and BackHandler requestId."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_d1_d2_d3_frontend_and_mobile_back_safety():
    app_js = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    mobile_js = (ROOT / "mobile" / "App.js").read_text(encoding="utf-8")

    # D1: reviewDirty flag + Discard changes prompt + cleared on openReview/approve
    assert "reviewDirty: false" in app_js
    assert "state.reviewDirty = true" in app_js
    assert "Discard changes?" in app_js
    assert "state.reviewDirty = false;" in app_js

    # D2: isExtracting busy flag + confirmation in goBack
    assert "isExtracting: false" in app_js
    assert "state.isExtracting = true;" in app_js
    assert "state.isExtracting = false;" in app_js
    assert "if (state.isExtracting)" in app_js

    # D3: one-reply-per-press requestId matching preserved in mobile/App.js and frontend/js/app.js
    assert "requestId: data.requestId" in app_js
    assert "activeBackIdRef" in mobile_js
    assert "backRequestIdRef" in mobile_js
