"""MAGI-2 through Hedra's v3 API without real provider calls."""

from __future__ import annotations

import pytest

from easy_ai_clients import video
from easy_ai_clients.video import _hedra_v3_common as v3
from easy_ai_clients.video._shared import NoJobCreated, ProviderJobError


@pytest.fixture
def hedra(monkeypatch):
    """Fake v3 API: uploads return `hedra://<source>`; jobs answer from `state`."""
    monkeypatch.setenv("HEDRA_API_KEY", "test-hedra")
    monkeypatch.setattr(v3.time, "sleep", lambda _seconds: None)
    state = {"calls": [], "uploads": [], "statuses": [], "job": {}, "create_error": None}

    def fake_upload(source, *, timeout_seconds=None):
        state["uploads"].append(source)
        return f"hedra://{source.rsplit('/', 1)[-1]}"

    def fake_http_json(method, url, headers=None, payload=None, timeout_seconds=None):
        state["calls"].append({"method": method, "url": url, "headers": headers, "payload": payload})
        if url.endswith("/models/magi-2"):
            if state["create_error"]:
                raise state["create_error"]
            return {"job_id": "job-1", "status": "IN_QUEUE", "status_url": "s", "result_url": "r"}
        if url.endswith("/status"):
            return {"status": state["statuses"].pop(0)}
        return state["job"]

    monkeypatch.setattr(v3, "upload_file", fake_upload)
    monkeypatch.setattr(v3, "http_json", fake_http_json)
    return state


def _created(state):
    calls = [call for call in state["calls"] if call["url"].endswith("/models/magi-2")]
    assert len(calls) == 1
    return calls[0]


def test_reference_clip_uploads_media_and_submits_once(hedra):
    receipts = []
    result = video.text_to_video(
        "reference image 1 speaks.", model="magi-2", api="hedra", sync=False, duration_seconds=10,
        image_urls=["https://x/a.png", "https://x/b.png"], audio_urls=["https://x/v.mp3"],
        on_submitted=receipts.append, webhook_url="https://back/hook",
    )

    created = _created(hedra)
    assert created["url"] == "https://api.hedra.com/v3/models/magi-2"
    assert created["headers"]["Authorization"] == "Key test-hedra"
    assert created["headers"]["Idempotency-Key"].startswith("easy-ai-")
    assert created["payload"] == {
        "input": {
            "prompt": "reference image 1 speaks.", "aspect_ratio": "9:16", "duration_ms": 10000,
            "resolution": "1080p", "generate_audio": True,
            "images": [{"source": "url", "url": "hedra://a.png"}, {"source": "url", "url": "hedra://b.png"}],
            "audios": [{"source": "url", "url": "hedra://v.mp3"}],
        },
        "webhook": "https://back/hook",
    }
    assert hedra["uploads"] == ["https://x/a.png", "https://x/b.png", "https://x/v.mp3"]
    assert result["status"] == "submitted"
    assert result["request_id"] == "job-1"
    assert receipts[0]["job_id"] == "job-1"
    assert receipts[0]["api_version"] == "v3"


def test_reference_videos_guide_the_motion(hedra):
    video.text_to_video(
        "the woman of reference image 1 performs the dance of reference video 1.", model="magi-2", api="hedra",
        sync=False, duration_seconds=10, image_urls=["https://x/a.webp"], video_urls=["https://x/dance.mp4"],
        generate_audio=False,
    )

    payload = _created(hedra)["payload"]["input"]
    assert payload["images"] == [{"source": "url", "url": "hedra://a.webp"}]
    assert payload["videos"] == [{"source": "url", "url": "hedra://dance.mp4"}]
    assert payload["generate_audio"] is False
    assert hedra["uploads"] == ["https://x/a.webp", "https://x/dance.mp4"]


def test_first_and_last_frame(hedra):
    video.image_to_video("A slow push in.", image="https://x/first.png", model="magi-2", api="hedra",
                         sync=False, end_image_url="https://x/last.png", aspect_ratio="16:9")

    task_input = _created(hedra)["payload"]["input"]
    assert task_input["start_image"] == {"source": "url", "url": "hedra://first.png"}
    assert task_input["end_image"] == {"source": "url", "url": "hedra://last.png"}
    assert "images" not in task_input


def test_same_request_sends_the_same_idempotency_key(hedra):
    video.text_to_video("p", model="magi-2", api="hedra", sync=False, seed=1)
    video.text_to_video("p", model="magi-2", api="hedra", sync=False, seed=1)
    video.text_to_video("p", model="magi-2", api="hedra", sync=False, idempotency_key="clip-42")

    keys = [call["headers"]["Idempotency-Key"] for call in hedra["calls"] if call["url"].endswith("/magi-2")]
    assert keys[0] == keys[1]
    assert keys[2] == "clip-42"


def test_sync_waits_and_reads_the_job_cost(hedra):
    hedra["statuses"] = ["IN_PROGRESS", "COMPLETED"]
    hedra["job"] = {"status": "COMPLETED", "cost": 0.8, "currency": "USD",
                    "outputs": [{"status": "COMPLETED", "url": "https://cdn.hedra.com/v.mp4"}]}

    result = video.text_to_video("p", model="magi-2", api="hedra", duration_seconds=10)

    assert result["status"] == "completed"
    assert result["video_url"] == "https://cdn.hedra.com/v.mp4"
    assert result["cost_usd"] == pytest.approx(0.8)
    assert result["cost_is_estimated"] is False
    assert result["cost_source"] == "provider_billing"


