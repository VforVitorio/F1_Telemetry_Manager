"""Radio routes pick up local transcript writes and optional private caches."""

import json
import sys

import pandas as pd
import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

pytest.importorskip("src.f1_strat_manager.gp_slugs")
pytest.importorskip("pyarrow")

from backend.api.v1.endpoints import strategy  # noqa: E402

_FILENAME = "Norris_4_20250316_050000.mp3"
_AUDIO_KEY = f"2025/australia/driver_4/{_FILENAME}"
_BASIC_PARAMS = {"gp": "Melbourne", "driver": "NOR"}
_LAP_PARAMS = {**_BASIC_PARAMS, "lap": 3}


@pytest.fixture
def radio_case(monkeypatch, tmp_path):
    monkeypatch.setenv("F1_STRAT_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.delenv("F1_STRAT_TRANSCRIPTS_ROOT", raising=False)
    monkeypatch.setattr(strategy, "_driver_number_to_code", lambda year: {4: "NOR"})
    root = tmp_path / "data"
    corpus = root / "processed/race_radios/2025/australia/radios.parquet"
    local = root / "processed/radio_nlp/2025/australia/transcripts.json"
    app = FastAPI()
    app.include_router(strategy.router, prefix="/api/v1")
    with TestClient(app, base_url="http://testserver/api/v1/strategy/") as client:
        yield client, corpus, local


def _write_corpus(path, audio_path):
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [
            {
                "driver_number": 4,
                "lap_number": 3,
                "audio_path": audio_path,
                "recording_url": f"https://livetiming.formula1.com/static/2025/test/{_FILENAME}",
            }
        ]
    ).to_parquet(path, index=False)


def _write_transcript(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({_AUDIO_KEY: {"text": text}}), encoding="utf-8")


def test_radio_uses_private_cache_for_recordings_without_audio_paths(
    radio_case, monkeypatch, tmp_path
):
    pytest.importorskip("src.f1_strat_manager.radio_cache")
    client, corpus, local = radio_case
    assert client.get("radio-laps", params=_BASIC_PARAMS).json() == {"drivers": []}
    _write_corpus(corpus, None)
    lap = client.get("radio-laps", params=_BASIC_PARAMS).json()["drivers"][0]["laps"][0]
    assert lap == {"lap": 3, "text": "", "has_transcript": False, "audio_path": _AUDIO_KEY}

    private = tmp_path / "private"
    monkeypatch.setenv("F1_STRAT_TRANSCRIPTS_ROOT", str(private))
    _write_transcript(private / "2025/australia/transcripts.json", "Private text")
    assert (
        client.get("radio-transcript", params=_LAP_PARAMS).json()["messages"][0]["text"]
        == "Private text"
    )

    _write_transcript(local, "Local text")
    assert (
        client.get("radio-laps", params=_BASIC_PARAMS).json()["drivers"][0]["laps"][0]["text"]
        == "Local text"
    )


def test_radio_works_with_parent_before_shared_transcript_helpers(radio_case, monkeypatch):
    client, corpus, local = radio_case
    monkeypatch.setitem(sys.modules, "src.f1_strat_manager.radio_cache", None)
    _write_corpus(corpus, _AUDIO_KEY.replace("/", "\\"))
    assert (
        client.get("radio-transcript", params=_LAP_PARAMS).json()["messages"][0]["text"]
        == "[no transcript available]"
    )
    _write_transcript(local, "New transcript")
    assert (
        client.get("radio-transcript", params=_LAP_PARAMS).json()["messages"][0]["text"]
        == "New transcript"
    )
