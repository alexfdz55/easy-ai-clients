"""KIE avatar video (InfiniteTalk, OmniHuman 2.0): task input and the shared KIE flow."""

from __future__ import annotations

import json

import pytest

IMAGE = "https://cdn.example.com/face.jpg"
AUDIO = "https://cdn.example.com/voice.mp3"


def _fake(monkeypatch):
    from easy_ai_clients.video import _kie_video_common as common

    calls = []

    def http_json(method, url, headers=None, payload=None, timeout_seconds=None):
        calls.append((method, url, payload))
        if method == "POST":
            return {"code": 200, "data": {"taskId": "t1"}}
        return {"code": 200, "data": {"state": "success", "creditsConsumed": 72,
                                      "resultJson": json.dumps({"resultUrls": ["https://out/v.mp4"]})}}

    monkeypatch.setenv("KIE_API_KEY", "test-kie")
    monkeypatch.setattr(common, "http_json", http_json)
    return calls


def test_infinitetalk_task_is_the_documented_one(monkeypatch):
    from easy_ai_clients import video

    calls = _fake(monkeypatch)
    result = video.avatar_video(image=IMAGE, audio=AUDIO, model="infinitalk/from-audio", api="kie",
                                resolution="720p", seed=5)

    method, url, body = calls[0]
    assert url.endswith("/jobs/createTask")
    assert body == {"model": "infinitalk/from-audio", "input": {
        "audio_url": AUDIO, "image_url": IMAGE, "resolution": "720p", "seed": 10000,
        "prompt": "The person talks naturally to the camera, lips in sync with the audio."}}
    assert (result["status"], result["video_url"], result["cost_usd"]) == ("completed", "https://out/v.mp4", 0.36)


def test_omnihuman_sends_the_photo_as_a_list_and_no_watermark(monkeypatch):
    from easy_ai_clients import video

    calls = _fake(monkeypatch)
    video.avatar_video(image=IMAGE, audio=AUDIO, text="smiles", model="omnihuman-2-0", api="kie")

    assert calls[0][2]["input"] == {"audio_url": AUDIO, "image_urls": [IMAGE], "prompt": "smiles",
                                    "enable_watermark": False}


def test_a_resumed_task_is_not_created_again(monkeypatch):
    from easy_ai_clients import video

    calls = _fake(monkeypatch)
    video.avatar_video(image=IMAGE, audio=AUDIO, model="omnihuman-2-0", api="kie", submission={"taskId": "t1"})

    assert [method for method, _, _ in calls] == ["GET"]


@pytest.mark.parametrize("kwargs", [{"model": "omnihuman-2-0", "resolution": "1080p"},
                                    {"model": "kie/other"}])
def test_unsupported_requests_are_refused_before_sending(monkeypatch, kwargs):
    from easy_ai_clients.video import _kie_video_common as common

    with pytest.raises(ValueError):
        common.build_avatar_task(kwargs.pop("model"), image=IMAGE, audio=AUDIO, prompt=None, kwargs=kwargs)


def test_local_files_are_refused(monkeypatch):
    from easy_ai_clients.video._avatar_video._apis import kie

    with pytest.raises(ValueError):
        kie.generate_avatar_video(image_path="face.jpg", audio_url=AUDIO)
