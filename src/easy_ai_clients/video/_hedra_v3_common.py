"""Hedra v3 API helpers (`https://api.hedra.com/v3`), used for MAGI-2 (Sand AI).

The v3 API is not the legacy `web-app/public` gateway that the other Hedra models use:

- it bills a prepaid USD wallet, separate from the Studio plan credits;
- `POST /v3/models/<model>` with `{"input": {...}}` and an optional `Idempotency-Key` header
  returns `{"job_id", "status", "status_url", "result_url"}`;
- `GET /v3/jobs/<job_id>/status` gives the status (`IN_QUEUE`, `IN_PROGRESS`, `COMPLETED`,
  `FAILED`) and `GET /v3/jobs/<job_id>` the outputs (`outputs[].url`) and, when known, `cost`
  and `currency`;
- **external URLs are not accepted as media** (checked on 2026-12-04, HTTP 400): every image and
  audio is uploaded first with `POST /v3/files` (multipart field `file`); the returned `url`
  lasts about one hour and goes in the input as `{"source": "url", "url": ...}`.

MAGI-2 inputs (`api.hedra.com/v3/models/magi-2/openapi.json`): `prompt` (up to 15,000),
`aspect_ratio` (16:9, 9:16, 4:3, 3:4, 1:1), `duration_ms` (4000 to 30000 in steps of 1000),
`resolution` (1080p) and `generate_audio` are common to the three modes; image-to-video adds
`start_image` (and `end_image`); reference-to-video adds `images` (1 to 10) and optional
`audios` (1 to 5, 2 s or more) and `videos` (1 to 5, 2 s or more, up to 524 MB each). A first
frame cannot be combined with references, and voices and videos need at least one reference
image. A reference video guides the motion: in a paid test (2026-12-05) two people took the place
and every gesture of the two people of the video, second by second. It does not change the price,
which counts only the seconds of the output.
"""

from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .._submission_hooks import run_on_submitted
from ._shared import (
    NoJobCreated,
    ProviderJobError,
    ProviderJobTimeout,
    download_file,
    http_json,
    normalize_output_path,
    normalize_result,
    require_env,
)

PROVIDER = "hedra"
ENV_NAME = "HEDRA_API_KEY"
BASE_URL = "https://api.hedra.com/v3"
MAGI_2 = "magi-2"
#: Models served by the v3 API; every other Hedra model keeps the legacy gateway.
V3_MODELS = frozenset({MAGI_2})
#: Published price (2026-12-04, `POST /v3/models/magi-2/estimate`), used only when a job brings no cost.
PRICE_PER_SECOND_USD = {MAGI_2: 0.08}
_ASPECT_RATIOS = ("16:9", "9:16", "4:3", "3:4", "1:1")
_DONE = {"COMPLETED"}
_FAILED = {"FAILED", "EXPIRED", "CANCELLED", "CANCELED"}


def is_v3_model(model: Any) -> bool:
    return str(model or "").strip() in V3_MODELS


