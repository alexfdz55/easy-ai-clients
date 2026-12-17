"""Vivix W1.2 video without real provider calls."""

from __future__ import annotations

import pytest

from easy_ai_clients import video
from easy_ai_clients.video import _vivix_video_common as common
from easy_ai_clients.video._shared import NoJobCreated

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
MP3 = b"ID3" + b"\x00" * 32


@pytest.fixture
def vivix(monkeypatch):
    """Fake Vivix API: records every call and answers from `state`."""
    monkeypatch.setenv("VIVIX_API_KEY", "test-vivix")
    state = {"calls": [], "uploads": [],
             "create": {"code": 0, "message": "success", "data": {"results": [{"job_id": "job_1", "status": "queued"}]}},
             "jobs": []}

    def fake_http_json(method, url, headers=None, payload=None, timeout_seconds=None):
        state["calls"].append({"method": method, "url": url, "headers": headers, "payload": payload})
        if url.endswith("/v1/videos/jobs"):
            return state["create"]
        return state["jobs"].pop(0)

    def fake_upload(source, kind, timeout_seconds=None, api_key=None):
        state["uploads"].append((source, kind))
        if common.is_vivix_url(source):
            return source
        return f"https://static.vivi-x.ai/{kind}s/{len(state['uploads'])}"

    monkeypatch.setattr(common, "http_json", fake_http_json)
    monkeypatch.setattr(common, "upload_file", fake_upload)
    return state


def _created(state):
    calls = [call for call in state["calls"] if call["url"].endswith("/v1/videos/jobs")]
    assert len(calls) == 1
    return calls[0]


def _done(url="https://static.vivi-x.ai/videos/v.mp4"):
    return {"code": 0, "data": {"job_id": "job_1", "status": "succeeded", "video_url": url}}


def test_reference_clip_uploads_media_and_submits_once(vivix):
    receipts = []
    result = video.text_to_video(
        "Image 1 walks in. Audio 1 is her voice.", api="vivix", sync=False,
        image_urls=["https://x/a.jpg", "https://v.vivix.ai/images/b.jpg"], audio_urls=["https://x/a.mp3"],
        duration_seconds=7.2, resolution="2k", aspect_ratio="9:16", seed=7, on_submitted=receipts.append,
    )

    created = _created(vivix)
    assert created["headers"]["Authorization"] == "Bearer test-vivix"
    assert created["payload"] == {
        "model": "vivix-w1.2", "seed": 7,
        "jobs": [{
            "prompt": "Image 1 walks in. Audio 1 is her voice.", "duration": 8, "aspect_ratio": "9:16",
            "resolution": "1440p",
            "ref_images": [{"url": "https://static.vivi-x.ai/images/1"}, {"url": "https://v.vivix.ai/images/b.jpg"}],
            "ref_audios": [{"url": "https://static.vivi-x.ai/audios/3"}],
        }],
    }
    assert [kind for _, kind in vivix["uploads"]] == ["image", "image", "audio"]
    assert result["status"] == "submitted"
    assert result["request_id"] == "job_1"
    assert receipts == [{"provider": "vivix", "model": "vivix-w1.2", "job_id": "job_1", "request_id": "job_1"}]
    # 8 s at 1440p (0.015) + one image request (0.015) + one 5-second audio block (0.003).
    assert result["cost_usd"] == pytest.approx(0.138)
    assert result["cost_is_estimated"] is True


def test_image_to_video_pins_first_and_last_frame_and_waits(vivix, tmp_path, monkeypatch):
    vivix["jobs"] = [{"code": 0, "data": {"status": "processing"}}, _done()]
    monkeypatch.setattr(common, "download_file", lambda url, path: path)
    result = video.image_to_video(
        "She turns around.", api="vivix", image_url="https://x/first.png", end_image_url="https://x/last.png",
        duration=5, resolution="720p", model="vivix-w1.2-fast", poll_interval_seconds=0.01,
        output_path=str(tmp_path / "out.mp4"),
    )
    job = _created(vivix)["payload"]["jobs"][0]
    assert job["first_frame_image"] == "https://static.vivi-x.ai/images/1"
    assert job["last_frame_image"] == "https://static.vivi-x.ai/images/2"
    assert "ref_images" not in job
    assert result["status"] == "completed"
    assert result["video_url"] == "https://static.vivi-x.ai/videos/v.mp4"
    assert result["model"] == "vivix-w1.2-fast"
    assert result["cost_usd"] == pytest.approx(0.08)


@pytest.mark.parametrize("kwargs, message", [
    ({"duration": 16}, "5 to 15 s"),
    ({"aspect_ratio": "21:9"}, "Aspect ratio"),
    ({"image_urls": ["u"] * 9}, "8 reference images"),
    ({"audio_urls": ["u"] * 5}, "4 reference audios"),
    ({"resolution": "4k"}, "Resolution"),
])
def test_rejected_before_any_call(vivix, kwargs, message):
    result = video.text_to_video("x", api="vivix", sync=False, **kwargs)
    assert result["error"]["type"] == "ValueError"
    assert message in result["error"]["message"]
    assert vivix["calls"] == []


def test_frame_and_references_cannot_mix(vivix):
    result = video.image_to_video("x", api="vivix", sync=False, image_url="https://x/a.png",
                                  image_urls=["https://x/b.png"])
    assert "cannot be combined" in result["error"]["message"]


