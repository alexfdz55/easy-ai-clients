"""Shared KIE video helpers: Wan 3.0, Kling 4.0, MAGI-2 and the avatar models (InfiniteTalk,
OmniHuman 2.0) through KIE's jobs API.

KIE serves every model through the same two calls: `POST /jobs/createTask` with
`{"model", "input"[, "callBackUrl"]}` and `GET /jobs/recordInfo?taskId=`. The mode comes from
the fields that are sent:

- **Wan 3.0** (`wan/3-0-video`): one model. Text only is text-to-video; `first_frame_url`
  (and `last_frame_url`) animate a frame; `reference_image_urls` and `reference_audio_urls`
  make a reference clip. A first frame cannot be combined with references. Resolution in
  upper case (`720P`).
- **Kling 4.0** (`kling-4.0/reference-to-video`): without materials it is text-to-video. It has
  no first-frame field: the opening image travels as `@image_1`. Each voice goes loose in
  `voices` as `{name, audio_url}`, cited in the prompt as `@name`. Resolution in lower case.
- **MAGI-2** (`magi-2/text-to-video`, `magi-2/image-to-video`, `magi-2/reference-to-video`):
  one model per mode, 1080p only, 4 to 30 s. Image-to-video has no `aspect_ratio` (it follows
  the image).

KIE answers HTTP 200 with an error `code` in the body (402 without balance, 422 invalid): it
is raised as `NoJobCreated("HTTP <code>: ...", status_code=<code>)` (a `ProviderJobError`). A failed task is a
`ProviderJobError`; a moderation refusal says "content policy". The real cost is
`creditsConsumed` times the USD value of one KIE credit.
"""

from __future__ import annotations

import json
import math
import random
import re
import time
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlencode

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

PROVIDER = "kie"
ENV_NAME = "KIE_API_KEY"
JOBS_URL = "https://api.kie.ai/api/v1/jobs"
#: USD value of one KIE credit (kie.ai/pricing, 2026-11-23). Pass `usd_per_credit` to override.
DEFAULT_USD_PER_CREDIT = 0.005

WAN_3 = "wan/3-0-video"
KLING_4 = "kling-4.0/reference-to-video"
MAGI_2_T2V = "magi-2/text-to-video"
MAGI_2_I2V = "magi-2/image-to-video"
MAGI_2_R2V = "magi-2/reference-to-video"
#: Avatar models: one photo lip-synced to an audio track (`video.avatar_video`).
INFINITALK = "infinitalk/from-audio"
OMNIHUMAN_2 = "omnihuman-2-0"

_FAMILY = {WAN_3: "wan3", KLING_4: "kling4", MAGI_2_T2V: "magi2", MAGI_2_I2V: "magi2", MAGI_2_R2V: "magi2"}
_MAGI_BY_MODE = {"text_to_video": MAGI_2_T2V, "image_to_video": MAGI_2_I2V, "reference": MAGI_2_R2V}
_RESOLUTIONS = {"wan3": ("480p", "720p", "1080p"), "kling4": ("720p", "1080p"), "magi2": ("1080p",)}
_MIN_SECONDS = {"wan3": 2, "kling4": 3, "magi2": 4}
_MAX_AUDIOS = {"wan3": 5, "kling4": 3, "magi2": 5}
_MAX_IMAGES = 10
_MODERATION = re.compile(
    r"moderat|policy|sensitive|nsfw|unsafe|prohibit|safety|censor|flagged|violation|审核|违规|敏感",
    re.IGNORECASE,
)
#: Names KIE reserves for its own citations: a voice cannot use them.
_RESERVED = re.compile(
    r"(?:image|video|audio|voice|element|keyframe|object)_\d+|first_frame|last_frame", re.IGNORECASE,
)
DEFAULT_MODEL = WAN_3


def family(model: str) -> str:
    """`wan3`, `kling4` or `magi2` for a KIE video model id; raises for an unknown one."""
    value = str(model or "").strip()
    if value in _FAMILY:
        return _FAMILY[value]
    if value.startswith("magi-2"):
        return "magi2"
    raise ValueError(f"Unsupported KIE video model: {model!r}.")


def kling_voice_names(labels: Sequence[str]) -> list[str]:
    """One stable, unique ASCII name of up to 20 characters per voice: `PabloVoice`."""
    used: set[str] = set()
    names: list[str] = []
    for label in labels:
        ascii_label = unicodedata.normalize("NFKD", str(label or "")).encode("ascii", "ignore").decode()
        ascii_label = re.sub(r"[^A-Za-z0-9_]", "", ascii_label)
        name = f"{ascii_label}Voice"
        if not ascii_label or len(name) > 20 or name.casefold() in used or _RESERVED.fullmatch(name):
            number = 1
            while f"voice{number}" in used:
                number += 1
            name = f"Voice{number}"
        used.add(name.casefold())
        names.append(name)
    return names


