#!/bin/sh
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
command -v git >/dev/null || { echo 'Git is required.' >&2; exit 1; }
command -v python3 >/dev/null || { echo 'Python 3.11 or later is required.' >&2; exit 1; }
python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
    { echo 'Python 3.11 or later is required.' >&2; exit 1; }

unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE
exec python3 -I -c '
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root / "src"))
from git_smart.setup import install
raise SystemExit(install(root, sys.argv[2:]))
' "$root" "$@"
