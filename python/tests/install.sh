#!/usr/bin/env bash
#
# Offline test for the python family installer: runs python/install.sh with HOME set to a temporary
# directory (the real home is never read or written) and asserts install, mode, idempotency,
# in-place updates with backups, -cc, refusal on a symlink, skipping of other homes, that the
# repo uv config parses with uv when uv is installed, and that nothing calls sudo.
# The helper functions run through check "$@" and the EXIT trap:
# shellcheck disable=SC2329

set -Eeuo pipefail
shopt -s inherit_errexit nullglob

TESTS_DIR="$(dirname "$(realpath -m "${BASH_SOURCE[0]}")")"
FAMILY_DIR="$(dirname "$TESTS_DIR")"
INSTALLER="$FAMILY_DIR/install.sh"
# <repo file under home/>:<path under HOME>, as in install.sh
FILES=(
    config/uv/uv.toml:.config/uv/uv.toml
)

declare -i OVERALL_RESULT=0
WORK=""
function cleanup() {
    [[ -z "$WORK" ]] || rm -rf -- "$WORK"
}
trap cleanup EXIT
WORK="$(mktemp -d /tmp/linux-configs-python-test.XXXXXX)"
export HOME="$WORK/home"
unset XDG_CONFIG_HOME

function check() {
    local desc="$1"
    shift
    if "$@"; then
        echo "PASS: $desc"
    else
        echo "FAIL: $desc"
        OVERALL_RESULT=1
    fi
}

# runs an installer (default: the family's) in user/local scope; output goes to $WORK/out.log
function run_installer() {
    local installer="$INSTALLER"
    if [[ "${1-}" == --installer ]]; then
        installer="$2"
        shift 2
    fi
    PATH="$WORK/bin:$PATH" bash "$installer" -sp -im user -cm local "$@" </dev/null >"$WORK/out.log" 2>&1
}

function fails() {
    ! "$@"
}

function all_installed() {
    local entry
    for entry in "${FILES[@]}"; do
        cmp -s -- "$FAMILY_DIR/home/${entry%%:*}" "$HOME/${entry#*:}" || return 1
    done
}

