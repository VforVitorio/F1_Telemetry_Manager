"""The scripted provider returns a benign reply when the queue is empty."""

import requests


def test_empty_queue_falls_back_to_a_benign_default(fake_openai):
    resp = requests.post(f"{fake_openai.url}/chat/completions", json={"messages": []}, timeout=5)
    assert resp.status_code == 200
    assert resp.json()["choices"][0]["message"]["content"] == "(fake default reply)"
