# Vivix Text To Video API

## Overview

This adapter targets Vivix's own API (`https://api.vivix.ai`, docs.vivix.ai): `POST /v1/videos/jobs`
with `{"model", "jobs": [one job]}` and `GET /v1/videos/jobs/{job_id}`. It uses `VIVIX_API_KEY`.

There is no mode field. Without `image_urls`, `audio_urls` or `video_urls` the call is
text-to-video. With them it is a reference clip: images give the look of characters, objects
and places, audio the voices, music or ambience, and video the motion or camera work. Each
medium is downloaded and uploaded to `/v1/files/images|audios|videos` first (URLs already on
Vivix's CDN are kept). The type comes from the file's leading bytes, because Vivix rejects a
file whose content does not match the declared type, such as a PNG saved as `.jpg`.

## Current Wrapper Default

`vivix-w1.2` (W1.2 at the standard speed, the lowest price)

## Models

| Model | Notes |
| --- | --- |
| `vivix-w1.2` | Standard speed, lowest price. |
| `vivix-w1.2-auto` | Picks the fastest mode available, always at the Auto rate. |
| `vivix-w1.2-fast` | Faster. |
| `vivix-w1.2-ultrafast` | Fastest, highest price. |

All of them: 5 to 15 s, `720p` (default), `1080p` or `1440p` (2K), aspect ratios `16:9`,
`9:16`, `1:1`, `4:3` and `3:4`, with sound.

## Parameters

Required input: `prompt`.

Accepted kwargs: `model`, `duration` / `duration_seconds` (rounded up and raised to 5),
`resolution` (`720p`, `1080p`/`1k`, `1440p`/`2k`), `aspect_ratio` (default `9:16`),
`image_urls` (up to 8), `audio_urls` (up to 4; 15 s each, 20 s in total),
`video_urls` (up to 4; same limits), `seed`, `pe_mode` (`standard` or `enhanced`),
`audio_seconds` and `video_seconds` (only for the cost estimate), `timeout_seconds`
(default 1800), `poll_interval_seconds`, `submit_timeout_seconds`, and `api_key` to use
another Vivix account than `VIVIX_API_KEY` (a job is polled with the key that created it).

Common async controls:

- `on_submitted(receipt)` runs right after the job is created; the receipt carries `job_id`;
- `submission=<receipt>` resumes a job already created without submitting it again.

Vivix has no webhooks: poll with `video.get_status(api="vivix", request_id=...)`.

Rejected before any call (`ValueError`): more than 15 s, an aspect ratio Vivix does not take,
or more media than it accepts.

## Errors

Vivix answers with a `{code, message, data}` envelope. A refused submit or upload is
`NoJobCreated("HTTP <status>: ...", status_code=<status>)`: 429 for the rate limit (`10008`),
the workspace concurrency limit (`30006`) and model capacity (`30008`), 402 without balance
(`10004`/`10005`), 400 for invalid input (`20004`), 415 for a media type it does not take
(`20008`). A moderation refusal (`30001`, `30009`) says `content policy`. A failed job is a
`ProviderJobError` with Vivix's `error.code`.

The workspace runs a limited number of jobs at a time (10 with the W packs): callers that
fan out should cap their own concurrency and retry on 429.

## Pricing

Vivix reports no cost per job: the result carries the published price
(`cost_source="vivix_published_price_2026-12-17"`, `cost_is_estimated=True`) and its parts in
`cost_details`. USD per output second:

| Model | 720p | 1080p | 1440p |
| --- | ---: | ---: | ---: |
| `vivix-w1.2` | 0.005 | 0.010 | 0.015 |
| `vivix-w1.2-auto` | 0.009 | 0.019 | 0.0285 |
| `vivix-w1.2-fast` | 0.016 | 0.030 | 0.045 |
| `vivix-w1.2-ultrafast` | 0.028 | 0.040 | 0.060 |

Reference fees on top: images 0.015 per request of 1 to 5 plus 0.015 per image after the 5th;
audio 0.003 per started block of 5 combined seconds; reference video 0.06 / 0.09 / 0.12 per
reference second at 720p / 1080p / 1440p output.
