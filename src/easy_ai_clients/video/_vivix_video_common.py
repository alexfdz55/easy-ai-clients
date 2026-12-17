"""Shared Vivix helpers: W1.2 video through Vivix's own API (`api.vivix.ai`).

Vivix serves W1.2 with one submit and one poll: `POST /v1/videos/jobs` with
`{"model", "jobs": [one job]}` and `GET /v1/videos/jobs/{job_id}`. There is no mode field: the
mode comes from the materials that are sent.

- **Text to video:** `prompt`, `duration` (5 to 15 s), `aspect_ratio`, `resolution`.
- **First / last frame:** `first_frame_image` and `last_frame_image`.
- **References:** up to 8 `ref_images`, 4 `ref_audios` (15 s each, 20 s in total) and 4
  `ref_videos` (same limits). A first or last frame cannot be combined with references.

Every media URL must come from Vivix's own upload endpoints (`/v1/files/images|audios|videos`):
this client downloads each source and uploads it first. The type is sniffed from the bytes, because
Vivix rejects a file whose content does not match the declared type (a PNG saved as `.jpg`).

Errors come in a `{code, message, data}` envelope. A refused submit is a `NoJobCreated` with the
HTTP status Vivix maps the code to (429 for `10008` rate limit, `30006` workspace concurrency and
`30008` model capacity; 402 without balance). A moderation refusal says "content policy". A failed
job is a `ProviderJobError`.

Vivix reports no cost per job: the result carries the published price (base per second plus the
reference fees) marked as estimated.
"""

from __future__ import annotations

import math
import mimetypes
import time
from collections.abc import Callable, Mapping, Sequence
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

PROVIDER = "vivix"
ENV_NAME = "VIVIX_API_KEY"
BASE_URL = "https://api.vivix.ai"

W1_2 = "vivix-w1.2"
W1_2_AUTO = "vivix-w1.2-auto"
W1_2_FAST = "vivix-w1.2-fast"
W1_2_ULTRAFAST = "vivix-w1.2-ultrafast"
MODELS = (W1_2, W1_2_AUTO, W1_2_FAST, W1_2_ULTRAFAST)
DEFAULT_MODEL = W1_2

RESOLUTIONS = ("720p", "1080p", "1440p")
ASPECT_RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4")
MIN_SECONDS = 5
MAX_SECONDS = 15
MAX_IMAGES = 8
MAX_AUDIOS = 4
MAX_VIDEOS = 4

#: USD per second of output by model and resolution (docs.vivix.ai, W1.2 pricing, read 2026-12-17;
#: the Black Friday rates, kept for a year by the packs bought during the promotion).
PRICE_PER_SECOND_USD = {
    W1_2: {"720p": 0.005, "1080p": 0.010, "1440p": 0.015},
    W1_2_AUTO: {"720p": 0.009, "1080p": 0.019, "1440p": 0.0285},
    W1_2_FAST: {"720p": 0.016, "1080p": 0.030, "1440p": 0.045},
    W1_2_ULTRAFAST: {"720p": 0.028, "1080p": 0.040, "1440p": 0.060},
}
#: Reference fees on top of the base: images per request of 1 to 5 and per image after the 5th,
#: audio per started block of 5 combined seconds, video per reference second by output resolution.
IMAGE_FEE_USD = 0.015
AUDIO_FEE_PER_5S_USD = 0.003
VIDEO_REF_FEE_PER_SECOND_USD = {"720p": 0.06, "1080p": 0.09, "1440p": 0.12}
PRICE_SOURCE = "vivix_published_price_2026-12-17"

#: Envelope codes that mean "try again later" (rate limit, workspace concurrency, capacity).
RETRYABLE_CODES = {10008, 30006, 30008, 50001, 50003}
_POLICY_CODES = {30001, 30009}
_HTTP_BY_CODE = {10001: 401, 10003: 403, 10012: 403, 10010: 400, 10004: 402, 10005: 402, 10008: 429,
                 20004: 400, 20005: 404, 20008: 415, 20019: 400, 30001: 403, 30006: 429, 30008: 429,
                 30009: 403, 50001: 500, 50003: 503}
