"""Vivix image-to-video wrapper (W1.2).

The image is the exact first frame (`first_frame_image`) and `end_image_url` the last. A frame
cannot be combined with references: for a reference clip use `text_to_video` with `image_urls`.
"""

from ... import _vivix_video_common as common
from ..pre_processing import prepare_image_to_video

DEFAULT_MODEL = common.DEFAULT_MODEL


def generate_image_to_video(prompt, image_path=None, image_url=None, output_path=None, sync=True, **kwargs):
    model = kwargs.pop("model", None) or DEFAULT_MODEL
    if image_path and not image_url:
        # A local file is uploaded as is (no data URL).
        prepared = prepare_image_to_video(prompt, image_path=None, image_url=str(image_path), output_path=output_path)
    else:
        prepared = prepare_image_to_video(prompt, image_path=None, image_url=image_url, output_path=output_path)
    return common.generate(prepared["prompt"], model=model, image=prepared["image"],
                           output_path=prepared["output_path"], sync=bool(sync), kwargs=kwargs)


def get_generation_status(request_id, **kwargs):
    return common.get_generation_status(request_id, **kwargs)


__all__ = ["DEFAULT_MODEL", "generate_image_to_video", "get_generation_status"]
