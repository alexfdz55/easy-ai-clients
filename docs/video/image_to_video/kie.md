# KIE Image To Video API

## Overview

Same transport as [KIE text to video](../text_to_video/kie.md). The image must be a public
URL (`image` or `image_url`); local paths are rejected.

## Current Wrapper Default

`wan/3-0-video` (Wan 3.0)

## How each model takes the image

| Model | First frame | Last frame |
| --- | --- | --- |
| `wan/3-0-video` | `first_frame_url` (the exact first frame) | `end_image_url` → `last_frame_url` |
| `magi-2` | `magi-2/image-to-video` with `first_frame_url`; no `aspect_ratio` (it follows the image) | `end_image_url` → `last_frame_url` |
| `kling-4.0/reference-to-video` | No first-frame field: the image travels as `@image_1` and the prompt names it as the opening frame | not accepted |

## Parameters

Required inputs: `prompt` and `image` / `image_url`.

Same kwargs, async controls (`webhook_url`, `on_submitted`, `submission`), errors and pricing
as [KIE text to video](../text_to_video/kie.md).