_VIVIX_HOSTS = ("vivi-x.ai", "vivix.ai")
_KINDS = {"image": "images", "audio": "audios", "video": "videos"}


def normalize_model(model: Any) -> str:
    value = str(model or DEFAULT_MODEL).strip()
    if value not in MODELS:
        raise ValueError(f"Unsupported Vivix video model: {model!r}; use one of {', '.join(MODELS)}.")
    return value


def normalize_resolution(value: Any) -> str:
    text = str(value or "720p").strip().lower()
    text = {"720": "720p", "1080": "1080p", "1k": "1080p", "1440": "1440p", "2k": "1440p"}.get(text, text)
    if text not in RESOLUTIONS:
        raise ValueError(f"Resolution {value!r} is not available; use one of {', '.join(RESOLUTIONS)}.")
    return text


def duration_seconds(kwargs: Mapping[str, Any]) -> int:
    """Whole seconds, rounded up, from `duration_seconds` / `duration` (5 by default)."""
    raw = kwargs.get("duration_seconds", kwargs.get("duration", MIN_SECONDS))
    try:
        value = math.ceil(float(raw) - 1e-9)
    except (TypeError, ValueError):
        value = MIN_SECONDS
    return max(MIN_SECONDS, value)


def _urls(values: Any) -> list[str]:
    return [str(value) for value in values or () if value]


def problems(*, duration: int, image: Any = None, end_image: Any = None, references: Sequence[Any] = (),
             audios: Sequence[Any] = (), videos: Sequence[Any] = (), aspect_ratio: str = "9:16") -> list[str]:
    """What Vivix would reject with these materials. Empty when the request fits."""
    found = []
    if duration > MAX_SECONDS:
        found.append(f"Vivix makes clips of {MIN_SECONDS} to {MAX_SECONDS} s and this request asks for {duration} s.")
    if aspect_ratio not in ASPECT_RATIOS:
        found.append(f"Aspect ratio {aspect_ratio!r} is not available; use one of {', '.join(ASPECT_RATIOS)}.")
    if (image or end_image) and (references or audios or videos):
        found.append("A first or last frame cannot be combined with references: send the frame as one more reference.")
    if len(references) > MAX_IMAGES:
        found.append(f"Vivix accepts {MAX_IMAGES} reference images and this request has {len(references)}.")
    if len(audios) > MAX_AUDIOS:
        found.append(f"Vivix accepts {MAX_AUDIOS} reference audios and this request has {len(audios)}.")
    if len(videos) > MAX_VIDEOS:
        found.append(f"Vivix accepts {MAX_VIDEOS} reference videos and this request has {len(videos)}.")
    return found


def build_job(prompt: str, kwargs: Mapping[str, Any], *, image: str | None = None) -> dict[str, Any]:
    """The one job of the submit, with the media still as their source URLs or paths.

    `image` is the first frame (image-to-video); `end_image_url` the last. References travel in
    `image_urls`, `audio_urls` and `video_urls`."""
    references = _urls(kwargs.get("image_urls"))
    audios = _urls(kwargs.get("audio_urls"))
    videos = _urls(kwargs.get("video_urls"))
    end_image = kwargs.get("end_image_url") or kwargs.get("last_frame") or None
    duration = duration_seconds(kwargs)
    aspect_ratio = str(kwargs.get("aspect_ratio") or "9:16").strip()
    found = problems(duration=duration, image=image, end_image=end_image, references=references, audios=audios,
                     videos=videos, aspect_ratio=aspect_ratio)
    if found:
        raise ValueError(" ".join(found))
    job: dict[str, Any] = {
        "prompt": str(prompt),
        "duration": duration,
        "aspect_ratio": aspect_ratio,
        "resolution": normalize_resolution(kwargs.get("resolution")),
    }
    if image:
        job["first_frame_image"] = str(image)
    if end_image:
        job["last_frame_image"] = str(end_image)
    if references:
        job["ref_images"] = [{"url": url} for url in references]
    if audios:
        job["ref_audios"] = [{"url": url} for url in audios]
    if videos:
        job["ref_videos"] = [{"url": url} for url in videos]
    return job


