"""KIE text-to-video and reference-to-video wrapper (Wan 3.0, Kling 4.0, MAGI-2).

Without `image_urls` or `audio_urls` it is text-to-video. With them it is a reference clip:
the images give the look of characters and places, the audio samples give the voices.
"""

from ... import _kie_video_common as common
from ..pre_processing import prepare_text_to_video

DEFAULT_MODEL = common.DEFAULT_MODEL


def generate_text_to_video(prompt, output_path=None, sync=True, **kwargs):
    model = kwargs.pop("model", None) or DEFAULT_MODEL
    prepared = prepare_text_to_video(prompt, output_path)
    return common.generate(prepared["prompt"], model=model, image=None, output_path=prepared["output_path"],
                           sync=bool(sync), kwargs=kwargs)


def get_generation_status(request_id, **kwargs):
    return common.get_generation_status(request_id, **kwargs)


__all__ = ["DEFAULT_MODEL", "generate_text_to_video", "get_generation_status"]
