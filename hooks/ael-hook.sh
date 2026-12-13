#!/usr/bin/env bash
# ael-hook: AEL の構成の検査を hymme の hook から呼ぶ(PostToolUse の Write|Edit と Stop)。
# 使い方: ael-hook.sh <post-tool-use|stop>   stdin に hook の JSON。止めるときは {"decision":"block",...} を出す。
# git の最上位に .ael/kcl.mod が無いか、ael が PATH に無ければ何もしない。失敗しても常に exit 0。
set -uo pipefail

self="$(realpath "$0" 2>/dev/null || python3 -I -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$0")"
here="$(CDPATH='' cd -P "$(dirname "$self")" >/dev/null && pwd -P)"

python3 -I "$here/ael_hook.py" "${1:-}" || true
exit 0
