#!/bin/sh
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
bin_dir=$HOME/.local/bin
config_dir=${XDG_CONFIG_HOME:-"$HOME/.config"}/git-smart

command -v git >/dev/null || { echo 'Git is required.' >&2; exit 1; }
command -v python3 >/dev/null || { echo 'Python 3.11 or later is required.' >&2; exit 1; }
python3 -I -c 'import sys; import tomllib; sys.exit(sys.version_info < (3, 11))' ||
    { echo 'Python 3.11 or later is required.' >&2; exit 1; }

alias_value() {
    printf '!GIT_SMART_INSTALLED=1 exec "$HOME/.local/bin/git-smart-%s"' "$1"
}

alias_keys() {
    printf '%s\n' smart-add sa smart-commit sc smart sm
}

action_for() {
    case $1 in
        sa|smart-add) printf add ;;
        sc|smart-commit) printf commit ;;
        *) printf batch ;;
    esac
}

unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE
for key in $(alias_keys); do
    expected=$(alias_value "$(action_for "$key")")
    if current=$(git config --global --includes --get-all "alias.$key"); then
        if [ "$current" != "$expected" ]; then
            printf 'Conflicting Git alias %s. Resolve it before installing.\n' "$key" >&2
            exit 1
        fi
    fi
done

for action in add commit batch; do
    target=$bin_dir/git-smart-$action
    source=$root/bin/git-smart-$action
    if [ -e "$target" ] || [ -L "$target" ]; then
        if [ "$(readlink -- "$target" || true)" != "$source" ]; then
            printf 'Conflicting executable %s. Resolve it before installing.\n' "$target" >&2
            exit 1
        fi
    fi
    "$source" --help >/dev/null
done

mkdir -p -- "$bin_dir" "$config_dir"
for action in add commit batch; do
    target=$bin_dir/git-smart-$action
    if [ ! -L "$target" ]; then
        ln -s -- "$root/bin/git-smart-$action" "$target"
    fi
done
if [ ! -e "$config_dir/config.toml" ] && [ ! -L "$config_dir/config.toml" ]; then
    (umask 077; set -C; cat "$root/config.example.toml" > "$config_dir/config.toml")
fi
for key in $(alias_keys); do
    if ! git config --global --includes --get-all "alias.$key" >/dev/null; then
        git config --global "alias.$key" "$(alias_value "$(action_for "$key")")"
    fi
    git "$key" -h >/dev/null
done

case :$PATH: in
    *:"$bin_dir":*) ;;
    *) printf 'Add %s to PATH to run the launchers directly.\n' "$bin_dir" ;;
esac
printf 'Git Smart launchers installed in %s\n' "$bin_dir"
printf 'Configuration is at %s/config.toml\n' "$config_dir"
