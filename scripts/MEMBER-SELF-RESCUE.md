# Member Self-Rescue

Version: v0.8.3

## Purpose

This script provides idempotent recovery for a member node.

It does not depend on hook ticks or coordinator-side scheduling.

It performs:

1. Boot ID detection.
2. Concurrent execution protection using flock.
3. Restoration of missing systemd unit files from workspace templates.
4. systemd daemon reload.
5. Enablement of watchdog and poller.
6. Startup of inactive services.
7. Timestamped recovery logging.

It does not modify task ownership, authorization, claim tokens,
worker identity, or coordinator database contents.

## Directory layout

Expected layout:

    workspace/
    ├── deploy/
    │   └── systemd/
    │       ├── coordinator-watchdog.service
    │       └── coordinator-poller.service
    ├── scripts/
    │   ├── member-self-rescue.sh
    │   └── MEMBER-SELF-RESCUE.md
    └── logs/

The systemd templates must be maintained alongside the deployment.

Do not put credentials, access tokens, or private IP addresses
inside the rescue script or templates.

## Installation

### 1. Copy the script

    install -m 0750 \
      scripts/member-self-rescue.sh \
      /usr/local/sbin/member-self-rescue.sh

### 2. Configure environment

Set the workspace path through the service environment or shell:

    export WORKSPACE=/path/to/workspace

Optional settings:

    export WATCHDOG_UNIT=coordinator-watchdog.service
    export POLLER_UNIT=coordinator-poller.service

    export SYSTEMD_DIR=/etc/systemd/system
    export LOG_DIR=/path/to/workspace/logs

No credentials are required by the recovery script.

### 3. Verify templates

Ensure both templates exist:

    test -r "$WORKSPACE/deploy/systemd/$WATCHDOG_UNIT"
    test -r "$WORKSPACE/deploy/systemd/$POLLER_UNIT"

The templates must contain the actual deployment-specific
ExecStart, User, WorkingDirectory and environment configuration.

Do not copy a template from another member without verifying
its deployment configuration.

### 4. First execution

Run:

    sudo env WORKSPACE="$WORKSPACE" \
      /usr/local/sbin/member-self-rescue.sh

Expected behavior:

- Missing units are installed.
- Existing units are left unchanged.
- systemd is reloaded.
- Both units are enabled.
- Both units are started if inactive.

### 5. Idempotency verification

Run the script a second time:

    sudo env WORKSPACE="$WORKSPACE" \
      /usr/local/sbin/member-self-rescue.sh

Expected behavior:

- Existing unit files are not overwritten.
- Already active services are not restarted.
- The same boot ID is recognized.
- No duplicate service processes are created by this script.

### 6. Verify services

    systemctl is-enabled coordinator-watchdog.service
    systemctl is-enabled coordinator-poller.service

    systemctl is-active coordinator-watchdog.service
    systemctl is-active coordinator-poller.service

Check logs:

    tail -n 100 "$WORKSPACE/logs/member-self-rescue.log"

Check service journals:

    journalctl -u coordinator-watchdog.service -n 100
    journalctl -u coordinator-poller.service -n 100

## Recovery after reboot

The script detects reboot using:

    /proc/sys/kernel/random/boot_id

The previous boot ID is persisted in:

    $WORKSPACE/.member-self-rescue/last-boot-id

The script does not require hook ticks.

For automatic execution after boot, schedule it using a
separate systemd oneshot unit or an existing node startup
mechanism.

The rescue script itself does not install a third service
automatically.

## Concurrency

A flock lock protects the script:

    $WORKSPACE/.member-self-rescue/rescue.lock

A second simultaneous invocation exits without changing
systemd state.

## Failure handling

The script exits non-zero when:

- Workspace is unavailable.
- A required template is missing.
- systemctl is unavailable.
- A service cannot become active.
- Required permissions are missing.

Inspect the timestamped log before retrying.

## Security

- Run with root privileges only when required for systemd recovery.
- Keep the workspace and template permissions restricted.
- Do not embed credentials in this script.
- Pass sensitive environment configuration through the existing
  protected service configuration mechanism.
- Do not weaken worker authentication to recover a service.
- Do not manually edit task claim IDs or database authorization
  records during recovery.

## Acceptance checklist

- [ ] Script executable.
- [ ] Both unit templates present.
- [ ] First run restores missing units.
- [ ] Second run does not overwrite existing units.
- [ ] Both services enabled.
- [ ] Both services active.
- [ ] Boot ID persisted.
- [ ] Concurrent invocation safely exits.
- [ ] Logs contain timestamps.
- [ ] No embedded credentials or tokens.
- [ ] Recovery works without hook ticks.
9. 最终集成核对
bash
# Python syntax
python -m py_compile \
    coordinator/queue.py \
    coordinator/web.py \
    store.py

# New regression tests
python -m unittest \
    tests.test_v083_lease_redispatch \
    -v

# Existing full regression suite
python -m unittest discover -s tests -v

# Shell syntax
bash -n scripts/member-self-rescue.sh

# Shell permissions
chmod 0750 scripts/member-self-rescue.sh

# Inspect schema
sqlite3 YOUR_DATABASE_PATH \
  "PRAGMA table_info(tasks);"

# Verify reap_count migration
sqlite3 YOUR_DATABASE_PATH \
  "SELECT id, status, reap_count FROM tasks LIMIT 10;"

集成时特别注意三个地方：

你给出的 park_stale_running 仍应保留原来的 executing_this_task 判断，不能增加普通 worker presence 的跳过条件。

reap_count 的 COLS、SELECT、INSERT 和 load 顺序必须完全一致；不能只改 Python dataclass。

这份测试文件是回归测试起点，不代表已经在你的实际仓库运行通过。尤其要核对 TaskQueue() 初始化接口，以及 store.py 的 SQL 参数数量。

另外，当前 reap 逻辑的上限定义是三次自动回队，第四次过期转停放，与 reap_count > 3 一致。这样不会影响现有 retries 的业务语义。

ChatGPT is AI and can make mistakes.

New chat
Images
Plugins
See plans and pricing
Help
Deep research
Settings
Get responses tailored to you

Log in to get answers based on saved chats, plus create images and upload files.

