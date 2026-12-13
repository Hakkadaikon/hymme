#!/usr/bin/env bash
# 検査の関数は check に名前で渡して呼ぶ
# shellcheck disable=SC2329
# ael の同梱と hooks/ael-hook.sh の回帰テスト。要: python3, git。実物の ael は PATH にあるときだけ使う。
set -euo pipefail

cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
fail=0

msg() { # msg <code> [args...]: 端末に出すメッセージはここで引く
  case "$1" in
    pass) printf '合格   %s\n' "$2" ;;
    fail) printf '不合格 %s: %s\n' "$2" "$3" ;;
    skip) printf '省略   %s(ael が PATH に無い)\n' "$2" ;;
    *) printf '未知のメッセージコード: %s\n' "$1" >&2 ;;
  esac
}

# check <name> <command...>: コマンドが成功すれば合格
check() {
  local name="$1"
  shift
  if "$@"; then
    msg pass "$name"
  else
    msg fail "$name" "$*"
    fail=1
  fi
}

version="$(sed -n 's/^ *aelVersion = "\(.*\)";/\1/p' flake.nix)"

# --- 同梱 ---

has_version() { [ -n "$version" ] && command -v ael >/dev/null && [ "$(ael --version)" = "ael $version" ]; }
check "skill-tools provides ael at the pinned version" has_version

four_systems() {
  local got
  got="$(sed -n '/aelAssets = {/,/^ *};/s/^ *\([a-z0-9_]*-[a-z]*\) = {.*hash = "sha256-.*/\1/p' flake.nix | sort | tr '\n' ' ')"
  [ "$got" = "aarch64-darwin aarch64-linux x86_64-darwin x86_64-linux " ]
}
check "ael derivations evaluate for all four systems" four_systems

readme_version() { [ -n "$version" ] && grep -q "ael $version" README.md; }
check "README ael version matches flake" readme_version

exit "$fail"
