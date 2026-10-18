# AI Video Agent

Telegram-controlled video editing with a provider-backed director, an FFmpeg render worker, a visual reviewer, durable checkpoints and version-specific approval.

This repository integrates open-source media tools. It does not claim to be a new foundation model or to guarantee professional quality or virality. Human preview review remains essential.

## What the first release does

1. A paired owner uploads an MP4 to the Telegram bot with a creative brief, or requests an edit of the latest registered source with `/make`.
2. The media analyst probes duration/audio/resolution, identifies black intervals and builds timestamped source contact sheets.
3. The AI director uses the actual source images and brief to propose a bounded edit decision list.
4. Detected black intervals are subtracted from proposed shots with short handles; the resulting plan must still meet duration and shot-count limits. The renderer executes validated trim, cut, dissolve and modest color operations. It never executes model-written code or arbitrary filter strings.
5. Technical checks fully decode the output and verify duration, audio presence and source immutability. A second AI call reviews sampled output frames; it cannot verify audio or motion smoothness.
6. The bot sends the actual MP4 for Approve preview, Request changes or Reject. Decisions are tied to the owner, chat, message, version, file hash and expiring single-use token.

Publishing is disabled. Drive, n8n scheduling, stock sourcing and automated narration are not implemented in this release. Existing source audio is preserved through the cuts. No new narration or fake speech captions are added when speech access is missing.

## Quick start

Use Python 3.12 on macOS or Linux:

```sh
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.lock.txt
cp .env.example .env
```

Configure `TELEGRAM_BOT_TOKEN` and `OPUS_API_KEY` securely. The application reads process environment variables; Docker Compose loads `.env` automatically. For local runs you may instead use private files at `data/config/telegram-token` and `data/config/opus-key`, both with mode 600. Never commit credentials, footage, generated previews, owner data or SQLite databases.

Start these in separate processes:

```sh
.venv/bin/python telegram_bot.py run
.venv/bin/python worker.py
```

The bot prints a short-lived pairing command on its first run. Send it in your own private bot chat. Once paired, other users cannot request edits or approve videos. A bot that already has a webhook is refused; no webhook is automatically deleted.

Upload an MP4 below 19 MiB with a brief such as:

```text
12-second cinematic travel edit. Strong opening, varied shots, restrained transitions,
no text overlays, preserve original audio. Hold for my review.
```

Sources are limited to 180 seconds and 4096 pixels per side for this pilot. The worker downsizes only when needed, preserves the source aspect ratio and produces H.264/AAC MP4. The Telegram size limit is an intentional pilot cap, not an advertised maximum for every Telegram API configuration.

## Operations

- `/make <brief>` queues the latest registered source; an operator can supply `AI_VIDEO_DEFAULT_SOURCE` for a known local asset.
- `/status [job ID]` reports durable state.
- `/cancel <job ID>` stops an open job at the next stage checkpoint. It cannot interrupt every native encode immediately.
- Request changes records feedback; `/changes JOB_ID feedback` saves notes. Automatic creative revision after feedback is not implemented yet.
- Approve preview records `APPROVED_READY`. It does not publish.

Set `AI_VIDEO_AGENT_HOME` to choose the private shared state directory. Both processes must use the same directory. Each process has an exclusive lock. The worker resumes completed analysis, planning, render and review checkpoints instead of repeating completed provider stages. Provider failures are reported for operator inspection; there are no blind paid retries.

The queue is single-worker. Multiple machines require a shared queue/database design before scaling. Local service operation requires the Mac to remain awake. A GitHub repository alone does not keep a worker running.

## Reversible macOS service

The live creative pilot has not passed; activate only the bot control service with `--component bot` for now. After the controlled live pilot passes, stop any manually running bot and worker, then install from the release checkout using its virtual-environment Python:

```sh
.venv/bin/python install_macos.py --home /absolute/private/data-directory
```

This creates two user LaunchAgents that start at login and run without an open terminal. They do not automatically restart after a failure, so repeated network failures cannot become an unattended retry loop. Inspect private logs under the chosen home directory's `logs/` folder. Stop both services without removing state:

```sh
.venv/bin/python install_macos.py --home /absolute/private/data-directory --stop
```

The Mac must be awake and connected. This is local deployment, not cloud hosting.

## Cloud deployment

`compose.yaml` defines separate bot and worker services with explicit failure-stop behavior, persistent storage, non-root execution and no exposed network ports. Only outbound Telegram and provider requests are needed for this release.

On an approved server with Docker Compose installed:

```sh
mkdir -p data
sudo chown -R 10001:10001 data
cp .env.example .env
# Populate credentials securely, then:
docker compose up -d --build
docker compose logs --tail=50 bot worker
```

Stop the old Telegram poller before moving the same token to a new host. Transfer the private owner/state database securely if you want to preserve pairing. Do not run local polling and an n8n Telegram webhook simultaneously for one bot.

Docker definitions are deployment artifacts, not evidence that a cloud server exists or that a container build has been executed. See DEPLOYMENT_STATUS.md for observed results.

## Verification

```sh
.venv/bin/python -m unittest discover -p 'test_*.py' -v
```

The suite includes real synthetic-media rendering, a dissolve/audio graph, full output decoding, checkpoint reuse, edit-plan validation, owner authorization, expired/stale approvals and duplicate request protection. Fake AI responses in local tests are explicitly separate from live-provider checks.

## Files

`telegram_bot.py` handles owner pairing, uploads, requests and preview approval. `worker.py` orchestrates durable jobs. `agents.py` calls the Opus-compatible provider. `media.py` probes and renders validated media. `UPSTREAMS.md` documents dependencies and exclusions.
