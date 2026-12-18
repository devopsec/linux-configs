#!/usr/bin/env bash

# python family installer: the uv user config (~/.config/uv/uv.toml), which keeps uv on the
# interpreters installed by mise (python-downloads = "never", python-preference = "only-system").
# The repo copy in home/ has no leading dot. An existing file is written in place after a backup
# to ~/.var/backups/python/<timestamp>/<same path>, keeping its mode, owner and inode; identical
# files are left alone.
# User scope only: '-cm global' and '-cm users' (/etc/skel and every /home) are skipped, and
# -cc never removes the uv config. sources the shared library for flags/orchestration; can also
# run standalone as 'python/install.sh [-cc] [-sc] [-sp]'

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    set -Eeuo pipefail
    shopt -s inherit_errexit nullglob
fi

PYTHON_INSTALL_DIR="$(dirname "$(realpath -m "${BASH_SOURCE[0]}")")"
# shellcheck source=installer-libs/common.sh
source "$PYTHON_INSTALL_DIR/../installer-libs/common.sh"

register_family python python

# <repo file under home/>:<path under the target home>
PYTHON_FILES=(
    config/uv/uv.toml:.config/uv/uv.toml
)
# one directory per run under the target home; each backup keeps its home-relative path
PYTHON_BACKUP_REL=".var/backups/python/$(date +%Y%m%d-%H%M%S)"
# home-relative paths written in this run, for the summary
declare -ga PYTHON_CHANGED=()
declare -gi PYTHON_CONFIGURED=0

# writes "$1" over "$2/$3" in place, so an existing file keeps its mode, owner and inode, after a
# backup to "$2/$PYTHON_BACKUP_REL/$3"; new files and directories are created private (umask 077)
function python_write_file() {
    local source_path="$1" destination="$2/$3" backup="$2/$PYTHON_BACKUP_REL/$3"
    if [[ -e "$destination" ]]; then
        (umask 077 && mkdir -p -- "${backup%/*}")
        cp -p -- "$destination" "$backup"
        cat -- "$source_path" >"$destination"
    else
        (umask 077 && mkdir -p -- "${destination%/*}" && cat -- "$source_path" >"$destination")
    fi
}

function python_configure_home() {
    local target_home="$1" as_root="${2:-0}" entry destination
    if (( as_root != 0 )) || [[ "$target_home" != "$HOME" ]]; then
        log_notice "python: skipping $target_home; the uv config is only installed for the current user ('-cm local')"
        return 0
    fi

    # every check runs before the first write, so a failure leaves the file as it was
    for entry in "${PYTHON_FILES[@]}"; do
        destination="$target_home/${entry#*:}"
        if [[ -L "$destination" || (-e "$destination" && ! -f "$destination") ]]; then
            log_error "python: $destination is not a regular file; no uv config was changed"
            return 1
        fi
    done

    for entry in "${PYTHON_FILES[@]}"; do
        destination="$target_home/${entry#*:}"
        cmp -s -- "$PYTHON_INSTALL_DIR/home/${entry%%:*}" "$destination" && continue
        python_write_file "$PYTHON_INSTALL_DIR/home/${entry%%:*}" "$target_home" "${entry#*:}"
        PYTHON_CHANGED+=("${entry#*:}")
    done
    PYTHON_CONFIGURED=1
    return 0
}

# -cc: the uv config is replaced after a backup by the install that follows; nothing is removed
function python_clean_home() {
    log_notice "python: -cc does not remove the uv config; changed files are replaced after a backup"
    return 0
}

function python_configure_global() {
    log_notice "python: no global configuration; the uv config is only installed with '-cm local'"
    return 0
}

# warns only: mise installs the interpreters and uv reads the config, neither is installed here
function python_install_deps() {
    local tool
    for tool in mise uv; do
        command -v "$tool" >/dev/null 2>&1 || log_warn "python: $tool is not on PATH; the uv config needs both mise and uv"
    done
    return 0
}

function python_post_install() {
    local file
    log_info "Python summary:"
    if (( PYTHON_CONFIGURED == 0 )); then
        echo "  - no uv config was installed (needs '-cm local' without '-sc')"
        return 0
    fi
    if (( ${#PYTHON_CHANGED[@]} == 0 )); then
        echo "  - uv config already up to date"
    fi
    for file in "${PYTHON_CHANGED[@]}"; do
        if [[ -e "$HOME/$PYTHON_BACKUP_REL/$file" ]]; then
            echo "  - ~/$file (previous version: ~/$PYTHON_BACKUP_REL/$file)"
        else
            echo "  - ~/$file (new)"
        fi
    done
    echo "  Check with: uv python find (should print a path under ~/.local/share/mise/installs/python)"
    return 0
}

# standalone entrypoint: only runs when invoked directly, not when sourced by the root installer
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    setup_install "$@" || exit $?
    run_install python
fi
