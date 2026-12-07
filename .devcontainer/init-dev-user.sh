#!/usr/bin/env bash
set -euo pipefail


WORKSPACE=/workspace
TARGET_USER=dev
REMOTE_USER="${SUDO_USER:-$TARGET_USER}"

WS_UID=$(stat -c '%u' "$WORKSPACE")
WS_GID=$(stat -c '%g' "$WORKSPACE")
DEV_UID=$(id -u "$TARGET_USER")
DEV_GID=$(id -g "$TARGET_USER")

MOUNT_HOME=/home/"$TARGET_USER"

if [ "$REMOTE_USER" = "root" ]; then
    ACTIVE_HOME="/root"
else
    ACTIVE_HOME="$MOUNT_HOME"
fi


mkdir -p "$MOUNT_HOME"/.local/state "$MOUNT_HOME"/.local/share

if [ "$ACTIVE_HOME" != "$MOUNT_HOME" ]; then
    for item in .claude .cache .local; do
        [ -d "$MOUNT_HOME/$item" ] || continue
        if [ -e "$ACTIVE_HOME/$item" ] && [ ! -L "$ACTIVE_HOME/$item" ]; then
            echo "warning: replacing $ACTIVE_HOME/$item with symlink to $MOUNT_HOME/$item" >&2
            rm -rf "${ACTIVE_HOME:?}/$item"
        fi
        ln -sfn "$MOUNT_HOME/$item" "$ACTIVE_HOME/$item"
    done
    for file in .claude.json .gitconfig .zshrc.host; do
        [ -f "$MOUNT_HOME/$file" ] && ln -sf "$MOUNT_HOME/$file" "$ACTIVE_HOME/$file"
    done

    if [ -d "$MOUNT_HOME/.config/nvim" ]; then
        mkdir -p "$ACTIVE_HOME/.config"
        if [ -e "$ACTIVE_HOME/.config/nvim" ] && [ ! -L "$ACTIVE_HOME/.config/nvim" ]; then
            echo "warning: replacing $ACTIVE_HOME/.config/nvim with symlink" >&2
            rm -rf "$ACTIVE_HOME/.config/nvim"
        fi
        ln -sfn "$MOUNT_HOME/.config/nvim" "$ACTIVE_HOME/.config/nvim"
    fi
fi

for vol in /workspace/web/node_modules /workspace/web/.next /workspace/.venv; do
    [ -d "$vol" ] || continue
    if ! chown "$WS_UID":"$WS_GID" "$vol" 2>&1; then
        echo "warning: failed to chown $vol" >&2
    fi
done


if [ "$REMOTE_USER" = "root" ]; then
    exit 0
fi

if [ "$WS_UID" = "$DEV_UID" ] && [ "$WS_GID" = "$DEV_GID" ]; then
    exit 0
fi

if [ "$WS_UID" != "0" ]; then
    if [ "$DEV_GID" != "$WS_GID" ]; then
        if ! groupmod -g "$WS_GID" "$TARGET_USER" 2>&1; then
            echo "warning: failed to remap $TARGET_USER GID to $WS_GID" >&2
        fi
    fi
    if [ "$DEV_UID" != "$WS_UID" ]; then
        if ! usermod -u "$WS_UID" -g "$WS_GID" "$TARGET_USER" 2>&1; then
            echo "warning: failed to remap $TARGET_USER UID to $WS_UID" >&2
        fi
    fi
    if ! chown -R "$TARGET_USER":"$TARGET_USER" "$MOUNT_HOME" 2>&1; then
        echo "warning: failed to chown $MOUNT_HOME" >&2
    fi
else
    echo "error: rootless Docker detected but remoteUser is not root." >&2
    echo "       Set DEVCONTAINER_REMOTE_USER=root before starting the container," >&2
    echo "       or use 'ods dev up' which sets it automatically." >&2
    exit 1
fi