def problems(model_family: str, *, image: Any = None, end_image: Any = None,
             references: Sequence[Any] = (), audios: Sequence[Any] = (), videos: Sequence[Any] = ()) -> list[str]:
    """What KIE would reject or silently drop with these materials. Empty when the request fits."""
    found = []
    if videos:
        found.append("Reference videos are not supported by this client.")
    if model_family in ("wan3", "magi2") and (references or audios) and (image or end_image):
        found.append("A first or last frame cannot be combined with references: send the frame as one more reference.")
    if model_family == "kling4" and end_image:
        found.append("Kling 4.0 does not accept a last frame.")
    if model_family == "magi2" and end_image and not image:
        found.append("MAGI-2 needs the first frame to use a last frame.")
    images = len(references) + (1 if model_family == "kling4" and image else 0)
    if images > _MAX_IMAGES:
        found.append(f"The model accepts {_MAX_IMAGES} images and this request has {images}.")
    if len(audios) > _MAX_AUDIOS[model_family]:
        found.append(f"The model accepts {_MAX_AUDIOS[model_family]} voices per clip and this request has {len(audios)}.")
    return found


def _duration(model_family: str, kwargs: Mapping[str, Any]) -> int:
    raw = kwargs.get("duration_seconds", kwargs.get("duration", 5))
    try:
        value = math.ceil(float(raw) - 1e-9)
    except (TypeError, ValueError):
        value = 5
    return max(_MIN_SECONDS[model_family], value)


def _resolution(model_family: str, kwargs: Mapping[str, Any]) -> str:
    default = "1080p" if model_family == "magi2" else "720p"
    value = str(kwargs.get("resolution") or default).strip().lower()
    if value not in _RESOLUTIONS[model_family]:
        raise ValueError(f"Resolution {kwargs.get('resolution')!r} is not available; use one of "
                         f"{', '.join(_RESOLUTIONS[model_family])}.")
    return value.upper() if model_family == "wan3" else value


def _seed(kwargs: Mapping[str, Any]) -> int:
    seed = kwargs.get("seed")
    return int(seed) if seed is not None else random.randint(0, 2**31 - 1)


def build_task(model: str, prompt: str, kwargs: Mapping[str, Any], *, image: str | None = None
               ) -> tuple[str, dict[str, Any]]:
    """The `model` and `input` of the KIE task for this request.

    `image` is the first frame (image-to-video). References travel in `image_urls` and voices
    in `audio_urls`; Kling names each voice from `voice_labels` (or takes ready `voices`)."""
    model_family = family(model)
    references = [str(url) for url in kwargs.get("image_urls") or () if url]
    audios = [str(url) for url in kwargs.get("audio_urls") or () if url]
    end_image = kwargs.get("end_image_url") or kwargs.get("last_frame") or None
    found = problems(model_family, image=image, end_image=end_image, references=references, audios=audios,
                     videos=[url for url in kwargs.get("video_urls") or () if url])
    if found:
        raise ValueError(" ".join(found))
    data: dict[str, Any] = {
        "prompt": prompt,
        "duration": _duration(model_family, kwargs),
        "resolution": _resolution(model_family, kwargs),
        "aspect_ratio": str(kwargs.get("aspect_ratio") or "9:16"),
    }
    if model_family == "wan3":
        data.update(audio=True, seed=_seed(kwargs))
        if references or audios:
            data.update(reference_image_urls=references, reference_audio_urls=audios)
        elif image:
            data["first_frame_url"] = image
            if end_image:
                data["last_frame_url"] = end_image
        return WAN_3, data
    if model_family == "magi2":
        data.update(generate_audio=bool(kwargs.get("generate_audio", True)), seed=_seed(kwargs))
        if references or audios:
            data.update(reference_image_urls=references, reference_audio_urls=audios)
            return MAGI_2_R2V, data
        if image:
            data.pop("aspect_ratio")
            data["first_frame_url"] = image
            if end_image:
                data["last_frame_url"] = end_image
            return MAGI_2_I2V, data
        return MAGI_2_T2V, data
    images = ([image] if image else []) + references
    if images:
        data["image_urls"] = images
    if kwargs.get("voices"):
        data["voices"] = [dict(voice) for voice in kwargs["voices"]]
    elif audios:
        labels = list(kwargs.get("voice_labels") or ())
        names = kling_voice_names([labels[i] if i < len(labels) else "" for i in range(len(audios))])
        data["voices"] = [{"name": name, "audio_url": url} for name, url in zip(names, audios, strict=True)]
    return KLING_4, data


def _headers() -> dict[str, str]:
    return {"Authorization": "Bearer " + require_env(ENV_NAME, "KIE"), "Content-Type": "application/json"}


