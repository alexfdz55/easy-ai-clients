"""KIE video (Wan 3.0, Kling 4.0, MAGI-2) without real provider calls."""

from __future__ import annotations

import json

import pytest

from easy_ai_clients import video
from easy_ai_clients.video import _kie_video_common as common


@pytest.fixture
def kie(monkeypatch):
    """Fake KIE jobs API: records every call and answers from `state`."""
    monkeypatch.setenv("KIE_API_KEY", "test-kie")
    state = {"calls": [], "create": {"code": 200, "data": {"taskId": "task-1"}}, "records": []}

    def fake_http_json(method, url, headers=None, payload=None, timeout_seconds=None):
        state["calls"].append({"method": method, "url": url, "headers": headers, "payload": payload})
        if url.endswith("/createTask"):
            return state["create"]
        return state["records"].pop(0)

    monkeypatch.setattr(common, "http_json", fake_http_json)
    return state


def _created(state):
    calls = [call for call in state["calls"] if call["url"].endswith("/createTask")]
    assert len(calls) == 1
    return calls[0]


def _success(url="https://cdn.kie.ai/v.mp4", credits=90):
    return {"code": 200, "data": {"state": "success", "creditsConsumed": credits,
                                  "resultJson": json.dumps({"resultUrls": [url]})}}


def test_wan_reference_clip_submits_once_and_returns_the_receipt(kie):
    receipts = []
    result = video.text_to_video(
        "Image 1 walks in. Audio 1 says hello.", model="wan/3-0-video", api="kie", sync=False,
        image_urls=["https://x/a.png"], audio_urls=["https://x/a.mp3"], duration_seconds=7.2,
        resolution="1080p", aspect_ratio="16:9", seed=7, on_submitted=receipts.append,
        webhook_url="https://back/hook",
    )

    created = _created(kie)
    assert created["headers"]["Authorization"] == "Bearer test-kie"
    assert created["payload"]["model"] == "wan/3-0-video"
    assert created["payload"]["callBackUrl"] == "https://back/hook"
    assert created["payload"]["input"] == {
        "prompt": "Image 1 walks in. Audio 1 says hello.", "duration": 8, "resolution": "1080P",
        "aspect_ratio": "16:9", "audio": True, "seed": 7,
        "reference_image_urls": ["https://x/a.png"], "reference_audio_urls": ["https://x/a.mp3"],
    }
    assert result["status"] == "submitted"
    assert result["request_id"] == "task-1"
    assert receipts == [{"provider": "kie", "model": "wan/3-0-video", "taskId": "task-1", "request_id": "task-1"}]


def test_wan_first_and_last_frame(kie):
    video.image_to_video("A slow push in.", image="https://x/first.png", model="wan/3-0-video", api="kie",
                         sync=False, end_image_url="https://x/last.png", seed=1)

    task_input = _created(kie)["payload"]["input"]
    assert task_input["first_frame_url"] == "https://x/first.png"
    assert task_input["last_frame_url"] == "https://x/last.png"
    assert "reference_image_urls" not in task_input


def test_kling_names_each_voice_and_sends_the_opening_image_first(kie):
    video.image_to_video(
        "@image_1 opens. @PabloVoice: hola.", image="https://x/open.png", model="kling-4.0/reference-to-video",
        api="kie", sync=False, image_urls=["https://x/ref.png"], audio_urls=["https://x/p.mp3", "https://x/m.mp3"],
        voice_labels=["Pablo", "María José Fernández"],
    )

    task_input = _created(kie)["payload"]["input"]
    assert task_input["image_urls"] == ["https://x/open.png", "https://x/ref.png"]
    assert task_input["voices"] == [
        {"name": "PabloVoice", "audio_url": "https://x/p.mp3"},
        {"name": "Voice1", "audio_url": "https://x/m.mp3"},
    ]
    assert task_input["resolution"] == "720p"


@pytest.mark.parametrize(
    ("kwargs", "image", "model"),
    [
        ({}, None, "magi-2/text-to-video"),
        ({"end_image_url": "https://x/l.png"}, "https://x/f.png", "magi-2/image-to-video"),
        ({"image_urls": ["https://x/r.png"], "audio_urls": ["https://x/v.mp3"]}, None, "magi-2/reference-to-video"),
    ],
)
def test_magi2_picks_the_model_for_each_mode(kie, kwargs, image, model):
    if image:
        video.image_to_video("p", image=image, model="magi-2", api="kie", sync=False, **kwargs)
    else:
        video.text_to_video("p", model="magi-2", api="kie", sync=False, **kwargs)

    payload = _created(kie)["payload"]
    assert payload["model"] == model
    assert payload["input"]["resolution"] == "1080p"
    assert payload["input"]["duration"] == 5
    assert ("aspect_ratio" in payload["input"]) is (model != "magi-2/image-to-video")


