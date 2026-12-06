#!/bin/sh
set -eu

case $#:$* in
    0:|1:--remove-config) ;;
    *) echo 'Usage: ./uninstall.sh [--remove-config]' >&2; exit 2 ;;
esac
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
command -v git >/dev/null || { echo 'Git is required.' >&2; exit 1; }

unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE
for key in smart-add sa smart-commit sc smart sm smart-review sr; do
    case $key in
        sa|smart-add) action=add ;;
        sc|smart-commit) action=commit ;;
        sr|smart-review) action=review ;;
        *) action=batch ;;
    esac
    expected=$(printf '!GIT_SMART_INSTALLED=1 exec "$HOME/.local/bin/git-smart-%s"' "$action")
    if current=$(git config --global --get-all "alias.$key") && [ "$current" = "$expected" ]; then
        git config --global --fixed-value --unset-all "alias.$key" "$expected"
    fi
done
for action in add commit batch review; do
    target=$HOME/.local/bin/git-smart-$action
    if [ -L "$target" ] && [ "$(readlink -- "$target")" = "$root/bin/git-smart-$action" ]; then
        rm -- "$target"
    fi
done
if [ "$#" -eq 1 ]; then
    config_dir=${XDG_CONFIG_HOME:-"$HOME/.config"}/git-smart
    rm -f -- "$config_dir/config.toml"
    rmdir -- "$config_dir" 2>/dev/null || true
fi
