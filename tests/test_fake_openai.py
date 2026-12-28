"""Loopback HTTP checks for the provider stub used by the SSE journeys."""

from __future__ import annotations

import json

import requests


def test_models_endpoint_lists_the_fake_model(fake_openai):
    resp = requests.get(f"{fake_openai.url}/models", timeout=5)
    assert resp.status_code == 200
    ids = [m["id"] for m in resp.json()["data"]]
    assert "fake-model" in ids


def test_completions_are_served_in_fifo_order(fake_openai):
    fake_openai.push_text("first").push_text("second")

    first = requests.post(f"{fake_openai.url}/chat/completions", json={"messages": []}, timeout=5)
    second = requests.post(f"{fake_openai.url}/chat/completions", json={"messages": []}, timeout=5)

    assert first.json()["choices"][0]["message"]["content"] == "first"
    assert second.json()["choices"][0]["message"]["content"] == "second"


def test_empty_queue_falls_back_to_a_benign_default(fake_openai):
    resp = requests.post(f"{fake_openai.url}/chat/completions", json={"messages": []}, timeout=5)
    assert resp.status_code == 200
    assert resp.json()["choices"][0]["message"]["content"] == "(fake default reply)"


def test_tool_call_completion_encodes_arguments_as_json_string(fake_openai):
    fake_openai.push_tool_call("predict_pace", {"driver": "VER", "lap": 30})

    resp = requests.post(f"{fake_openai.url}/chat/completions", json={"messages": []}, timeout=5)
    message = resp.json()["choices"][0]["message"]

    assert message["content"] is None
    call = message["tool_calls"][0]
    assert call["function"]["name"] == "predict_pace"
    # arguments must be a JSON-encoded *string*, per the OpenAI wire protocol.
    assert json.loads(call["function"]["arguments"]) == {"driver": "VER", "lap": 30}


def test_requests_are_recorded_for_inspection(fake_openai):
    requests.post(
        f"{fake_openai.url}/chat/completions",
        json={"messages": [{"role": "user"}], "tools": [1]},
        timeout=5,
    )

    assert len(fake_openai.requests) == 1
    assert fake_openai.requests[0]["tools"] == [1]
