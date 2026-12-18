# KIE Avatar Video API

## Overview

One photo lip-synced to an audio track through KIE's jobs API (`POST /api/v1/jobs/createTask`,
`GET /api/v1/jobs/recordInfo`), the same transport as the KIE video models
([`video/image_to_video/kie.md`](../image_to_video/kie.md)). KIE downloads the photo and the
audio itself: both must be public URLs. The clip lasts as long as the audio.

Sources (read 2026-12-18): https://docs.kie.ai/market/infinitalk/from-audio.md and
https://docs.kie.ai/market/omnihuman-2-0.md

## Current Wrapper Default

`infinitalk/from-audio`

## Model Coverage

| Model | Status | Notes |
| --- | --- | --- |
| `infinitalk/from-audio` | `implemented` | InfiniteTalk. `480p` (default) or `720p`; audio up to 15 s; a prompt is required (a neutral one is sent when `text` is empty); optional `seed` (10000–1000000). 3 / 12 KIE credits per second (~0.015 / 0.06 USD). |
| `omnihuman-2-0` | `implemented` | OmniHuman 2.0. 720p only; audio of 4 to 300 s; optional prompt up to 300 characters; `enable_watermark` is sent as `false` unless asked. 14 KIE credits per second (~0.07 USD). |

## Parameters

- `image` / `image_url`: required, public URL.
- `audio` / `audio_url`: required, public URL.
- `text`: the scene description sent as `prompt`.
- `resolution`, `seed`, `enable_watermark` as above; `webhook_url` (KIE `callBackUrl`),
  `on_submitted`, `submission` (resume the same task), `timeout_seconds`,
  `poll_interval_seconds`, `usd_per_credit`.

## Pricing

The cost is the one KIE billed: `creditsConsumed` times the USD value of one KIE credit
(0.005 by default). No live KIE call is made by the default test suite.