@pytest.mark.parametrize("code, status, policy", [(30006, 429, False), (10005, 402, False), (30001, 403, True)])
def test_refused_submit_is_no_job_created(vivix, code, status, policy):
    vivix["create"] = {"code": code, "message": "nope", "data": None}
    result = video.text_to_video("x", api="vivix", sync=False)
    assert result["error"]["type"] == "NoJobCreated"
    assert result["error"]["http_status"] == status
    assert ("content policy" in result["error"]["message"]) is policy


def test_failed_job_is_provider_job_error(vivix):
    vivix["jobs"] = [{"code": 0, "data": {"status": "failed", "error": {"code": "generation_failed", "message": "x"}}}]
    result = video.text_to_video("x", api="vivix", poll_interval_seconds=0.01)
    assert result["error"]["type"] == "ProviderJobError"
    assert "generation_failed" in result["error"]["message"]


def test_resume_from_submission_does_not_submit_again(vivix, monkeypatch):
    vivix["jobs"] = [_done()]
    result = video.text_to_video("x", api="vivix", submission={"job_id": "job_9"}, poll_interval_seconds=0.01)
    assert not [call for call in vivix["calls"] if call["url"].endswith("/v1/videos/jobs")]
    assert result["request_id"] == "job_9"


def test_status_maps_vivix_states(vivix):
    vivix["jobs"] = [_done()]
    status = video.get_status(api="vivix", operation="text_to_video", request_id="job_1")
    assert status["status"] == "completed"


def test_sniff_media_reads_the_bytes_not_the_name():
    assert common.sniff_media(PNG) == ("image", "image/png")
    assert common.sniff_media(b"\xff\xd8\xff\xe0" + b"\x00" * 8) == ("image", "image/jpeg")
    assert common.sniff_media(MP3) == ("audio", "audio/mpeg")
    assert common.sniff_media(b"RIFF\x00\x00\x00\x00WAVEfmt ") == ("audio", "audio/wav")
    assert common.sniff_media(b"\x00\x00\x00\x18ftypisom") == ("video", "video/mp4")
    assert common.sniff_media(b"hello") is None


def test_upload_sends_the_real_type(monkeypatch):
    monkeypatch.setenv("VIVIX_API_KEY", "test-vivix")
    sent = {}

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {"code": 0, "data": {"url": "https://static.vivi-x.ai/images/x.png"}}

    def fake_post(url, headers=None, timeout=None, files=None):
        sent.update(url=url, file=files["file"])
        return Response()

    import requests
    monkeypatch.setattr(common, "_read_source", lambda source, timeout: (PNG, "sheet.jpg"))
    monkeypatch.setattr(requests, "post", fake_post)
    assert common.upload_file("https://x/sheet.jpg", "image") == "https://static.vivi-x.ai/images/x.png"
    assert sent["url"].endswith("/v1/files/images")
    assert sent["file"][0] == "sheet.png"
    assert sent["file"][2] == "image/png"


def test_upload_of_wrong_kind_is_refused(monkeypatch):
    monkeypatch.setenv("VIVIX_API_KEY", "test-vivix")
    monkeypatch.setattr(common, "_read_source", lambda source, timeout: (MP3, "voice.mp3"))
    with pytest.raises(NoJobCreated, match="415"):
        common.upload_file("https://x/voice.mp3", "image")


def test_data_url_is_decoded_before_upload():
    import base64
    content, _ = common._read_source("data:image/jpeg;base64," + base64.b64encode(PNG).decode(), 5)
    assert content == PNG


def test_api_key_picks_the_account_for_submit_and_poll(vivix):
    vivix["jobs"] = [_done()]
    video.text_to_video("x", api="vivix", api_key="other-account", poll_interval_seconds=0.01)
    assert {call["headers"]["Authorization"] for call in vivix["calls"]} == {"Bearer other-account"}


def test_result_and_download_by_job_id(vivix, tmp_path, monkeypatch):
    monkeypatch.setattr(common, "download_file", lambda url, path: path)
    vivix["jobs"] = [_done(), _done()]
    result = video.get_result("image_to_video", "job_1", api="vivix", output_path=str(tmp_path / "a.mp4"),
                              duration_seconds=5, resolution="1080p")
    assert result["status"] == "completed"
    assert result["video_url"] == "https://static.vivi-x.ai/videos/v.mp4"
    assert result["cost_usd"] == pytest.approx(0.05)
    downloaded = video.download("text_to_video", request_id="job_1", api="vivix", output_path=str(tmp_path / "b.mp4"))
    assert downloaded["output_path"].endswith("b.mp4")


def test_download_by_url_does_not_query_the_job(vivix, tmp_path, monkeypatch):
    monkeypatch.setattr(common, "download_file", lambda url, path: path)
    result = video.download("image_to_video", video_url="https://static.vivi-x.ai/v.mp4", api="vivix",
                            output_path=str(tmp_path / "c.mp4"))
    assert result["output_path"].endswith("c.mp4")
    assert vivix["calls"] == []


def test_result_of_a_running_job_is_an_error(vivix):
    vivix["jobs"] = [{"code": 0, "data": {"status": "processing"}}]
    result = video.get_result("text_to_video", "job_1", api="vivix")
    assert "still processing" in result["error"]["message"]
