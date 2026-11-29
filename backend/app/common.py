"""Shared plumbing: upload storage, file_url resolution, and the InvalidInput error."""
import ipaddress
import os
import re
import socket
import time
import uuid
from typing import Optional
from urllib.parse import urlsplit

import requests
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .accounts.deps import optional_user
from .accounts.history import remember_upload

UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(os.path.dirname(__file__), "static_uploads"))
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_REMOTE_BYTES = 200 * 1024 * 1024
MAX_VIDEO_FRAMES = int(os.environ.get("MAX_VIDEO_FRAMES", "3000"))
MAX_FRAME_PIXELS = 4096 * 4096
UPLOAD_PREFIX = "/static_uploads/"
# Only these kinds of file are kept with their own extension; anything else is stored as .bin, so an upload can never
# be served back as a web page, script or image format a browser would run.
ALLOWED_UPLOAD_EXTENSIONS = frozenset({
    ".avi", ".mp4", ".mov", ".mkv", ".webm", ".m4v",
    ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff",
    ".csv", ".txt", ".npy", ".npz", ".dcm",
})
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

os.makedirs(UPLOAD_DIR, mode=0o750, exist_ok=True)

router = APIRouter(tags=["uploads"])


class InvalidInput(ValueError):
    """Raised when an uploaded file is the wrong kind of media for this model."""


async def invalid_input_handler(request, exc: InvalidInput):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


class SafeStaticFiles(StaticFiles):
    """Uploads are user content: always a download, never a page, and sandboxed even if a browser opens one."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Content-Disposition"] = "attachment"
        response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


# ---------- uploads ----------

def _safe_extension(filename: Optional[str]) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    return ext if ext in ALLOWED_UPLOAD_EXTENSIONS else ".bin"


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


@router.post("/uploads")
async def upload_file(request: Request, file: UploadFile = File(...), user=Depends(optional_user)):
    name = f"{uuid.uuid4().hex}{_safe_extension(file.filename)}"
    path = os.path.join(UPLOAD_DIR, name)
    size = 0
    try:
        with open(path, "wb") as out:  # streamed to disk in pieces: a large file never sits in memory
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="File is larger than 200 MB.")
                out.write(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    except BaseException:
        _remove_quietly(path)
        raise
    remember_upload(name, file.filename or name, user["id"] if user else None)
    base = str(request.base_url).rstrip("/")
    return {"file_url": f"{base}{UPLOAD_PREFIX}{name}"}


# ---------- reading what a file_url points at ----------

def remote_urls_allowed() -> bool:
    """Analysing files by arbitrary web address is off unless ALLOW_REMOTE_URLS is set: it makes the server fetch for you."""
    return os.environ.get("ALLOW_REMOTE_URLS", "").lower() in ("1", "true", "yes")


def _local_upload_name(file_url: str) -> Optional[str]:
    """The stored file name when file_url points at our own uploads, None when it points elsewhere."""
    path = urlsplit(file_url).path
    if not path.startswith(UPLOAD_PREFIX):
        return None
    name = path[len(UPLOAD_PREFIX):]
    if not _SAFE_NAME.match(name):
        raise InvalidInput("That file reference is not valid; please upload the file again.")
    return name


def _check_remote_target(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise InvalidInput("Only http and https links can be analysed.")
    if parts.username or parts.password:
        raise InvalidInput("Links with embedded credentials are not allowed.")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise InvalidInput("That link is not valid.")
    if port not in (80, 443):
        raise InvalidInput("Only the standard web ports are allowed.")
    try:
        infos = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise InvalidInput("Could not find that host.")
    if not infos:
        raise InvalidInput("Could not find that host.")
    for info in infos:  # every address the name resolves to must be a public one
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global:
            raise InvalidInput("That address is not reachable from this service.")


def _download(url: str) -> bytes:
    _check_remote_target(url)
    deadline = time.monotonic() + 60
    try:
        r = requests.get(url, timeout=(5, 30), stream=True, allow_redirects=False, headers={"User-Agent": "arterion"})
    except requests.RequestException:
        raise InvalidInput("Could not download the file.")
    try:
        if r.status_code != 200:
            raise InvalidInput("The link did not return a file.")
        declared = r.headers.get("Content-Length", "")
        if declared.isdigit() and int(declared) > MAX_REMOTE_BYTES:
            raise InvalidInput("The linked file is larger than 200 MB.")
        data = bytearray()
        for chunk in r.iter_content(64 * 1024):
            data += chunk
            if len(data) > MAX_REMOTE_BYTES:
                raise InvalidInput("The linked file is larger than 200 MB.")
            if time.monotonic() > deadline:
                raise InvalidInput("The download took too long.")
        return bytes(data)
    except requests.RequestException:
        raise InvalidInput("Could not download the file.")
    finally:
        r.close()


def fetch_bytes(file_url: str) -> bytes:
    """Read an uploaded file straight from disk. Other addresses are fetched only when ALLOW_REMOTE_URLS is set."""
    name = _local_upload_name(file_url)
    if name is not None:
        path = os.path.join(UPLOAD_DIR, name)
        if not os.path.isfile(path):
            raise InvalidInput("Uploaded file was not found; please upload it again.")
        with open(path, "rb") as f:
            return f.read()
    if not remote_urls_allowed():
        raise InvalidInput("Only files uploaded through this service can be analysed.")
    return _download(file_url)


# ---------- limits for decoding untrusted media ----------

def check_frame_count(count: int) -> None:
    if count > MAX_VIDEO_FRAMES:
        raise InvalidInput(f"This video has more than {MAX_VIDEO_FRAMES} frames, which is more than this service will process.")


def check_frame_size(width: int, height: int) -> None:
    if width * height > MAX_FRAME_PIXELS:
        raise InvalidInput("The frames in this video are larger than this service will process.")
