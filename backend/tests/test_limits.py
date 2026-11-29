"""Hostile or oversized recordings must be refused with a clear message, not exhaust the service's memory."""
import io

from fastapi.testclient import TestClient

from app.arrhythmia import model
from app.main import app

client = TestClient(app)


def _predict(data, name="ecg.csv"):
    url = client.post("/uploads", files={"file": (name, io.BytesIO(data))}).json()["file_url"]
    return client.post("/arrhythmia/predict", json={"file_url": url})


def test_a_recording_with_too_many_samples_is_refused(monkeypatch):
    monkeypatch.setattr(model, "MAX_SAMPLES", 100)
    r = _predict("\n".join(["0.1"] * 500).encode())
    assert r.status_code == 422 and "too long" in r.json()["detail"]


def test_a_file_over_the_size_limit_is_refused_before_it_is_parsed(monkeypatch):
    monkeypatch.setattr(model, "MAX_SIGNAL_BYTES", 50)
    r = _predict(b"0.1\n" * 100)
    assert r.status_code == 422 and "too long" in r.json()["detail"]


def test_millions_of_one_character_lines_are_counted_without_building_rows(monkeypatch):
    monkeypatch.setattr(model, "MAX_SAMPLES", 1000)
    r = _predict(b"1\n" * 5000)
    assert r.status_code == 422 and "too long" in r.json()["detail"]
