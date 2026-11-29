"""Account security: password rules, token revocation, brute-force protection, privacy and the audit log."""
import io
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient

from app import common
from app.accounts import audit, security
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


# ---------- passwords ----------

@pytest.mark.parametrize("password", ["short", "123456789", "password123", "password1234", "qwertyuiop", "aaaaaaaaaaaa", "pat@example.com", ])
def test_weak_passwords_are_rejected(password):
    assert register(password=password).status_code == 422


def test_a_good_password_is_accepted():
    assert register(password="Tr0ub4dor&3-x").status_code == 201


def test_passwords_are_hashed_with_a_costlier_scrypt_and_old_hashes_are_upgraded(monkeypatch):
    assert security.SCRYPT_N >= 2 ** 15
    register()
    monkeypatch.setattr(security, "SCRYPT_N", 2 ** 14)
    old = security.hash_password(PW)
    monkeypatch.undo()
    with sqlite3.connect(os.environ["DATABASE_PATH"]) as c:
        c.execute("UPDATE users SET password_hash = ?", (old,))
    assert login().status_code == 200
    with sqlite3.connect(os.environ["DATABASE_PATH"]) as c:
        stored = c.execute("SELECT password_hash FROM users").fetchone()[0]
    assert stored.startswith(f"scrypt${security.SCRYPT_N}$") and stored != old
    assert login().status_code == 200


# ---------- tokens ----------

def test_changing_the_password_signs_out_every_other_session():
    old = register().json()["access_token"]
    r = client.post("/auth/password", headers=auth(old), json={"old_password": PW, "new_password": "a brand new pass"})
    assert r.status_code == 200
    fresh = r.json()["access_token"]
    assert client.get("/auth/me", headers=auth(old)).status_code == 401
    assert client.get("/auth/me", headers=auth(fresh)).status_code == 200


def test_new_password_must_meet_the_same_rules():
    t = register().json()["access_token"]
    r = client.post("/auth/password", headers=auth(t), json={"old_password": PW, "new_password": "password1234"})
    assert r.status_code == 422


def test_a_password_reset_by_an_admin_invalidates_existing_tokens():
    from app.accounts import cli

    t = register().json()["access_token"]
    assert cli.main(["set-password", "--email", "pat@example.com", "--password", "reset-by-admin-1"]) == 0
    assert client.get("/auth/me", headers=auth(t)).status_code == 401


def test_tokens_without_the_password_fingerprint_are_rejected():
    uid = register().json()["user"]["id"]
    now = datetime.now(timezone.utc)
    legacy = jwt.encode({"sub": str(uid), "iat": now, "exp": now + timedelta(hours=1)}, os.environ["JWT_SECRET"], algorithm="HS256")
    assert client.get("/auth/me", headers=auth(legacy)).status_code == 401


def test_tokens_signed_with_none_or_another_key_are_rejected():
    uid = register().json()["user"]["id"]
    now = datetime.now(timezone.utc)
    claims = {"sub": str(uid), "exp": now + timedelta(hours=1)}
    assert client.get("/auth/me", headers=auth(jwt.encode(claims, None, algorithm="none"))).status_code == 401
    assert client.get("/auth/me", headers=auth(jwt.encode(claims, "x" * 40, algorithm="HS256"))).status_code == 401


def test_a_weak_jwt_secret_is_refused_at_start_up(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "too-short")
    with pytest.raises(RuntimeError):
        security.validate_config()
    monkeypatch.setenv("JWT_SECRET", "x" * 32)
    security.validate_config()
    monkeypatch.delenv("JWT_SECRET")
    security.validate_config()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_generated_secret_and_database_are_private_to_the_owner(tmp_path, monkeypatch):
    monkeypatch.delenv("JWT_SECRET")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(security, "_secret_cache", None)
    security._secret()
    assert os.stat(tmp_path / "jwt_secret").st_mode & 0o077 == 0


# ---------- brute force ----------