def estimate_cost(model: str, job: Mapping[str, Any], *, audio_seconds: float | None = None,
                  video_seconds: float | None = None) -> tuple[float, dict[str, Any]]:
    """(USD, details) at the published price: base seconds plus the reference fees.

    Audio and reference-video lengths are not in the job: pass them when known. Unknown audio
    counts one 5-second block per file, unknown video 5 s per file."""
    resolution = job.get("resolution", "720p")
    seconds = int(job.get("duration") or MIN_SECONDS)
    base = PRICE_PER_SECOND_USD[normalize_model(model)][resolution] * seconds
    images = len(job.get("ref_images") or ())
    image_fee = IMAGE_FEE_USD * (1 + max(0, images - 5)) if images else 0.0
    audios = len(job.get("ref_audios") or ())
    if audios:
        total = float(audio_seconds) if audio_seconds else 5.0 * audios
        audio_fee = AUDIO_FEE_PER_5S_USD * math.ceil(total / 5 - 1e-9)
    else:
        audio_fee = 0.0
    videos = len(job.get("ref_videos") or ())
    if videos:
        total = float(video_seconds) if video_seconds else 5.0 * videos
        video_fee = VIDEO_REF_FEE_PER_SECOND_USD[resolution] * total
    else:
        video_fee = 0.0
    total_usd = round(base + image_fee + audio_fee + video_fee, 6)
    return total_usd, {"base_usd": round(base, 6), "image_fee_usd": round(image_fee, 6),
                       "audio_fee_usd": round(audio_fee, 6), "video_fee_usd": round(video_fee, 6),
                       "seconds": seconds, "resolution": resolution}


def _headers(extra: Mapping[str, str] | None = None, api_key: str | None = None) -> dict[str, str]:
    """`api_key` elige la cuenta; sin él, `VIVIX_API_KEY`. Un trabajo y sus archivos viven en
    la cuenta que los creó: se consulta con la misma clave con que se envió."""
    headers = {"Authorization": "Bearer " + (api_key or require_env(ENV_NAME, "Vivix"))}
    headers.update(extra or {})
    return headers


def _envelope_error(response: Any) -> tuple[int | None, str]:
    if not isinstance(response, Mapping):
        return None, "the answer was not JSON"
    try:
        code = int(response.get("code"))
    except (TypeError, ValueError):
        code = None
    return code, str(response.get("message") or "")


def _refused(code: int | None, message: str, what: str) -> NoJobCreated:
    policy = " content policy" if code in _POLICY_CODES else ""
    status = _HTTP_BY_CODE.get(code or 0)
    return NoJobCreated(f"HTTP {status or code}: Vivix {what} refused{policy} ({code}): {message}",
                        status_code=status)


def sniff_media(content: bytes) -> tuple[str, str] | None:
    """(kind, mime) from the leading bytes, or None when it is not a type Vivix accepts."""
    head = content[:64]
    if head.startswith(b"\xff\xd8\xff"):
        return "image", "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image", "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image", "image/webp"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio", "audio/wav"
    if head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "audio", "audio/mpeg"
    if head.startswith(b"OggS"):
        return "audio", "audio/ogg"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video", "video/webm"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"mif1", b"msf1"):
            return "image", "image/heic"
        if brand.startswith(b"M4A"):
            return "audio", "audio/mp4"
        if brand == b"qt  ":
            return "video", "video/quicktime"
        return "video", "video/mp4"
    return None


def is_vivix_url(url: str) -> bool:
    host = (urlparse(str(url)).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in _VIVIX_HOSTS)


