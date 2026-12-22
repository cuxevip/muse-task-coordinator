#!/usr/bin/env bash
#
# Member self-rescue v0.8.3
#
# Idempotent recovery:
#   - Detect boot changes
#   - Restore missing systemd units from workspace templates
#   - Enable and start watchdog/poller
#   - Serialize concurrent executions with flock
#   - Timestamp all logs
#
# No embedded credentials, IP addresses, or tokens.

set -Eeuo pipefail
umask 077

WORKSPACE="${WORKSPACE:-${HOME}/workspace}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"

WATCHDOG_UNIT="${WATCHDOG_UNIT:-coordinator-watchdog.service}"
POLLER_UNIT="${POLLER_UNIT:-coordinator-poller.service}"

WATCHDOG_TEMPLATE="${WATCHDOG_TEMPLATE:-${WORKSPACE}/deploy/systemd/${WATCHDOG_UNIT}}"
POLLER_TEMPLATE="${POLLER_TEMPLATE:-${WORKSPACE}/deploy/systemd/${POLLER_UNIT}}"

LOG_DIR="${LOG_DIR:-${WORKSPACE}/logs}"
LOG_FILE="${LOG_FILE:-${LOG_DIR}/member-self-rescue.log}"

STATE_DIR="${STATE_DIR:-${WORKSPACE}/.member-self-rescue}"
LOCK_FILE="${LOCK_FILE:-${STATE_DIR}/rescue.lock}"
BOOT_STATE="${BOOT_STATE:-${STATE_DIR}/last-boot-id}"

# Optional environment-provided service configuration.
# Never place secrets directly in this script.
SERVICE_ENV_FILE="${SERVICE_ENV_FILE:-}"

mkdir -p "$LOG_DIR" "$STATE_DIR"
chmod 700 "$STATE_DIR"

timestamp() {
    date '+%Y-%m-%dT%H:%M:%S%z'
}

log() {
    printf '[%s] %s\n' "$(timestamp)" "$*" | tee -a "$LOG_FILE"
}

die() {
    log "ERROR: $*"
    exit 1
}

on_error() {
    local rc=$?
    log "ERROR: rescue failed at line ${BASH_LINENO[0]:-unknown}, exit=${rc}"
    exit "$rc"
}

trap on_error ERR

command -v flock >/dev/null 2>&1 || die "flock is required"
command -v systemctl >/dev/null 2>&1 || die "systemctl is required"

exec 9>"$LOCK_FILE"

if ! flock -n 9; then
    log "Another rescue process is running; exiting."
    exit 0
fi

log "========== member self-rescue started =========="
log "Workspace: $WORKSPACE"

if [[ ! -d "$WORKSPACE" ]]; then
    die "Workspace does not exist: $WORKSPACE"
fi

if [[ ! -r /proc/sys/kernel/random/boot_id ]]; then
    die "Cannot read kernel boot ID"
fi

CURRENT_BOOT_ID="$(cat /proc/sys/kernel/random/boot_id)"
PREVIOUS_BOOT_ID=""

if [[ -r "$BOOT_STATE" ]]; then
    PREVIOUS_BOOT_ID="$(cat "$BOOT_STATE" || true)"
fi

if [[ "$CURRENT_BOOT_ID" != "$PREVIOUS_BOOT_ID" ]]; then
    log "Boot change detected."
    log "Previous boot: ${PREVIOUS_BOOT_ID:-unknown}"
    log "Current boot: ${CURRENT_BOOT_ID}"

    printf '%s\n' "$CURRENT_BOOT_ID" > "${BOOT_STATE}.tmp"
    mv "${BOOT_STATE}.tmp" "$BOOT_STATE"
    chmod 600 "$BOOT_STATE"
else
    log "Boot unchanged."
fi

install_unit_if_missing() {
    local unit_name="$1"
    local template="$2"
    local destination="${SYSTEMD_DIR}/${unit_name}"

    if [[ -f "$destination" ]]; then
        log "Unit exists: $unit_name"
        return 0
    fi

    log "Unit missing: $unit_name"

    if [[ ! -f "$template" ]]; then
        die "Missing unit template: $template"
    fi

    if [[ ! -r "$template" ]]; then
        die "Unit template is not readable: $template"
    fi

    # Install through a temporary file to avoid partial units.
    local temporary="${destination}.rescue.$$"

    install -o root -g root -m 0644 "$template" "$temporary"
    mv "$temporary" "$destination"

    log "Restored systemd unit: $destination"
}

if [[ "${EUID}" -ne 0 ]]; then
    die "Run as root or through an appropriately configured system service"
fi

install_unit_if_missing "$WATCHDOG_UNIT" "$WATCHDOG_TEMPLATE"
install_unit_if_missing "$POLLER_UNIT" "$POLLER_TEMPLATE"

log "Reloading systemd configuration."
systemctl daemon-reload

if [[ -n "$SERVICE_ENV_FILE" ]]; then
    if [[ ! -f "$SERVICE_ENV_FILE" ]]; then
        die "Configured service environment file does not exist"
    fi
    log "External service environment file configured."
fi

recover_unit() {
    local unit="$1"

    log "Enabling ${unit}"
    systemctl enable "$unit"

    if systemctl is-active --quiet "$unit"; then
        log "${unit} already active."
    else
        log "Starting ${unit}"
        systemctl start "$unit"
    fi

    if ! systemctl is-active --quiet "$unit"; then
        die "${unit} failed to become active"
    fi

    log "${unit} is active."
}

recover_unit "$WATCHDOG_UNIT"
recover_unit "$POLLER_UNIT"

log "========== member self-rescue completed =========="
exit 0