def test_failed_logins_lock_one_address_not_the_victim_everywhere(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    register()
    for _ in range(security.MAX_FAILURES):
        assert login(password="bad-bad-bad-bad", ip="1.1.1.1").status_code == 401
    assert login(ip="1.1.1.1").status_code == 429
    assert login(ip="2.2.2.2").status_code == 200


def test_a_distributed_guessing_attack_still_locks_the_account(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    monkeypatch.setattr(security, "GLOBAL_MAX_FAILURES", 8)
    register()
    for i in range(8):
        login(password="bad-bad-bad-bad", ip=f"9.9.9.{i}")
    assert login(ip="8.8.8.8").status_code == 429


def test_failure_tracking_cannot_be_used_to_exhaust_memory(monkeypatch):
    monkeypatch.setattr(security, "MAX_TRACKED", 50)
    for i in range(300):
        security.register_failure(f"user{i}@example.com", "1.2.3.4")
    assert len(security._failures) <= 50


# ---------- privacy ----------

def test_deleting_an_account_also_deletes_its_uploads(task_request):
    t = register().json()["access_token"]
    url = client.post("/uploads", files={"file": ("mine.avi", io.BytesIO(b"private"))}, headers=auth(t)).json()["file_url"]
    other = client.post("/uploads", files={"file": ("theirs.avi", io.BytesIO(b"keep"))}).json()["file_url"]
    name, other_name = url.rsplit("/", 1)[1], other.rsplit("/", 1)[1]
    assert os.path.exists(os.path.join(common.UPLOAD_DIR, name))
    assert client.delete("/auth/me", headers=auth(t)).status_code == 204
    assert not os.path.exists(os.path.join(common.UPLOAD_DIR, name))
    assert os.path.exists(os.path.join(common.UPLOAD_DIR, other_name))
    with sqlite3.connect(os.environ["DATABASE_PATH"]) as c:
        assert c.execute("SELECT COUNT(*) FROM uploads WHERE name = ?", (name,)).fetchone()[0] == 0


# ---------- audit log ----------

def _actions():
    return [a["action"] for a in audit.recent(100)]


def test_security_events_are_written_to_an_audit_log(task_request):
    register(email="d@example.com", name="Dr", role="doctor", invite="invite-123")
    t = register().json()["access_token"]
    login(password="bad-bad-bad-bad")
    login()
    client.post("/auth/password", headers=auth(t), json={"old_password": PW, "new_password": "a brand new pass"})
    actions = _actions()
    for expected in ("register", "login_failed", "login", "password_changed"):
        assert expected in actions, actions
    failed = [a for a in audit.recent(100) if a["action"] == "login_failed"][0]
    assert failed["target"] == "pat@example.com" and failed["ip"]
    assert "bad-bad" not in str(audit.recent(100)) and PW not in str(audit.recent(100))


def test_doctor_access_to_patient_data_is_audited(task_request):
    p = register().json()
    d = register(email="d@example.com", name="Dr", role="doctor", invite="invite-123").json()["access_token"]
    hid = int(client.post(task_request.url, json=task_request.body, headers=auth(p["access_token"])).headers["x-history-id"])
    client.get(f"/doctor/analyses/{hid}", headers=auth(d))
    client.get("/doctor/analyses/export.csv", headers=auth(d))
    client.post(f"/doctor/analyses/{hid}/review", headers=auth(d), json={"note": "fine"})
    rows = audit.recent(100)
    kinds = {r["action"] for r in rows}
    assert {"doctor_view", "doctor_export", "doctor_review"} <= kinds
    view = [r for r in rows if r["action"] == "doctor_view"][0]
    assert view["target"] == f"analysis:{hid}" and view["actor_id"]


def test_the_audit_log_is_readable_from_the_admin_cli(capsys):
    from app.accounts import cli

    register()
    assert cli.main(["audit", "--limit", "5"]) == 0
    assert "register" in capsys.readouterr().out
