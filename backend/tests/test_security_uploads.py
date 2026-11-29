"""Upload and file_url security: allowed file types, safe serving, no server-side request forgery."""
import io
import os

import pytest
from fastapi.testclient import TestClient

from app import common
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


# ---------- uploads ----------

@pytest.mark.parametrize("filename,expected", [
    ("scan.MP4", ".mp4"), ("frame.png", ".png"), ("ecg.csv", ".csv"), ("clip.avi", ".avi"),
    ("page.html", ".bin"), ("logo.svg", ".bin"), ("run.exe", ".bin"), ("noext", ".bin"),
    ("a.png\\..\\evil", ".bin"), ("a.png/../../x", ".bin"), ("x.php;.png", ".png"),
])
def test_upload_extension_is_allow_listed(filename, expected):
    url = upload(filename).json()["file_url"]
    assert url.endswith(expected), url
    name = url.rsplit("/", 1)[1]
    assert os.path.basename(name) == name and name.count(".") == 1


def test_oversized_upload_is_rejected_without_leaving_a_partial_file(monkeypatch):
    monkeypatch.setattr(common, "MAX_UPLOAD_BYTES", 1000)
    before = set(os.listdir(common.UPLOAD_DIR))
    assert upload("big.avi", b"x" * 5000).status_code == 413
    assert set(os.listdir(common.UPLOAD_DIR)) == before


def test_uploaded_files_are_served_as_inert_attachments():
    url = upload("scan.png", b"\x89PNG-not-really").json()["file_url"]
    r = client.get("/static_uploads/" + url.rsplit("/", 1)[1])
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith("attachment")
    assert "sandbox" in r.headers["content-security-policy"] and "default-src 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


def test_old_html_uploads_cannot_run_script_when_opened():
    with open(os.path.join(common.UPLOAD_DIR, "legacy0000000000000000000000000000.html"), "w") as f:
        f.write("<script>alert(1)</script>")
    r = client.get("/static_uploads/legacy0000000000000000000000000000.html")
    assert r.headers["content-disposition"].startswith("attachment") and "sandbox" in r.headers["content-security-policy"]


def test_overlong_file_urls_are_rejected(task_request):
    r = client.post(task_request.url, json=task_request.make_body("http://testserver/static_uploads/" + "a" * 3000))
    assert r.status_code == 422


# ---------- file_url resolution and SSRF ----------

def _no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the server must not make this request")
    monkeypatch.setattr(common.requests, "get", boom)


def test_remote_urls_are_refused_by_default(monkeypatch):
    monkeypatch.delenv("ALLOW_REMOTE_URLS", raising=False)
    _no_network(monkeypatch)
    for url in ("http://169.254.169.254/latest/meta-data/", "http://127.0.0.1:8000/health", "https://example.com/a.avi"):
        with pytest.raises(common.InvalidInput):
            common.fetch_bytes(url)


def test_the_upload_marker_elsewhere_in_a_url_is_not_a_local_file(monkeypatch):
    _no_network(monkeypatch)
    for url in ("http://evil.example/x?next=/static_uploads/abc.png", "http://evil.example/a/static_uploads/abc.png#/static_uploads/x"):
        with pytest.raises(common.InvalidInput):
            common.fetch_bytes(url)


@pytest.mark.parametrize("tail", ["../secret", "..", ".hidden", "a/b.png", "a%2f..%2fb.png", "a\\b.png", "", ".ready-1234"])
def test_local_upload_names_cannot_escape_the_upload_directory(tail, monkeypatch):
    _no_network(monkeypatch)
    with pytest.raises(common.InvalidInput):
        common.fetch_bytes("http://testserver/static_uploads/" + tail)


def test_a_real_upload_is_read_from_disk_even_with_a_query_string():
    with open(os.path.join(common.UPLOAD_DIR, "abc123.avi"), "wb") as f:
        f.write(b"video-bytes")
    assert common.fetch_bytes("http://other-host:9/static_uploads/abc123.avi?cache=1") == b"video-bytes"


class _Resp:
    def __init__(self, chunks=(b"data",), status=200):
        self.status_code, self._chunks = status, chunks
        self.headers = {}

    def iter_content(self, chunk_size=0):
        yield from self._chunks

    def close(self):
        pass


