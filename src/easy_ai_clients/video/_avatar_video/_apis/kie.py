"""KIE avatar-video wrapper: one photo lip-synced to an audio track (InfiniteTalk, OmniHuman 2.0).

KIE downloads the photo and the audio itself, so both must be public URLs. The clip lasts as
long as the audio. `text` is the optional scene description (InfiniteTalk requires one and gets a
neutral default). Submission, polling, resume (`submission`) and the billed cost are the ones of
the other KIE video models.
"""

from ... import _kie_video_common as common

DEFAULT_MODEL = common.INFINITALK


def _url(path, url, name):
    if path and not url:
        raise ValueError(f"KIE needs a public {name}_url; a local {name}_path is not supported.")
    return url


def generate_avatar_video(image_path=None, image_url=None, audio_path=None, audio_url=None, text=None,
                          output_path=None, sync=True, **kwargs):
    model = kwargs.pop("model", None) or DEFAULT_MODEL
    kwargs.pop("prompt", None)
    kie_model, task_input = common.build_avatar_task(
        model, image=_url(image_path, image_url, "image"), audio=_url(audio_path, audio_url, "audio"),
        prompt=text, kwargs=kwargs,
    )
    return common.run_task(kie_model, task_input, output_path=output_path, sync=bool(sync), kwargs=kwargs)


def get_generation_status(request_id, **kwargs):
    return common.get_generation_status(request_id, **kwargs)


__all__ = ["DEFAULT_MODEL", "generate_avatar_video", "get_generation_status"]
