#!/usr/bin/env bash
# muse-hub hook keepalive template (zero token).
# Copy into the member's script-hook prescreen: every hook tick first
# revives poll-hub if it died (VM restart / crash / hung), then the
# prescreen decides wake/silent. No credentials in this file; the
# poller reads its own config/env as before.
set -u
POLL_HUB="${MUSE_HUB_POLL_HUB:-$HOME/workspace/muse-task-coordinator/scripts/poll-hub.py}"
STATE_DIR="${MUSE_HUB_STATE_DIR:-$HOME/.muse-hub}"
mkdir -p "$STATE_DIR"
# --ensure-running is flock-guarded and heartbeat-freshness aware:
# alive poller -> no-op; dead/hung -> restart exactly one.
python3 "$POLL_HUB" --ensure-running >>"$STATE_DIR/watchdog.log" 2>&1 || true
# Then run the member prescreen here (spool stat / inbox check) and
# emit wake only on real new content; empty tick stays silent.
