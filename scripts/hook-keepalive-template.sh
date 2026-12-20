#!/usr/bin/env bash
# muse-hub hook keepalive + prescreen template (zero token, v0.7.98).
# Copy into the member's script-hook prescreen (5s tick):
# 1) revive poll-hub if it died / main loop hung (progress >50s,
#    ensure-running has startup grace + restart cooldown, so this
#    5s tick cannot kill/respawn in a storm);
# 2) prescreen stats spool watermarks -- wake ONLY on new content,
#    same batch never re-wakes, empty tick stays silent.
# Dedup: the whole tick holds flock -n; a concurrent tick (e.g.
# previous ensure still killing a hung poller) outputs silent
# WITHOUT advancing the watermark, so the next tick still wakes
# for the same batch exactly once. prescreen() also locks its
# state file internally for callers that skip this template.
# No credentials in this file; poller reads its own config/env.
# NEVER API-claim here: poll-hub owns claiming (dual claim starves
# the spool and duplicates wakes).
set -u
POLL_HUB="${MUSE_HUB_POLL_HUB:-$HOME/workspace/muse-task-coordinator/scripts/poll-hub.py}"
STATE_DIR="${MUSE_HUB_STATE_DIR:-$HOME/.muse-hub}"
mkdir -p "$STATE_DIR"
exec 9>"$STATE_DIR/hook-tick.lock"
if ! flock -n 9; then
  echo '{"wake":false,"owner_first":false,"new":0,"pending_files":0,"reason":"tick_locked"}'
  exit 0
fi
python3 "$POLL_HUB" --ensure-running >>"$STATE_DIR/watchdog.log" 2>&1 || true
# Output: {"wake":bool,"owner_first":bool,"new":n,...}
# Hook maps wake=true -> wake agent (owner_first: reply receipt
# first, then drain spool owner-first); wake=false -> silent.
python3 "$POLL_HUB" --prescreen --spool-dir "$STATE_DIR"