def create_task(model: str, task_input: Mapping[str, Any], *, callback_url: str | None = None,
                timeout_seconds: float | None = None) -> dict[str, Any]:
    """Create the task once. The receipt carries `taskId` and the model."""
    body: dict[str, Any] = {"model": model, "input": dict(task_input)}
    if callback_url:
        body["callBackUrl"] = callback_url
    response = http_json("POST", f"{JOBS_URL}/createTask", headers=_headers(), payload=body,
                         timeout_seconds=timeout_seconds or 60)
    if not isinstance(response, Mapping):
        raise RuntimeError(f"KIE {model}: the submit answer was not JSON.")
    code = response.get("code")
    if code is not None and str(code) != "200":
        # KIE answered and created no task (no balance, invalid input, model unavailable).
        raise NoJobCreated(f"HTTP {code}: {response.get('msg') or 'KIE task rejected'}",
                           status_code=int(code) if str(code).isdigit() else None)
    data = response.get("data")
    task_id = data.get("taskId") if isinstance(data, Mapping) else None
    if not isinstance(task_id, str) or not task_id.strip():
        raise RuntimeError(f"KIE {model}: the submit answer has no taskId.")
    return {"provider": PROVIDER, "model": model, "taskId": task_id.strip(), "request_id": task_id.strip()}


def get_task(task_id: str, *, timeout_seconds: float | None = None) -> dict[str, Any]:
    response = http_json("GET", f"{JOBS_URL}/recordInfo?{urlencode({'taskId': task_id})}", headers=_headers(),
                         timeout_seconds=timeout_seconds or 60) or {}
    if str(response.get("code")) != "200":
        raise ProviderJobError(f"HTTP {response.get('code')}: {response.get('msg')}", request_id=task_id)
    return dict(response.get("data") or {})


def wait_for_task(task_id: str, *, timeout_seconds: float | None = None,
                  poll_interval_seconds: float | None = None, sleep=time.sleep) -> dict[str, Any]:
    """Poll until `success` or `fail`. A failure is a ProviderJobError; moderation says content policy."""
    deadline = time.monotonic() + float(timeout_seconds or 900)
    while time.monotonic() < deadline:
        data = get_task(task_id)
        state = str(data.get("state") or "").lower()
        if state == "success":
            return data
        if state == "fail":
            detail = f"{data.get('failCode')}: {data.get('failMsg')}"
            policy = " content policy" if _MODERATION.search(detail) else ""
            raise ProviderJobError(f"KIE task failed{policy}: {detail}", request_id=task_id)
        sleep(max(0.5, float(poll_interval_seconds or 3)))
    raise ProviderJobTimeout("KIE task timed out.", request_id=task_id)


def result_url(data: Mapping[str, Any], task_id: str) -> str:
    try:
        urls = json.loads(data.get("resultJson") or "{}").get("resultUrls") or []
        url = urls[0] if isinstance(urls, list) else None
    except (TypeError, ValueError, AttributeError, IndexError):
        url = None
    if not isinstance(url, str) or not url.strip():
        raise ProviderJobError("KIE task did not include a video URL.", request_id=task_id)
    return url.strip()


def billed_cost(data: Mapping[str, Any], usd_per_credit: float | None) -> tuple[float | None, bool, str | None, dict]:
    """(cost_usd, is_estimated, source, details) from `creditsConsumed`; unknown cost stays None."""
    credits = data.get("creditsConsumed")
    try:
        credits = float(credits)
    except (TypeError, ValueError):
        return None, True, None, {}
    rate = float(usd_per_credit or DEFAULT_USD_PER_CREDIT)
    if credits < 0 or credits != credits or credits == float("inf"):
        return None, True, None, {}
    return round(credits * rate, 6), False, "provider_billing", {"provider_credits": credits, "usd_per_credit": rate}


#: What each avatar model accepts (docs.kie.ai, read 2026-12-18).
AVATAR_MODELS: dict[str, dict[str, Any]] = {
    # InfiniteTalk: `image_url`, `audio_url` up to 15 s, a required `prompt`, `480p` (default) or
    # `720p`, optional `seed` in [10000, 1000000]. 3 / 12 KIE credits per second.
    INFINITALK: {"resolutions": ("480p", "720p"), "default_resolution": "480p", "max_audio_seconds": 15,
                 "prompt_required": True, "image_field": "image_url", "seed_range": (10000, 1000000)},
    # OmniHuman 2.0: the photo goes as a one-item `image_urls`; audio of 4 to 300 s; optional
    # `prompt` up to 300 characters; 720p only (no field); `enable_watermark` defaults to true.
    # 14 KIE credits per second of output.
    OMNIHUMAN_2: {"resolutions": ("720p",), "default_resolution": "720p", "max_audio_seconds": 300,
                  "prompt_required": False, "image_field": "image_urls", "prompt_max": 300},
}
_AVATAR_DEFAULT_PROMPT = "The person talks naturally to the camera, lips in sync with the audio."


