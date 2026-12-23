#!/usr/bin/env bash

# Measured performance changes for a Pop!_OS laptop. Standalone: not part of the root installer.
# Items are applied and rolled back one at a time, so each can be measured by itself.

function usage() {
    cat <<'USAGE'
Usage: system/tune.sh [status]
       system/tune.sh [-n] apply|rollback <item>...

Items:
  iscsi          root  disable open-iscsi, which makes the login screen wait for the network
  power-profile  root  use the 'performance' profile on AC and 'balanced' on battery
  tf-cache       user  share Terraform/OpenTofu providers in ~/.cache instead of one copy per checkout

Options:
  -n  print the changes without making them
  -h  show this help
USAGE
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    set -Eeuo pipefail
    shopt -s inherit_errexit nullglob
fi

MARKER='# managed by linux-configs system/tune.sh'
POWER_UNIT=ac-power-profile.service
POWER_UNIT_FILE="/etc/systemd/system/$POWER_UNIT"
POWER_RULE_FILE=/etc/udev/rules.d/90-ac-power-profile.rules
TF_ENV_FILE="$HOME/.config/environment.d/70-tf-plugin-cache.conf"
TF_CACHE_DIR="$HOME/.cache/tf-plugins"
ISCSI_UNITS=(open-iscsi.service iscsid.socket)
DRY_RUN=0

function die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

function run() {
    if (( DRY_RUN == 1 )); then
        printf 'would run:'
        printf ' %q' "$@"
        printf '\n'
    else
        "$@"
    fi
}

function require_root() {
    (( DRY_RUN == 1 || EUID == 0 )) || die "'$1' needs root: run it with sudo"
}

function require_user() {
    (( EUID != 0 )) || die "'$1' changes your home directory: run it without sudo"
}

# a file without the marker was not written by this script and is never replaced or removed
function check_managed() {
    if [[ -L "$1" ]] || { [[ -e "$1" ]] && ! grep -qxF -- "$MARKER" "$1"; }; then
        die "$1 exists and is not managed by this script"
    fi
}

# writes stdin to "$1"
function write_managed() {
    local content
    content="$MARKER"$'\n'"$(cat)"
    if (( DRY_RUN == 1 )); then
        printf 'would write %s:\n' "$1"
        printf '%s\n' "$content" | sed 's/^/    /'
        return 0
    fi
    mkdir -p -- "${1%/*}"
    printf '%s\n' "$content" >"$1"
    chmod 0644 -- "$1"
}

function apply_iscsi() {
    local -a in_use
    require_root iscsi
    in_use=(/var/lib/iscsi/nodes/* /etc/iscsi/nodes/* /sys/class/iscsi_session/*)
    (( ${#in_use[@]} == 0 )) || die "iSCSI is in use (${in_use[0]}); nothing was changed"
    run systemctl disable --now "${ISCSI_UNITS[@]}"
}

function rollback_iscsi() {
    require_root iscsi
    run systemctl enable "${ISCSI_UNITS[@]}"
}

function apply_power_profile() {
    require_root power-profile
    command -v system76-power >/dev/null || die 'missing dependency: system76-power'
    [[ -r /sys/class/power_supply/AC/online ]] || die 'no /sys/class/power_supply/AC on this machine'
    check_managed "$POWER_UNIT_FILE"
    check_managed "$POWER_RULE_FILE"
    # system76-power exits 1 when any one device rejects its setting (here a non-SATA scsi_host),
    # even though the profile was applied, so the unit checks the resulting profile
    write_managed "$POWER_UNIT_FILE" <<'UNIT'
[Unit]
Description=Set the power profile from the AC state
Wants=com.system76.PowerDaemon.service
After=com.system76.PowerDaemon.service

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'read -r ac </sys/class/power_supply/AC/online; if [ "$$ac" = 1 ]; then p=performance; else p=balanced; fi; /usr/bin/system76-power profile "$$p" || [ "$$(cat /sys/firmware/acpi/platform_profile)" = "$$p" ]'

[Install]
WantedBy=multi-user.target
UNIT
    write_managed "$POWER_RULE_FILE" <<UNIT
ACTION=="change", SUBSYSTEM=="power_supply", KERNEL=="AC", RUN+="/usr/bin/systemctl --no-block start $POWER_UNIT"
UNIT
    run systemctl daemon-reload
    run udevadm control --reload
    run systemctl enable --now "$POWER_UNIT"
}

function rollback_power_profile() {
    require_root power-profile
    check_managed "$POWER_UNIT_FILE"
    check_managed "$POWER_RULE_FILE"
    if [[ -e "$POWER_UNIT_FILE" ]]; then
        run systemctl disable "$POWER_UNIT"
    fi
    run rm -f -- "$POWER_UNIT_FILE" "$POWER_RULE_FILE"
    run systemctl daemon-reload
    run udevadm control --reload
    run system76-power profile balanced ||
        [[ "$(read_or_unknown /sys/firmware/acpi/platform_profile)" == balanced ]] ||
        die 'could not set the balanced profile'
}

function apply_tf_cache() {
    require_user tf-cache
    check_managed "$TF_ENV_FILE"
    run mkdir -p -- "$TF_CACHE_DIR"
    write_managed "$TF_ENV_FILE" <<'CONF'
TF_PLUGIN_CACHE_DIR="$HOME/.cache/tf-plugins"
CONF
    echo 'tf-cache: takes effect at the next login'
}

# the cache stays: existing checkouts have symlinks into it
function rollback_tf_cache() {
    require_user tf-cache
    check_managed "$TF_ENV_FILE"
    run rm -f -- "$TF_ENV_FILE"
    echo "tf-cache: kept $TF_CACHE_DIR, which existing checkouts may link to"
}

function read_or_unknown() {
    cat -- "$1" 2>/dev/null || echo unknown
}

function show_status() {
    local cap pid unit state
    cap="$(read_or_unknown /sys/class/powercap/intel-rapl-mmio:0/constraint_0_power_limit_uw)"
    [[ "$cap" == unknown ]] || cap="$(( cap / 1000000 ))W"
    printf 'power profile:     %s, sustained CPU limit %s, AC online %s\n' \
        "$(read_or_unknown /sys/firmware/acpi/platform_profile)" "$cap" \
        "$(read_or_unknown /sys/class/power_supply/AC/online)"
    for unit in "${ISCSI_UNITS[@]}" "$POWER_UNIT"; do
        state="$(systemctl is-enabled "$unit" 2>/dev/null || true)"
        printf '%-26s %s\n' "$unit" "${state:-not installed}"
    done
    printf 'tf plugin cache:   %s\n' "${TF_PLUGIN_CACHE_DIR:-not set in this shell}"
    df -h --output=target,size,used,pcent /tmp
    grep -E '^Swap(Total|Free):' /proc/meminfo
    # over 1 GB means the wl_shm_pool leak is running: save your work and log out
    for pid in $(pgrep -x cosmic-session || true); do
        awk -v pid="$pid" '/^VmRSS|^VmSwap/ { kb += $2 }
            END { printf "cosmic-session %s: %d MB%s\n", pid, kb / 1024, (kb > 1048576 ? "  <-- LEAKING" : "") }' \
            "/proc/$pid/status"
    done
}

function main() {
    local action item opt
    while getopts ':nh' opt; do
        case "$opt" in
            n) DRY_RUN=1 ;;
            h) usage; return 0 ;;
            *) usage >&2; die "unknown option: -$OPTARG" ;;
        esac
    done
    shift $(( OPTIND - 1 ))
    action="${1:-status}"
    (( $# == 0 )) || shift

    case "$action" in
        status)
            (( $# == 0 )) || die 'status takes no items'
            show_status
            return 0
            ;;
        apply|rollback) ;;
        *) usage >&2; die "unknown action: $action" ;;
    esac
    (( $# > 0 )) || die "$action needs at least one item (see -h)"
    for item in "$@"; do
        case "$item" in
            iscsi|power-profile|tf-cache) ;;
            *) die "unknown item: $item" ;;
        esac
    done
    for item in "$@"; do
        "${action}_${item//-/_}"
    done
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