def _read_source(source: str, timeout: float) -> tuple[bytes, str]:
    import base64

    import requests

    if str(source).startswith("data:"):
        header, _, data = str(source).partition(",")
        content = base64.b64decode(data) if ";base64" in header else data.encode()
        return content, "media"
    if str(source).startswith(("http://", "https://")):
        download = requests.get(source, timeout=timeout)
        download.raise_for_status()
        return download.content, urlparse(source).path.rsplit("/", 1)[-1] or "media"
    path = Path(source)
    return path.read_bytes(), path.name


def upload_file(source: str, kind: str, *, timeout_seconds: float | None = None,
                api_key: str | None = None) -> str:
    """Upload a local path, a public URL or a data URL to `/v1/files/<kind>s`; return the URL a job accepts.

    A URL already on Vivix's CDN is kept. Any failure is a `NoJobCreated`."""
    if str(source).startswith(("http://", "https://")) and is_vivix_url(source):
        return str(source)
    try:
        return _upload_file(source, kind, timeout_seconds=timeout_seconds, api_key=api_key)
    except NoJobCreated:
        raise
    except Exception as exc:
        status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
        raise NoJobCreated(f"Vivix file upload failed: {exc}", status_code=status) from exc


def _upload_file(source: str, kind: str, *, timeout_seconds: float | None = None,
                 api_key: str | None = None) -> str:
    import requests

    timeout = float(timeout_seconds or 120)
    content, name = _read_source(source, timeout)
    sniffed = sniff_media(content)
    if sniffed is None or sniffed[0] != kind:
        found = sniffed[1] if sniffed else (mimetypes.guess_type(name)[0] or "unknown")
        raise NoJobCreated(f"HTTP 415: Vivix accepts no {found} file as a reference {kind}.", status_code=415)
    mime = sniffed[1]
    extension = mimetypes.guess_extension(mime) or ""
    if extension and not name.lower().endswith(extension):
        name = Path(name).stem + extension
    response = requests.post(f"{BASE_URL}/v1/files/{_KINDS[kind]}", headers=_headers(api_key=api_key), timeout=timeout,
                             files={"file": (name, content, mime)})
    try:
        body = response.json()
    except ValueError:
        body = {}
    code, message = _envelope_error(body)
    if response.status_code >= 400 or code != 0:
        raise _refused(code, message or response.text[:400], "upload")
    url = (body.get("data") or {}).get("url")
    if not isinstance(url, str) or not url:
        raise NoJobCreated("Vivix file upload did not return a url.")
    return url


def upload_media(job: Mapping[str, Any], upload: Callable[[str, str], str]) -> dict[str, Any]:
    """Swap every media source of the job for the URL Vivix returned on upload."""
    resolved = dict(job)
    for key in ("first_frame_image", "last_frame_image"):
        if resolved.get(key):
            resolved[key] = upload(resolved[key], "image")
    for key, kind in (("ref_images", "image"), ("ref_audios", "audio"), ("ref_videos", "video")):
        if resolved.get(key):
            resolved[key] = [{"url": upload(item["url"], kind)} for item in resolved[key]]
    return resolved


def create_job(model: str, job: Mapping[str, Any], *, seed: int | None = None, pe_mode: str | None = None,
               upload: Callable[[str, str], str] | None = None,
               timeout_seconds: float | None = None, api_key: str | None = None) -> dict[str, Any]:
    """Upload the media and submit the job once. The receipt carries `job_id`."""
    upload = upload or (lambda source, kind: upload_file(source, kind, timeout_seconds=timeout_seconds,
                                                         api_key=api_key))
    body: dict[str, Any] = {"model": normalize_model(model), "jobs": [upload_media(job, upload)]}
    if seed is not None:
        body["seed"] = int(seed)
    if pe_mode:
        body["pe_mode"] = str(pe_mode)
    try:
        response = http_json("POST", f"{BASE_URL}/v1/videos/jobs", headers=_headers(api_key=api_key), payload=body,
                             timeout_seconds=timeout_seconds or 60)
    except ProviderJobError as exc:
        # An HTTP error status also carries the envelope: no job exists.
        raise NoJobCreated(str(exc), status_code=exc.status_code) from exc
    code, message = _envelope_error(response)
    if code != 0:
        raise _refused(code, message, "submit")
    results = (response.get("data") or {}).get("results") or []
    job_id = results[0].get("job_id") if results and isinstance(results[0], Mapping) else None
    if not isinstance(job_id, str) or not job_id.strip():
        raise RuntimeError(f"Vivix {model}: the submit answer has no job_id.")
    return {"provider": PROVIDER, "model": body["model"], "job_id": job_id.strip(), "request_id": job_id.strip()}


