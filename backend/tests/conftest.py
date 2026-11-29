import os
import sqlite3
import sys
import tempfile

import pytest

_data = tempfile.mkdtemp(prefix="data_")
os.environ.setdefault("UPLOAD_DIR", os.path.join(_data, "uploads"))
os.environ["DATABASE_PATH"] = os.path.join(_data, "test.db")
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret"
os.environ["DOCTOR_INVITE_CODE"] = "invite-123"
os.environ.pop("REQUIRE_AUTH", None)
os.environ["RATE_LIMIT_DISABLED"] = "1"  # the rate-limit tests switch it back on
os.environ.pop("TRUST_PROXY", None)
os.environ.pop("ALLOW_REMOTE_URLS", None)
os.environ.setdefault("OPENCV_IO_MAX_IMAGE_PIXELS", str(64 * 1024 * 1024))  # read when cv2 is imported, so set before any test module does
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture(autouse=True)
def clean_db():
    """Start every test with empty accounts tables."""
    from app import ratelimit
    from app.accounts import db, security

    db.init_db()
    conn = sqlite3.connect(os.environ["DATABASE_PATH"])
    try:
        with conn:
            for table in ("analyses", "uploads", "users", "audit_log"):
                conn.execute(f"DELETE FROM {table}")
    finally:
        conn.close()  # `with conn` only commits; an open connection left behind would outlive the test
    security.reset_login_failures()
    ratelimit.reset()
    yield

@pytest.fixture
def task_request(monkeypatch):
    """Patch this repo's predict to a canned result and describe how to call it."""
    from types import SimpleNamespace

    from app.arrhythmia import router

    monkeypatch.setattr(router, "predict", lambda url, rate=360: {"summary": "ok", "heart_rate": 60.0, "heart_rate_bpm": 60.0, "big_image": "x" * 5000, "series": list(range(500))})

    def make_body(url):
        return {"file_url": url}

    return SimpleNamespace(url="/arrhythmia/predict", task="arrhythmia", key="heart_rate", metric_value=60.0,
                           make_body=make_body, body=make_body("http://testserver/static_uploads/abc123.csv"))