def test_sync_waits_and_reads_the_billed_cost(kie, monkeypatch):
    monkeypatch.setattr(common.time, "sleep", lambda _seconds: None)
    kie["records"] = [{"code": 200, "data": {"state": "generating"}}, _success(credits=90)]

    result = video.text_to_video("p", model="wan/3-0-video", api="kie", poll_interval_seconds=0.1)

    assert result["status"] == "completed"
    assert result["video_url"] == "https://cdn.kie.ai/v.mp4"
    assert result["cost_usd"] == pytest.approx(0.45)
    assert result["cost_is_estimated"] is False
    assert result["cost_source"] == "provider_billing"
    assert result["cost_details"] == {"provider_credits": 90.0, "usd_per_credit": 0.005}


def test_submission_resumes_without_a_new_task(kie):
    kie["records"] = [_success()]

    result = video.text_to_video("p", model="wan/3-0-video", api="kie",
                                 submission={"provider": "kie", "taskId": "task-9"})

    assert not [call for call in kie["calls"] if call["url"].endswith("/createTask")]
    assert "taskId=task-9" in kie["calls"][0]["url"]
    assert result["request_id"] == "task-9"
    assert result["status"] == "completed"


def test_body_error_code_is_a_failure_with_its_http_status(kie):
    kie["create"] = {"code": 402, "msg": "Credits insufficient"}

    result = video.text_to_video("p", model="wan/3-0-video", api="kie", sync=False)

    assert result["status"] == "failed"
    # KIE answered and created nothing: callers can settle it as refused, not as a doubt.
    assert result["error"]["type"] == "NoJobCreated"
    assert result["error"]["http_status"] == 402
    assert "Credits insufficient" in result["error"]["message"]


def test_model_unavailable_in_the_body_is_no_job_created(kie):
    kie["create"] = {"code": 500, "msg": "The model is currently unavailable"}

    result = video.text_to_video("p", model="wan/3-0-video", api="kie", sync=False)

    assert result["error"]["type"] == "NoJobCreated"
    assert result["error"]["http_status"] == 500


def test_moderation_failure_says_content_policy(kie, monkeypatch):
    monkeypatch.setattr(common.time, "sleep", lambda _seconds: None)
    kie["records"] = [{"code": 200, "data": {"state": "fail", "failCode": "500",
                                             "failMsg": "The content violates our policy"}}]

    result = video.text_to_video("p", model="wan/3-0-video", api="kie")

    assert result["status"] == "failed"
    assert "content policy" in result["error"]["message"]
    assert result["request_id"] == "task-1"


@pytest.mark.parametrize(
    ("model", "kwargs", "image", "expected"),
    [
        ("wan/3-0-video", {"image_urls": ["https://x/r.png"]}, "https://x/f.png", "cannot be combined"),
        ("kling-4.0/reference-to-video", {"end_image_url": "https://x/l.png"}, "https://x/f.png", "last frame"),
        ("kling-4.0/reference-to-video", {"audio_urls": ["https://x/a.mp3"] * 4}, None, "3 voices"),
        ("wan/3-0-video", {"image_urls": ["https://x/r.png"] * 11}, None, "10 images"),
        ("wan/3-0-video", {"video_urls": ["https://x/v.mp4"]}, None, "videos"),
        ("wan/3-0-video", {"resolution": "4k"}, None, "Resolution"),
    ],
)
def test_requests_the_model_would_reject_fail_before_any_call(kie, model, kwargs, image, expected):
    if image:
        result = video.image_to_video("p", image=image, model=model, api="kie", sync=False, **kwargs)
    else:
        result = video.text_to_video("p", model=model, api="kie", sync=False, **kwargs)

    assert result["status"] == "failed"
    assert result["error"]["type"] == "ValueError"
    assert expected in result["error"]["message"]
    assert kie["calls"] == []


def test_local_image_path_is_rejected():
    result = video.image_to_video("p", image="C:/tmp/frame.png", model="wan/3-0-video", api="kie", sync=False)

    assert result["status"] == "failed"
    assert "public image_url" in result["error"]["message"]


def test_on_submitted_errors_reach_the_caller(kie):
    def boom(_receipt):
        raise RuntimeError("could not save the receipt")

    with pytest.raises(RuntimeError, match="could not save the receipt"):
        video.text_to_video("p", model="wan/3-0-video", api="kie", sync=False, on_submitted=boom)
