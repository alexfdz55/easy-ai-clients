"""Hedra text-to-video wrapper.

MAGI-2 (`model="magi-2"`) goes through the v3 API (`_hedra_v3_common`); with `image_urls`
(and optional `audio_urls`) it is a reference clip. Every other model keeps the legacy gateway.
"""

from ... import _hedra_v3_common as v3
from ..._hedra_common import (
    PROVIDER,
    fetch_generation_status,
    generated_video_inputs,
    hedra_cost,
    hedra_extract_video_url,
    hedra_status_result,
    resolve_model,
    submit_generation,
)
from ..._shared import download_file, merge_extra_payload, normalize_output_path, require_env
from ..post_processing import build_result
from ..pre_processing import prepare_text_to_video

ENV_NAME = "HEDRA_API_KEY"
DEFAULT_MODEL = "minimax-hailuo-2.3-standard-t2v"
COMMON_OPTIONS = {"model", "timeout_seconds", "poll_interval_seconds", "extra_payload"}
GENERATED_INPUT_OPTIONS = {
    "duration_ms",
    "duration_seconds",
    "duration",
    "billing_duration_seconds",
    "aspect_ratio",
    "resolution",
    "batch_size",
    "number_of_videos",
    "enhance_prompt",
    "bounding_box_target",
    "character_orientation",
}


def _selected_model(kwargs):
    return resolve_model(kwargs.get("model"), DEFAULT_MODEL, "text_to_video")


def _build_payload(model_data, prepared, kwargs):
    payload = {
        "type": "video",
        "ai_model_id": model_data["id"],
        "generated_video_inputs": generated_video_inputs(prepared["prompt"], model_data, kwargs),
    }
    if kwargs.get("batch_size") is not None:
        payload["batch_size"] = int(kwargs["batch_size"])
    for name, value in kwargs.items():
        if name not in COMMON_OPTIONS and name not in GENERATED_INPUT_OPTIONS and name not in payload and value is not None:
            payload[name] = value
    if "extra_payload" in kwargs:
        payload = merge_extra_payload(payload, kwargs)
    return payload


def generate_text_to_video(prompt, output_path=None, sync=True, **kwargs):
    if v3.is_v3_model(kwargs.get("model")):
        model = str(kwargs.pop("model")).strip()
        prepared = prepare_text_to_video(prompt, output_path)
        return v3.generate(prepared["prompt"], model=model, image=None, output_path=prepared["output_path"],
                           sync=bool(sync), kwargs=kwargs)
    _, model_data = _selected_model(kwargs)
    prepared = prepare_text_to_video(prompt, output_path)
    payload = _build_payload(model_data, prepared, kwargs)
    cost = hedra_cost(model_data, kwargs)
    require_env(ENV_NAME, "Hedra")
    model_name, request_id, status, video_url, normalized_output_path, raw, extra = submit_generation(
        payload,
        sync,
        prepared["output_path"],
        model_data,
        cost,
        kwargs,
    )
    return build_result(
        PROVIDER,
        model_name,
        status,
        request_id,
        video_url,
        normalized_output_path,
        cost["cost_usd"],
        cost["cost_is_estimated"],
        cost["cost_source"],
        raw,
        extra,
    )


def get_generation_status(request_id, **kwargs):
    if v3.is_v3_model(kwargs.get("model")):
        return v3.get_generation_status(request_id, **kwargs)
    _, model_data = _selected_model(kwargs)
    return hedra_status_result(request_id, model_data, kwargs)


def get_generation_result(request_id, output_path=None, **kwargs):
    _, model_data = _selected_model(kwargs)
    cost = hedra_cost(model_data, kwargs)
    raw, refs = fetch_generation_status(request_id, kwargs)
    video_url = hedra_extract_video_url(raw)
    if not video_url:
        raise RuntimeError(f"Hedra generation {request_id} did not include a downloadable video URL.")
    extra = {**refs, "cost_reason": cost["cost_reason"], "cost_credits": cost["cost_credits"], "credit_source": cost["credit_source"]}
    return build_result(
        PROVIDER,
        model_data["name"],
        "completed",
        request_id,
        video_url,
        normalize_output_path(output_path),
        cost["cost_usd"],
        cost["cost_is_estimated"],
        cost["cost_source"],
        raw,
        extra,
    )


def download_generation(request_id=None, video_url=None, output_path=None, **kwargs):
    if video_url:
        return download_file(video_url, normalize_output_path(output_path))
    if not request_id:
        raise ValueError("request_id or video_url is required.")
    return get_generation_result(request_id, output_path=output_path, **kwargs)
