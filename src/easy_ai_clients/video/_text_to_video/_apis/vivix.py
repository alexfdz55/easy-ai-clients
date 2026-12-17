"""Vivix text-to-video and reference-to-video wrapper (W1.2).

Without `image_urls`, `audio_urls` or `video_urls` it is text-to-video. With them it is a reference
clip: images give the look of characters and places, audio the voices, music or ambience, video the
motion or camera. Every media is uploaded to Vivix first.
"""

from ... import _vivix_video_common as common
from ..pre_processing import prepare_text_to_video

DEFAULT_MODEL = common.DEFAULT_MODEL


def generate_text_to_video(prompt, output_path=None, sync=True, **kwargs):
    model = kwargs.pop("model", None) or DEFAULT_MODEL
    prepared = prepare_text_to_video(prompt, output_path)
    return common.generate(prepared["prompt"], model=model, image=None, output_path=prepared["output_path"],
                           sync=bool(sync), kwargs=kwargs)


def get_generation_status(request_id, **kwargs):
    return common.get_generation_status(request_id, **kwargs)


def get_generation_result(request_id, output_path=None, **kwargs):
    return common.get_generation_result(request_id, output_path=output_path, **kwargs)


def download_generation(request_id=None, video_url=None, output_path=None, **kwargs):
    return common.download_generation(request_id=request_id, video_url=video_url, output_path=output_path, **kwargs)


__all__ = ["DEFAULT_MODEL", "generate_text_to_video", "download_generation", "get_generation_result", "get_generation_status"]