def get_job(job_id: str, *, timeout_seconds: float | None = None, api_key: str | None = None) -> dict[str, Any]:
    response = http_json("GET", f"{BASE_URL}/v1/videos/jobs/{job_id}", headers=_headers(api_key=api_key),
                         timeout_seconds=timeout_seconds or 60) or {}
    code, message = _envelope_error(response)
    if code != 0:
        raise ProviderJobError(f"HTTP {_HTTP_BY_CODE.get(code or 0, code)}: Vivix job query ({code}): {message}",
                               request_id=job_id, status_code=_HTTP_BY_CODE.get(code or 0))
    return dict(response.get("data") or {})


def wait_for_job(job_id: str, *, timeout_seconds: float | None = None,
                 poll_interval_seconds: float | None = None, sleep=time.sleep,
                 api_key: str | None = None) -> dict[str, Any]:
    """Poll until `succeeded` or `failed`. A failure is a ProviderJobError."""
    deadline = time.monotonic() + float(timeout_seconds or 1800)
    while time.monotonic() < deadline:
        data = get_job(job_id, api_key=api_key)
        state = str(data.get("status") or "").lower()
        if state == "succeeded":
            return data
        if state == "failed":
            error = data.get("error") if isinstance(data.get("error"), Mapping) else {}
            raise ProviderJobError(f"Vivix job failed: {error.get('code')}: {error.get('message')}",
                                   request_id=job_id)
        sleep(max(1.0, float(poll_interval_seconds or 5)))
    raise ProviderJobTimeout("Vivix job timed out.", request_id=job_id)


def result_url(data: Mapping[str, Any], job_id: str) -> str:
    url = data.get("video_url")
    if not isinstance(url, str) or not url.strip():
        raise ProviderJobError("Vivix job did not include a video URL.", request_id=job_id)
    return url.strip()


