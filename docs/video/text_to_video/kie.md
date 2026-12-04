# KIE Text To Video API

## Overview

This adapter targets KIE's jobs API: `POST https://api.kie.ai/api/v1/jobs/createTask` with
`{"model", "input"[, "callBackUrl"]}` and `GET /jobs/recordInfo?taskId=`. It uses `KIE_API_KEY`
(the same key as `music.generate(api="kie")`).

Without `image_urls` or `audio_urls` the call is text-to-video. With them it is a reference
clip: the images give the look of characters and places, the audio samples give the voices.

## Current Wrapper Default

`wan/3-0-video` (Wan 3.0)

## Models

| Model | Notes |
| --- | --- |
| `wan/3-0-video` | Wan 3.0. 2 s or more, `480p`/`720p`/`1080p` (sent upper case). References: `reference_image_urls` (up to 10) and `reference_audio_urls` (up to 5). |
| `kling-4.0/reference-to-video` | Kling 4.0. 3 s or more, `720p`/`1080p`. Images travel in `image_urls` and are cited as `@image_N`; each voice goes loose in `voices` as `{name, audio_url}` and is cited as `@name` (up to 3). |
| `magi-2` (or `magi-2/text-to-video`, `magi-2/reference-to-video`) | MAGI-2. 4 to 30 s, `1080p` only. With references the adapter picks `magi-2/reference-to-video`. |

## Parameters

Required input: `prompt`.

Accepted kwargs: `model`, `duration` / `duration_seconds` (rounded up and raised to the model's
minimum; the maximum is the model's, the adapter does not cap it), `resolution`, `aspect_ratio` (default `9:16`), `image_urls`, `audio_urls`,
`voice_labels` (Kling: names each voice, e.g. `["Pablo"]` → `@PabloVoice`) or ready `voices`,
`seed`, `generate_audio` (MAGI-2), `usd_per_credit`, `timeout_seconds`,
`poll_interval_seconds`, `submit_timeout_seconds`.

Common async controls:

- `webhook_url` → KIE `callBackUrl`;
- `on_submitted(receipt)` runs right after the task is created; the receipt carries `taskId`;
- `submission=<receipt>` resumes a task already created without submitting it again.

Rejected before any call (`ValueError`): reference videos, a first/last frame mixed with
references (Wan, MAGI-2), a last frame on Kling, a last frame without a first one (MAGI-2),
more than 10 images or more voices than the model takes.

## Errors

KIE answers HTTP 200 with an error `code` in the body (402 without balance, 422 invalid
input, 500 model unavailable): it becomes `NoJobCreated("HTTP <code>: <msg>", status_code=<code>)`,
a `ProviderJobError` that says no task was created. A failed
task is a `ProviderJobError` whose message says `content policy` when the model refused the
content.

## Pricing

The real cost is the task's `creditsConsumed` times the USD value of one KIE credit
(`0.005`, kie.ai/pricing on 2026-11-23; override with `usd_per_credit`). The result carries
`cost_source="provider_billing"` and `cost_details.provider_credits`.