def _dns(monkeypatch):
    """IP literals resolve to themselves, 'localhost' to loopback, any other name to a public address."""
    import ipaddress

    def fake(host, port, *a, **k):
        h = host.strip("[]")
        try:
            ipaddress.ip_address(h)
            addr = h
        except ValueError:
            addr = "127.0.0.1" if h == "localhost" else "93.184.216.34"
        return [(2, 1, 6, "", (addr, port or 0))]
    monkeypatch.setattr(common.socket, "getaddrinfo", fake)


def _public_dns(monkeypatch, ip="93.184.216.34"):
    monkeypatch.setattr(common.socket, "getaddrinfo", lambda host, port, *a, **k: [(2, 1, 6, "", (ip, port or 0))])


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/a", "http://localhost/a", "http://10.1.2.3/a", "http://192.168.0.5/a", "http://172.16.0.9/a",
    "http://169.254.169.254/latest/meta-data/", "http://[::1]/a", "http://0.0.0.0/a", "http://100.64.0.1/a",
    "file:///etc/passwd", "ftp://example.com/a", "gopher://example.com/a",
    "http://example.com:8080/a", "http://user:pw@example.com/a", "http:///nohost",
])
def test_remote_downloads_never_reach_internal_or_odd_targets(url, monkeypatch):
    monkeypatch.setenv("ALLOW_REMOTE_URLS", "1")
    _no_network(monkeypatch)
    _dns(monkeypatch)
    with pytest.raises(common.InvalidInput):
        common.fetch_bytes(url)


def test_a_name_that_resolves_to_a_private_address_is_blocked(monkeypatch):
    monkeypatch.setenv("ALLOW_REMOTE_URLS", "1")
    _no_network(monkeypatch)
    _public_dns(monkeypatch, ip="127.0.0.1")
    with pytest.raises(common.InvalidInput):
        common.fetch_bytes("http://rebind.example/a.avi")


def test_public_remote_urls_work_only_when_enabled_and_without_redirects(monkeypatch):
    monkeypatch.setenv("ALLOW_REMOTE_URLS", "1")
    _public_dns(monkeypatch)
    seen = {}

    def fake_get(url, **kw):
        seen.update(kw, url=url)
        return _Resp((b"da", b"ta"))
    monkeypatch.setattr(common.requests, "get", fake_get)
    assert common.fetch_bytes("https://example.com/clip.avi") == b"data"
    assert seen["allow_redirects"] is False and seen["stream"] is True and seen["timeout"]


def test_remote_redirects_are_not_followed(monkeypatch):
    monkeypatch.setenv("ALLOW_REMOTE_URLS", "1")
    _public_dns(monkeypatch)
    monkeypatch.setattr(common.requests, "get", lambda url, **kw: _Resp(status=302))
    with pytest.raises(common.InvalidInput):
        common.fetch_bytes("https://example.com/redirect")


def test_remote_downloads_are_size_capped(monkeypatch):
    monkeypatch.setenv("ALLOW_REMOTE_URLS", "1")
    monkeypatch.setattr(common, "MAX_REMOTE_BYTES", 10)
    _public_dns(monkeypatch)
    monkeypatch.setattr(common.requests, "get", lambda url, **kw: _Resp((b"123456", b"789012")))
    with pytest.raises(common.InvalidInput):
        common.fetch_bytes("https://example.com/huge.avi")


def test_download_errors_do_not_leak_internal_details(monkeypatch):
    monkeypatch.setenv("ALLOW_REMOTE_URLS", "1")
    _public_dns(monkeypatch)

    def fail(url, **kw):
        raise common.requests.ConnectionError("HTTPConnectionPool(host='10.0.0.7', port=5432): refused")
    monkeypatch.setattr(common.requests, "get", fail)
    with pytest.raises(common.InvalidInput) as e:
        common.fetch_bytes("https://example.com/a.avi")
    assert "10.0.0.7" not in str(e.value) and "5432" not in str(e.value)


# ---------- hardening of the process itself ----------

def test_opencv_is_limited_in_how_large_an_image_it_will_decode():
    assert 0 < int(os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"]) <= 100_000_000