def build_avatar_task(model: str, *, image: str | None, audio: str | None, prompt: Any,
                      kwargs: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """The `model` and `input` of an avatar task: one public photo URL and one public audio URL."""
    meta = AVATAR_MODELS.get(str(model or "").strip())
    if meta is None:
        raise ValueError(f"Unsupported KIE avatar model: {model!r}. Use one of: {', '.join(AVATAR_MODELS)}.")
    for name, value in (("image_url", image), ("audio_url", audio)):
        if not value or not str(value).lower().startswith(("http://", "https://")):
            raise ValueError(f"KIE avatar video needs a public {name}; KIE downloads the file itself.")
    text = str(prompt or "").strip()
    if not text and meta["prompt_required"]:
        text = _AVATAR_DEFAULT_PROMPT
    data: dict[str, Any] = {"audio_url": str(audio)}
    data[meta["image_field"]] = [str(image)] if meta["image_field"] == "image_urls" else str(image)
    if text:
        data["prompt"] = text[: meta.get("prompt_max", 5000)]
    resolution = str(kwargs.get("resolution") or meta["default_resolution"]).strip().lower()
    if resolution not in meta["resolutions"]:
        raise ValueError(f"Resolution {kwargs.get('resolution')!r} is not available for {model}; "
                         f"use one of {', '.join(meta['resolutions'])}.")
    if len(meta["resolutions"]) > 1:
        data["resolution"] = resolution
    if model == INFINITALK and kwargs.get("seed") is not None:
        low, high = meta["seed_range"]
        data["seed"] = max(low, min(high, int(kwargs["seed"])))
    if model == OMNIHUMAN_2:
        data["enable_watermark"] = bool(kwargs.get("enable_watermark", False))
    return model, data


def generate(prompt: str, *, model: str, image: str | None, output_path: str | None, sync: bool,
             kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """Submit (or resume from `submission`), optionally wait, and return the normalized result."""
    kie_model, task_input = build_task(model, prompt, kwargs, image=image)
    return run_task(kie_model, task_input, output_path=output_path, sync=sync, kwargs=kwargs)


def run_task(kie_model: str, task_input: Mapping[str, Any], *, output_path: str | None, sync: bool,
             kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """Create the task once (or resume `submission`), optionally wait, and normalize the result."""
    submission = kwargs.get("submission")
    if submission is not None:
        if not isinstance(submission, Mapping):
            raise TypeError("submission must be a dictionary when provided.")
        raw = dict(submission)
    else:
        raw = create_task(kie_model, task_input, callback_url=kwargs.get("webhook_url"),
                          timeout_seconds=kwargs.get("submit_timeout_seconds"))
        run_on_submitted(kwargs.get("on_submitted"), raw)
    task_id = str(raw.get("taskId") or raw.get("request_id") or "")
    if not task_id:
        raise RuntimeError("KIE video submission did not return a taskId.")
    saved_path = normalize_output_path(output_path)
    if not sync:
        return normalize_result(PROVIDER, kie_model, "submitted", task_id, None, saved_path,
                                None, True, None, {"submission": raw}, {"task_input": task_input})
    data = wait_for_task(task_id, timeout_seconds=kwargs.get("timeout_seconds"),
                         poll_interval_seconds=kwargs.get("poll_interval_seconds"))
    url = result_url(data, task_id)
    if saved_path:
        saved_path = download_file(url, saved_path)
    cost, estimated, source, details = billed_cost(data, kwargs.get("usd_per_credit"))
    result = normalize_result(PROVIDER, kie_model, "completed", task_id, url, saved_path, cost, estimated, source,
                              {"submission": raw, "result": data})
    if details:
        result["cost_details"] = details
    return result


def get_generation_status(request_id: str, **kwargs) -> dict[str, Any]:
    data = get_task(request_id, timeout_seconds=kwargs.get("timeout_seconds"))
    state = str(data.get("state") or "").lower()
    status = {"success": "completed", "fail": "failed"}.get(state, "processing")
    return {"provider": PROVIDER, "request_id": request_id, "status": status, "raw_response": data}


__all__ = [
    "AVATAR_MODELS", "DEFAULT_MODEL", "DEFAULT_USD_PER_CREDIT", "INFINITALK", "KLING_4", "MAGI_2_I2V", "MAGI_2_R2V",
    "MAGI_2_T2V", "OMNIHUMAN_2", "PROVIDER", "WAN_3", "billed_cost", "build_avatar_task", "build_task",
    "create_task", "family", "generate", "get_generation_status", "get_task", "kling_voice_names", "problems",
    "result_url", "run_task", "wait_for_task",
]
