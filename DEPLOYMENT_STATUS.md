# Deployment status

18 October 2026. Observed results; no claim of a completed production pipeline.

| Layer | Evidence |
|---|---|
| Private GitHub repository | nasarkk/ai-video-agent; pushed source; initial GitHub Actions run passed |
| Telegram control/approval | @jeet_video_approval_bot paired; owner-only request/approval tests passed |
| Local tests | 21 passing; real synthetic render, cut/dissolve/audio decode and checkpoint handoff |
| Live AI provider | Source-image director call and output-image reviewer call succeeded |
| Real sample render | 9.837-second H.264/AAC MP4 fully decoded; original source hash unchanged |
| Creative pilot | FAILED: sideways footage and short flashes visible; AI reviewer also returned blocking=true, score 5; pilot cancelled and withheld |
| Render-worker activation | OFF pending a successful creative pilot; no automatic paid retry |
| Bot service | Installed and running as user LaunchAgent local.ai-video-agent.bot from release aec833b; live /status reply reports worker offline |
| Cloud server | No active VPS shown in Hostinger; monthly hosting budget requested through paired Telegram bot |
| Docker Compose | Prepared; container build not executed |
| Speech API | Separate credential not provisioned; approval requested via Telegram |
| Drive/n8n/social publication | Not connected in this release; publishing disabled |

Black detection was tightened from 120 ms to 30 ms after the failed pilot. The updated detector and deterministic interval removal pass local checks, but the sample has not passed a fresh live creative test. Still-image AI review is fallible and cannot verify audio or motion. Existing previews are never treated as approval for a changed file.

The earlier manual sample was rejected by the user. Neither that sample nor the failed new pilot is delivery evidence for professional editing quality.