def _headers(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    return {"Authorization": "Key " + require_env(ENV_NAME, "Hedra"), **(extra or {})}


def problems(*, image: Any = None, end_image: Any = None, references=(), audios=(), videos=()) -> list[str]:
    """What the MAGI-2 schema on Hedra rejects. Empty when the request fits."""
    found = []
    if (references or audios or videos) and (image or end_image):
        found.append("A first or last frame cannot be combined with references: send the frame as one more reference.")
    if end_image and not image:
        found.append("MAGI-2 needs the first frame to use a last frame.")
    if audios and not references:
        found.append("MAGI-2 needs at least one reference image to use voice samples.")
    if videos and not references:
        found.append("MAGI-2 needs at least one reference image to use reference videos.")
    if len(references) > 10:
        found.append(f"MAGI-2 accepts 10 reference images and this request has {len(references)}.")
    if len(audios) > 5:
        found.append(f"MAGI-2 accepts 5 voice samples and this request has {len(audios)}.")
    if len(videos) > 5:
        found.append(f"MAGI-2 accepts 5 reference videos and this request has {len(videos)}.")
    return found


def build_input(prompt: str, kwargs: Mapping[str, Any], *, image: str | None = None) -> dict[str, Any]:
    """The MAGI-2 input with the caller's media references; `upload_media` swaps them for Hedra's."""
    references = [str(url) for url in kwargs.get("image_urls") or () if url]
    audios = [str(url) for url in kwargs.get("audio_urls") or () if url]
    videos = [str(url) for url in kwargs.get("video_urls") or () if url]
    end_image = kwargs.get("end_image_url") or kwargs.get("last_frame") or None
    found = problems(image=image, end_image=end_image, references=references, audios=audios, videos=videos)
    if found:
        raise ValueError(" ".join(found))
    aspect_ratio = str(kwargs.get("aspect_ratio") or "9:16")
    if aspect_ratio not in _ASPECT_RATIOS:
        raise ValueError(f"Aspect ratio {aspect_ratio!r} is not available; use one of {', '.join(_ASPECT_RATIOS)}.")
    resolution = str(kwargs.get("resolution") or "1080p").lower()
    if resolution != "1080p":
        raise ValueError("MAGI-2 on Hedra only renders 1080p.")
    raw = kwargs.get("duration_seconds", kwargs.get("duration", 5))
    try:
        seconds = math.ceil(float(raw) - 1e-9)
    except (TypeError, ValueError):
        seconds = 5
    data: dict[str, Any] = {
        "prompt": prompt,
        "aspect_ratio": aspect_ratio,
        "duration_ms": min(30, max(4, seconds)) * 1000,
        "resolution": "1080p",
        "generate_audio": bool(kwargs.get("generate_audio", True)),
    }
    if references:
        data["images"] = references
        if audios:
            data["audios"] = audios
        if videos:
            data["videos"] = videos
    elif image:
        data["start_image"] = image
        if end_image:
            data["end_image"] = end_image
    return data


def upload_file(source: str, *, timeout_seconds: float | None = None) -> str:
    """Upload a local path or a public URL to `/v3/files`; return the URL the model accepts.

    Any failure is a `NoJobCreated`: the job is created only after every upload succeeds."""
    try:
        return _upload_file(source, timeout_seconds=timeout_seconds)
    except NoJobCreated:
        raise
    except Exception as exc:
        status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
        raise NoJobCreated(f"Hedra file upload failed: {exc}", status_code=status) from exc


def _upload_file(source: str, *, timeout_seconds: float | None = None) -> str:
    import requests

    timeout = float(timeout_seconds or 120)
    if str(source).startswith(("http://", "https://")):
        download = requests.get(source, timeout=timeout)
        download.raise_for_status()
        content = download.content
        name = urlparse(source).path.rsplit("/", 1)[-1] or "media"
        content_type = (download.headers.get("Content-Type") or "").split(";")[0]
    else:
        path = Path(source)
        content = path.read_bytes()
        name = path.name
        content_type = ""
    content_type = content_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
    response = requests.post(f"{BASE_URL}/files", headers=_headers(), timeout=timeout,
                             files={"file": (name, content, content_type)})
    if response.status_code >= 400:
        raise NoJobCreated(f"HTTP {response.status_code}: {response.text[:600]}",
                           status_code=response.status_code)
    url = (response.json() or {}).get("url")
    if not isinstance(url, str) or not url:
        raise RuntimeError("Hedra file upload did not return a url.")
    return url


def upload_media(data: Mapping[str, Any], upload: Callable[[str], str]) -> dict[str, Any]:
    """Swap each media reference for `{"source": "url", "url": <Hedra upload URL>}`."""
    resolved = dict(data)
    for key in ("start_image", "end_image"):
        if resolved.get(key):
            resolved[key] = {"source": "url", "url": upload(resolved[key])}
    for key in ("images", "audios", "videos"):
        if resolved.get(key):
            resolved[key] = [{"source": "url", "url": upload(item)} for item in resolved[key]]
    return resolved


def idempotency_key(model: str, data: Mapping[str, Any], explicit: str | None = None) -> str:
    if explicit:
        return str(explicit)[:255]
    seed = json.dumps([model, dict(data)], sort_keys=True, default=str)
    return "easy-ai-" + hashlib.sha256(seed.encode()).hexdigest()[:48]


def create_job(model: str, data: Mapping[str, Any], *, webhook_url: str | None = None,
               idempotency: str | None = None, upload: Callable[[str], str] | None = None,
               timeout_seconds: float | None = None) -> dict[str, Any]:
    """Upload the media and create the job once. The receipt carries `job_id`."""
    upload = upload or upload_file
    body: dict[str, Any] = {"input": upload_media(data, upload)}
    if webhook_url:
        body["webhook"] = webhook_url
    headers = _headers({"Content-Type": "application/json",
                        "Idempotency-Key": idempotency_key(model, data, idempotency)})
    response = http_json("POST", f"{BASE_URL}/models/{model}", headers=headers, payload=body,
                         timeout_seconds=timeout_seconds or 60)
    job_id = response.get("job_id") if isinstance(response, Mapping) else None
    if not isinstance(job_id, str) or not job_id.strip():
        raise RuntimeError(f"Hedra {model}: the submit answer has no job_id.")
    return {"provider": PROVIDER, "api_version": "v3", "model": model, "job_id": job_id.strip(),
            "request_id": job_id.strip(), "status_url": response.get("status_url"),
            "result_url": response.get("result_url")}


def _error_text(payload: Mapping[str, Any]) -> str:
    error = payload.get("error")
    outputs = payload.get("outputs") if isinstance(payload.get("outputs"), list) else []
    if not error and outputs and isinstance(outputs[0], Mapping):
        error = outputs[0].get("error")
    if isinstance(error, Mapping):
        return f"{error.get('code')}: {error.get('message')}"
    return str(error or payload.get("status") or "failed")


def get_job(job_id: str, *, timeout_seconds: float | None = None) -> dict[str, Any]:
    return dict(http_json("GET", f"{BASE_URL}/jobs/{job_id}", headers=_headers(),
                          timeout_seconds=timeout_seconds or 60) or {})


def get_job_status(job_id: str, *, timeout_seconds: float | None = None) -> dict[str, Any]:
    return dict(http_json("GET", f"{BASE_URL}/jobs/{job_id}/status", headers=_headers(),
                          timeout_seconds=timeout_seconds or 60) or {})


def wait_for_job(job_id: str, *, timeout_seconds: float | None = None,
                 poll_interval_seconds: float | None = None, sleep=time.sleep) -> dict[str, Any]:
    """Poll until done; return the job with its outputs. A failed job is a ProviderJobError."""
    deadline = time.monotonic() + float(timeout_seconds or 900)
    while time.monotonic() < deadline:
        state = str(get_job_status(job_id).get("status") or "").upper()
        if state in _DONE:
            return get_job(job_id)
        if state in _FAILED:
            detail = _error_text(get_job(job_id))
            policy = " content policy" if "MODERATION_FAILED" in detail else ""
            raise ProviderJobError(f"Hedra job failed{policy}: {detail}", request_id=job_id)
        sleep(max(1.0, float(poll_interval_seconds or 5)))
    raise ProviderJobTimeout("Hedra job timed out.", request_id=job_id)


def result_url(job: Mapping[str, Any], job_id: str) -> str:
    for output in job.get("outputs") if isinstance(job.get("outputs"), list) else []:
        if isinstance(output, Mapping) and output.get("url") and output.get("status", "COMPLETED") == "COMPLETED":
            return str(output["url"])
    raise ProviderJobError("Hedra job did not include a video URL.", request_id=job_id)


def job_cost(job: Mapping[str, Any], model: str, duration_ms: int) -> tuple[float, bool, str]:
    """(cost_usd, is_estimated, source): the job's own cost in USD, else the published price."""
    try:
        cost = float(job.get("cost"))
        if str(job.get("currency") or "USD").upper() == "USD" and cost >= 0 and cost == cost:
            return round(cost, 6), False, "provider_billing"
    except (TypeError, ValueError):
        pass
    price = PRICE_PER_SECOND_USD.get(model, 0.0)
    return round(price * duration_ms / 1000, 6), True, "hedra_v3_published_price_2026-12-04"


def generate(prompt: str, *, model: str, image: str | None, output_path: str | None, sync: bool,
             kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """Submit (or resume from `submission`), optionally wait, and return the normalized result."""
    data = build_input(prompt, kwargs, image=image)
    submission = kwargs.get("submission")
    if submission is not None:
        if not isinstance(submission, Mapping):
            raise TypeError("submission must be a dictionary when provided.")
        raw = dict(submission)
    else:
        raw = create_job(model, data, webhook_url=kwargs.get("webhook_url"),
                         idempotency=kwargs.get("idempotency_key"),
                         timeout_seconds=kwargs.get("submit_timeout_seconds"))
        run_on_submitted(kwargs.get("on_submitted"), raw)
    job_id = str(raw.get("job_id") or raw.get("request_id") or "")
    if not job_id:
        raise RuntimeError("Hedra submission did not return a job_id.")
    saved_path = normalize_output_path(output_path)
    if not sync:
        return normalize_result(PROVIDER, model, "submitted", job_id, None, saved_path, None, True, None,
                                {"submission": raw})
    job = wait_for_job(job_id, timeout_seconds=kwargs.get("timeout_seconds"),
                       poll_interval_seconds=kwargs.get("poll_interval_seconds"))
    url = result_url(job, job_id)
    if saved_path:
        saved_path = download_file(url, saved_path)
    cost, estimated, source = job_cost(job, model, data["duration_ms"])
    return normalize_result(PROVIDER, model, "completed", job_id, url, saved_path, cost, estimated, source,
                            {"submission": raw, "result": job})


def get_generation_status(request_id: str, **kwargs) -> dict[str, Any]:
    state = str(get_job_status(request_id, timeout_seconds=kwargs.get("timeout_seconds")).get("status") or "").upper()
    status = "completed" if state in _DONE else "failed" if state in _FAILED else "processing"
    return {"provider": PROVIDER, "request_id": request_id, "status": status}


__all__ = [
    "BASE_URL", "MAGI_2", "PROVIDER", "V3_MODELS", "build_input", "create_job", "generate", "get_generation_status",
    "get_job", "get_job_status", "idempotency_key", "is_v3_model", "job_cost", "problems", "result_url",
    "upload_file", "upload_media", "wait_for_job",
]