def test_job_without_cost_uses_the_published_price(hedra):
    hedra["statuses"] = ["COMPLETED"]
    hedra["job"] = {"outputs": [{"url": "https://cdn.hedra.com/v.mp4"}]}

    result = video.text_to_video("p", model="magi-2", api="hedra", duration_seconds=6)

    assert result["cost_usd"] == pytest.approx(0.48)
    assert result["cost_is_estimated"] is True


def test_submission_resumes_without_a_new_job(hedra):
    hedra["statuses"] = ["COMPLETED"]
    hedra["job"] = {"outputs": [{"url": "https://cdn.hedra.com/v.mp4"}]}

    result = video.text_to_video("p", model="magi-2", api="hedra", submission={"job_id": "job-7"})

    assert not [call for call in hedra["calls"] if call["url"].endswith("/models/magi-2")]
    assert hedra["uploads"] == []
    assert result["request_id"] == "job-7"


def test_moderation_failure_says_content_policy(hedra):
    hedra["statuses"] = ["FAILED"]
    hedra["job"] = {"status": "FAILED", "error": {"code": "MODERATION_FAILED", "message": "blocked"}}

    result = video.text_to_video("p", model="magi-2", api="hedra")

    assert result["status"] == "failed"
    assert "content policy" in result["error"]["message"]
    assert result["request_id"] == "job-1"


def test_http_error_keeps_its_status(hedra):
    hedra["create_error"] = ProviderJobError("HTTP 402: INSUFFICIENT_BALANCE", status_code=402)

    result = video.text_to_video("p", model="magi-2", api="hedra", sync=False)

    assert result["status"] == "failed"
    assert result["error"]["http_status"] == 402


@pytest.mark.parametrize(
    ("kwargs", "image", "expected"),
    [
        ({"audio_urls": ["https://x/v.mp3"]}, None, "reference image"),
        ({"image_urls": ["https://x/r.png"]}, "https://x/f.png", "cannot be combined"),
        ({"aspect_ratio": "21:9"}, None, "Aspect ratio"),
        ({"resolution": "720p"}, None, "1080p"),
        ({"image_urls": ["https://x/r.png"] * 11}, None, "10 reference images"),
        ({"video_urls": ["https://x/v.mp4"]}, None, "to use reference videos"),
        ({"image_urls": ["https://x/r.png"], "video_urls": ["https://x/v.mp4"] * 6}, None, "5 reference videos"),
        ({"image_urls": ["https://x/r.png"], "video_urls": ["https://x/v.mp4"]}, "https://x/f.png", "cannot be combined"),
    ],
)
def test_requests_the_model_would_reject_fail_before_any_call(hedra, kwargs, image, expected):
    if image:
        result = video.image_to_video("p", image=image, model="magi-2", api="hedra", sync=False, **kwargs)
    else:
        result = video.text_to_video("p", model="magi-2", api="hedra", sync=False, **kwargs)

    assert result["status"] == "failed"
    assert expected in result["error"]["message"]
    assert hedra["calls"] == [] and hedra["uploads"] == []


def test_status_helper_routes_magi2_to_v3(hedra):
    from easy_ai_clients.video._text_to_video._apis import hedra as provider

    hedra["statuses"] = ["IN_PROGRESS"]

    assert provider.get_generation_status("job-1", model="magi-2")["status"] == "processing"
    assert hedra["calls"][0]["url"] == "https://api.hedra.com/v3/jobs/job-1/status"


def test_upload_file_rejects_an_http_error(monkeypatch):
    import requests

    monkeypatch.setenv("HEDRA_API_KEY", "test-hedra")

    class Answer:
        status_code = 402
        text = "INSUFFICIENT_BALANCE"
        content = b"png"
        headers = {"Content-Type": "image/png"}

        def raise_for_status(self):
            return None

    monkeypatch.setattr(requests, "get", lambda *_a, **_k: Answer())
    monkeypatch.setattr(requests, "post", lambda *_a, **_k: Answer())

    with pytest.raises(NoJobCreated) as caught:
        v3.upload_file("https://x/a.png")
    assert caught.value.status_code == 402


def test_a_failed_upload_creates_no_job(monkeypatch):
    import requests

    monkeypatch.setenv("HEDRA_API_KEY", "test-hedra")
    posts = []

    def unreachable(*_args, **_kwargs):
        raise requests.ConnectionError("connection reset")

    monkeypatch.setattr(requests, "get", unreachable)
    monkeypatch.setattr(v3, "http_json", lambda *args, **kwargs: posts.append(args) or {"job_id": "x"})

    result = video.image_to_video("p", image="https://x/a.png", model="magi-2", api="hedra", sync=False)

    assert result["status"] == "failed"
    assert result["error"]["type"] == "NoJobCreated"
    assert "upload failed" in result["error"]["message"]
    assert posts == []