function all_mode() {
    local entry
    for entry in "${FILES[@]}"; do
        [[ "$(stat -c %a -- "$HOME/${entry#*:}")" == "$1" ]] || return 1
    done
}

BACKUPS="$HOME/.var/backups/python"

# counts the backed-up files (all of them are under $HOME/.var)
function backups() {
    find "$HOME/.var" -type f 2>/dev/null | wc -l
}

# no file other than the installed ones may appear in the home (e.g. a backup next to its file)
function only_installed_files() {
    local extra
    extra="$(find "$HOME" -path "$HOME/.var" -prune -o -type f -print | grep -cvE \
        '/(\.config/uv/uv\.toml)$')" || true
    [[ "$extra" == 0 ]]
}

function inodes() {
    local entry
    for entry in "${FILES[@]}"; do stat -c %i -- "$HOME/${entry#*:}"; done
}

mkdir -p "$HOME" "$WORK/bin"
# any escalation fails the test
printf '#!/bin/sh\n: >"%s/sudo-called"\nexit 1\n' "$WORK" >"$WORK/bin/sudo"
chmod +x "$WORK/bin/sudo"
# uv and mise stand in as present, so install_deps does not warn
printf '#!/bin/sh\nexit 0\n' >"$WORK/bin/uv"
printf '#!/bin/sh\nexit 0\n' >"$WORK/bin/mise"
chmod +x "$WORK/bin/uv" "$WORK/bin/mise"

# fresh home
umask 022
check "install exits 0" run_installer
check "every file installed" all_installed
check "new files are private (600)" all_mode 600
check "no backups for new files" test "$(backups)" -eq 0
# the summary prints home paths with a literal ~
# shellcheck disable=SC2088
check "summary names the installed file" grep -q '~/.config/uv/uv.toml (new)' "$WORK/out.log"
check "summary gives the mise path check" grep -q 'installs/python' "$WORK/out.log"
check "no warning when uv and mise are on PATH" bash -c '
    export PATH="$2:$PATH" && source "$1" && python_install_deps 2>&1 | ( ! grep -q "is not on PATH" )' _ "$INSTALLER" "$WORK/bin"

# idempotency
before="$(inodes)"
check "second run exits 0" run_installer
check "second run reports up to date" grep -q 'already up to date' "$WORK/out.log"
check "second run writes no backup" test "$(backups)" -eq 0
check "second run keeps inodes" test "$before" = "$(inodes)"

# a changed file is updated in place after a backup, keeping its mode
mkdir -p "$HOME/.config/uv"
printf 'old uv config\n' >"$HOME/.config/uv/uv.toml"
chmod 640 "$HOME/.config/uv/uv.toml"
inode="$(stat -c %i -- "$HOME/.config/uv/uv.toml")"
check "update exits 0" run_installer
check "update installs every file" all_installed
check "update writes one backup" test "$(backups)" -eq 1
check "no backup is left next to the files" only_installed_files
backup=("$BACKUPS"/*/.config/uv/uv.toml)
check "one backup directory per run" test "${#backup[@]}" -eq 1
check "backup holds the old content" grep -qx 'old uv config' "${backup[0]}"
check "backup keeps the old mode" test "$(stat -c %a -- "${backup[0]}")" = 640
check "backup directories are private (700)" test "$(stat -c %a -- "$HOME/.var" "$BACKUPS" "${backup[0]%/*}" | sort -u)" = 700
check "update keeps the mode" test "$(stat -c %a -- "$HOME/.config/uv/uv.toml")" = 640
check "update keeps the inode" test "$(stat -c %i -- "$HOME/.config/uv/uv.toml")" = "$inode"
# the summary prints home paths with a literal ~
# shellcheck disable=SC2088
check "summary names the backup" grep -qF "~/.var/backups/python/${backup[0]#"$BACKUPS/"}" "$WORK/out.log"
rm -rf -- "$HOME/.var"

# -cc keeps the uv config
check "-cc exits 0" run_installer -cc
check "-cc keeps the file" all_installed
check "-cc says nothing is removed" grep -q 'does not remove the uv config' "$WORK/out.log"

# a symlinked target stops the install before anything is written
printf 'old uv config\n' >"$WORK/elsewhere"
rm -f -- "$HOME/.config/uv/uv.toml"
ln -s "$WORK/elsewhere" "$HOME/.config/uv/uv.toml"
check "symlink target fails the install" fails run_installer
check "symlink: link target not written" grep -qx 'old uv config' "$WORK/elsewhere"
check "symlink: no backup" test "$(backups)" -eq 0
rm -f -- "$HOME/.config/uv/uv.toml"

# a missing uv only warns (install_deps is skipped by -sp, so the hook is called directly)
check "missing uv warns without failing" bash -c '
    mkdir -p "$3" && printf "#!/bin/sh\nexit 0\n" >"$3/mise" && chmod +x "$3/mise"
    export PATH="$3:/usr/bin:/bin" && source "$1" && ! command -v uv >/dev/null 2>&1 \
        && python_install_deps 2>&1 | grep -q "uv is not on PATH"
' _ "$INSTALLER" "$WORK/bin" "$WORK/no-uv"

# uv parses the repo config when it is installed
if command -v uv >/dev/null 2>&1; then
    check "uv parses the repo config" uv --config-file "$FAMILY_DIR/home/config/uv/uv.toml" --version
else
    echo "SKIP: uv is not installed; config parse not checked"
fi

# other homes and root-owned writes are skipped
check "as_root=1 is skipped" bash -c '
    source "$1" && python_configure_home "$HOME" 1 && test ! -e "$HOME/.config/uv/uv.toml"' _ "$INSTALLER"
check "another home is skipped" bash -c '
    source "$1" && python_configure_home "$2" 0 && test ! -e "$2/.config/uv/uv.toml"' _ "$INSTALLER" "$WORK/other"

check "sudo was never called" test ! -e "$WORK/sudo-called"

(( OVERALL_RESULT == 0 )) && echo "All python tests passed" || echo "Some python tests FAILED"
exit "$OVERALL_RESULT"
