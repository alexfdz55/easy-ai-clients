"""KIE image-to-video wrapper (Wan 3.0, Kling 4.0, MAGI-2).

Wan 3.0 and MAGI-2 take the image as the exact first frame (and `end_image_url` as the last).
Kling 4.0 has no first-frame field: the image travels as `@image_1` and the prompt names it as
the opening frame.
"""

from ... import _kie_video_common as common
from ..pre_processing import prepare_image_to_video

DEFAULT_MODEL = common.DEFAULT_MODEL


def generate_image_to_video(prompt, image_path=None, image_url=None, output_path=None, sync=True, **kwargs):
    model = kwargs.pop("model", None) or DEFAULT_MODEL
    if image_path and not image_url:
        raise ValueError("KIE needs a public image_url; local image_path is not supported.")
    prepared = prepare_image_to_video(prompt, image_path=None, image_url=image_url, output_path=output_path)
    return common.generate(prepared["prompt"], model=model, image=prepared["image"],
                           output_path=prepared["output_path"], sync=bool(sync), kwargs=kwargs)


def get_generation_status(request_id, **kwargs):
    return common.get_generation_status(request_id, **kwargs)


__all__ = ["DEFAULT_MODEL", "generate_image_to_video", "get_generation_status"]
