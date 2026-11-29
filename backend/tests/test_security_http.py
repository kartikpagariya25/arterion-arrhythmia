"""HTTP-layer security: rate limits, request size limits and response headers."""
import io

from fastapi.testclient import TestClient

from app import ops, ratelimit
from app.main import app

client = TestClient(app)
PW = "correct horse battery"


def register(email="pat@example.com", name="Pat", password=PW, role="patient", invite=None):
    body = {"email": email, "password": password, "name": name, "role": role}
    if invite:
        body["invite_code"] = invite
    return client.post("/auth/register", json=body)


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def login(email="pat@example.com", password=PW, ip=None):
    return client.post("/auth/login", json={"email": email, "password": password}, headers={"X-Forwarded-For": ip} if ip else {})


def upload(name, data=b"payload"):
    return client.post("/uploads", files={"file": (name, io.BytesIO(data))})


def test_login_and_registration_are_rate_limited_per_address(monkeypatch):
    monkeypatch.delenv("RATE_LIMIT_DISABLED")
    monkeypatch.setenv("RATE_LIMIT_LOGIN_PER_MIN", "3")
    monkeypatch.setenv("TRUST_PROXY", "1")
    ratelimit.reset()
    codes = [login(email="nobody@example.com", ip="5.5.5.5").status_code for _ in range(5)]
    assert codes[:3] == [401, 401, 401] and codes[3:] == [429, 429]
    r = login(email="nobody@example.com", ip="5.5.5.5")
    assert int(r.headers["retry-after"]) >= 1
    assert login(email="nobody@example.com", ip="6.6.6.6").status_code == 401


def test_uploads_and_predictions_are_rate_limited(monkeypatch, task_request):
    monkeypatch.delenv("RATE_LIMIT_DISABLED")
    monkeypatch.setenv("RATE_LIMIT_UPLOAD_PER_MIN", "2")
    monkeypatch.setenv("RATE_LIMIT_PREDICT_PER_MIN", "2")
    ratelimit.reset()
    assert [upload("a.avi").status_code for _ in range(3)] == [200, 200, 429]
    assert [client.post(task_request.url, json=task_request.body).status_code for _ in range(3)] == [200, 200, 429]


def test_forwarded_for_is_ignored_unless_the_proxy_is_trusted(monkeypatch):
    monkeypatch.delenv("RATE_LIMIT_DISABLED")
    monkeypatch.setenv("RATE_LIMIT_LOGIN_PER_MIN", "2")
    monkeypatch.delenv("TRUST_PROXY", raising=False)
    ratelimit.reset()
    codes = [login(email="n@example.com", ip=f"7.7.7.{i}").status_code for i in range(4)]
    assert codes == [401, 401, 429, 429]


# ---------- request size ----------

def test_oversized_json_bodies_are_rejected():
    big = b'{"email":"' + b"a" * (2 * 1024 * 1024) + b'"}'
    assert client.post("/auth/login", content=big, headers={"content-type": "application/json"}).status_code == 413
    chunks = (b"x" * 65536 for _ in range(40))
    assert client.post("/auth/login", content=chunks, headers={"content-type": "application/json"}).status_code == 413


def test_normal_requests_are_not_affected_by_the_body_limit():
    assert register().status_code == 201


# ---------- response headers ----------

def test_sensitive_responses_are_not_cacheable():
    t = register().json()["access_token"]
    for path in ("/auth/me", "/history"):
        assert client.get(path, headers=auth(t)).headers["cache-control"] == "no-store"
    assert "no-store" in login().headers["cache-control"]


def test_hsts_is_sent_only_over_https(monkeypatch):
    assert "strict-transport-security" not in client.get("/health").headers
    monkeypatch.setenv("TRUST_PROXY", "1")
    r = client.get("/health", headers={"X-Forwarded-Proto": "https"})
    assert "max-age=" in r.headers["strict-transport-security"]
    monkeypatch.delenv("TRUST_PROXY")
    assert "strict-transport-security" not in client.get("/health", headers={"X-Forwarded-Proto": "https"}).headers


def test_api_docs_can_be_switched_off(monkeypatch):
    assert ops.docs_urls() == {}
    monkeypatch.setenv("DISABLE_DOCS", "1")
    assert ops.docs_urls() == {"docs_url": None, "redoc_url": None, "openapi_url": None}


def test_validation_errors_never_echo_what_was_submitted():
    r = client.post("/auth/register", json={"email": "a@example.com", "password": "password1234", "name": "A"})
    assert r.status_code == 422
    assert "password1234" not in r.text and "input" not in r.json()["detail"][0]
    assert r.json()["detail"][0]["msg"] and r.json()["detail"][0]["loc"]


def test_validation_errors_keep_their_shape_for_the_site():
    r = client.post("/auth/login", json={"email": "a@example.com"})
    assert r.status_code == 422
    assert [sorted(e) for e in r.json()["detail"]] == [["loc", "msg", "type"]]