def generate(prompt: str, *, model: str | None, image: str | None, output_path: str | None, sync: bool,
             kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """Submit (or resume from `submission`), optionally wait, and return the normalized result."""
    model = normalize_model(model)
    job = build_job(prompt, kwargs, image=image)
    cost, details = estimate_cost(model, job, audio_seconds=kwargs.get("audio_seconds"),
                                  video_seconds=kwargs.get("video_seconds"))
    submission = kwargs.get("submission")
    if submission is not None:
        if not isinstance(submission, Mapping):
            raise TypeError("submission must be a dictionary when provided.")
        raw = dict(submission)
    else:
        raw = create_job(model, job, seed=kwargs.get("seed"), pe_mode=kwargs.get("pe_mode"),
                         timeout_seconds=kwargs.get("submit_timeout_seconds"), api_key=kwargs.get("api_key"))
        run_on_submitted(kwargs.get("on_submitted"), raw)
    job_id = str(raw.get("job_id") or raw.get("request_id") or "")
    if not job_id:
        raise RuntimeError("Vivix submission did not return a job_id.")
    saved_path = normalize_output_path(output_path)
    if not sync:
        result = normalize_result(PROVIDER, model, "submitted", job_id, None, saved_path, cost, True, PRICE_SOURCE,
                                  {"submission": raw}, {"job": job})
        result["cost_details"] = details
        return result
    data = wait_for_job(job_id, timeout_seconds=kwargs.get("timeout_seconds"),
                        poll_interval_seconds=kwargs.get("poll_interval_seconds"), api_key=kwargs.get("api_key"))
    url = result_url(data, job_id)
    if saved_path:
        saved_path = download_file(url, saved_path)
    result = normalize_result(PROVIDER, model, "completed", job_id, url, saved_path, cost, True, PRICE_SOURCE,
                              {"submission": raw, "result": data})
    result["cost_details"] = details
    return result


def get_generation_status(request_id: str, **kwargs) -> dict[str, Any]:
    data = get_job(request_id, timeout_seconds=kwargs.get("timeout_seconds"), api_key=kwargs.get("api_key"))
    state = str(data.get("status") or "").lower()
    status = {"succeeded": "completed", "failed": "failed"}.get(state, "processing")
    result = {"provider": PROVIDER, "request_id": request_id, "status": status, "raw_response": data}
    if status == "completed" and data.get("video_url"):
        result["video_url"] = data["video_url"]
    return result


def get_generation_result(request_id: str, output_path: str | None = None, **kwargs) -> dict[str, Any]:
    """The finished job of `request_id` (polled once), downloaded to `output_path` when given.

    The cost is the published price of the job as requested (pass the same kwargs as the
    submit: duration, resolution, references); without them it stays 0 and estimated."""
    data = get_job(request_id, timeout_seconds=kwargs.get("timeout_seconds"), api_key=kwargs.get("api_key"))
    state = str(data.get("status") or "").lower()
    if state == "failed":
        error = data.get("error") if isinstance(data.get("error"), Mapping) else {}
        raise ProviderJobError(f"Vivix job failed: {error.get('code')}: {error.get('message')}",
                               request_id=request_id)
    if state != "succeeded":
        raise ProviderJobError(f"Vivix job {request_id} is still {state or 'unknown'}.", request_id=request_id)
    url = result_url(data, request_id)
    saved_path = normalize_output_path(output_path)
    if saved_path:
        saved_path = download_file(url, saved_path)
    model = normalize_model(kwargs.get("model"))
    cost, details = (None, {})
    if kwargs.get("duration_seconds") or kwargs.get("duration"):
        job = {"duration": duration_seconds(kwargs), "resolution": normalize_resolution(kwargs.get("resolution")),
               "ref_images": [{"url": u} for u in _urls(kwargs.get("image_urls"))],
               "ref_audios": [{"url": u} for u in _urls(kwargs.get("audio_urls"))],
               "ref_videos": [{"url": u} for u in _urls(kwargs.get("video_urls"))]}
        cost, details = estimate_cost(model, job, audio_seconds=kwargs.get("audio_seconds"),
                                      video_seconds=kwargs.get("video_seconds"))
    result = normalize_result(PROVIDER, model, "completed", request_id, url, saved_path, cost, True,
                              PRICE_SOURCE if cost is not None else None, {"result": data})
    if details:
        result["cost_details"] = details
    return result


def download_generation(request_id: str | None = None, video_url: str | None = None,
                        output_path: str | None = None, **kwargs) -> dict[str, Any]:
    """Download a finished clip by its URL, or by its job id (looked up with the same key)."""
    if video_url:
        saved_path = download_file(video_url, normalize_output_path(output_path))
        return normalize_result(PROVIDER, normalize_model(kwargs.get("model")), "completed", request_id, video_url,
                                saved_path, None, True, None, {})
    if not request_id:
        raise ValueError("request_id or video_url is required.")
    return get_generation_result(request_id, output_path=output_path, **kwargs)


__all__ = [
    "BASE_URL", "DEFAULT_MODEL", "download_generation", "get_generation_result", "ENV_NAME", "MODELS", "PRICE_PER_SECOND_USD", "PRICE_SOURCE", "PROVIDER",
    "RETRYABLE_CODES", "W1_2", "W1_2_AUTO", "W1_2_FAST", "W1_2_ULTRAFAST", "build_job", "create_job",
    "duration_seconds", "estimate_cost", "generate", "get_generation_status", "get_job", "is_vivix_url",
    "normalize_model", "normalize_resolution", "problems", "result_url", "sniff_media", "upload_file",
    "upload_media", "wait_for_job",
]
