# Vivix Image To Video API

## Overview

Same adapter as [text to video](../text_to_video/vivix.md) (`VIVIX_API_KEY`, `api.vivix.ai`).
The image is the exact first frame (`first_frame_image`); `end_image_url` pins the last one, and
the same image twice gives a loop. A frame cannot be combined with references: for a reference
clip use `video.text_to_video(api="vivix", image_urls=[...])`.

`image_url` (public URL) or `image_path` (local file) is uploaded to `/v1/files/images` first.

## Current Wrapper Default

`vivix-w1.2`

## Parameters

Required input: `prompt` and `image_url` or `image_path`.

Accepted kwargs: as for text to video, plus `end_image_url`. Models, limits, errors and
pricing are the same.
