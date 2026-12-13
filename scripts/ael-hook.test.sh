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

has_version() { [ -n "$version" ] && [ "$(ael --version)" = "ael $version" ]; }
if command -v ael >/dev/null; then
  check "skill-tools provides ael at the pinned version" has_version
else
  msg skip "skill-tools provides ael at the pinned version"
fi

four_systems() {
  local got
  got="$(sed -n '/aelAssets = {/,/^ *};/s/^ *\([a-z0-9_]*-[a-z]*\) = {.*hash = "sha256-.*/\1/p' flake.nix | sort | tr '\n' ' ')"
  [ "$got" = "aarch64-darwin aarch64-linux x86_64-darwin x86_64-linux " ]
}
check "flake pins ael assets for all four systems" four_systems

readme_version() { [ -n "$version" ] && grep -q "ael $version" README.md; }
check "README ael version matches flake" readme_version

# --- hooks/ael-hook.sh ---

hook="$PWD/hooks/ael-hook.sh"
fixture="$PWD/scripts/fixtures/ael-layers"
real_ael="$(command -v ael || true)"
violation='import { store } from "../infra/store.ts";'

# ael を PATH から外した PATH(python3 と git は残す)
mkdir -p "$tmp/keep"
ln -s "$(command -v python3)" "$tmp/keep/python3"
ln -s "$(command -v git)" "$tmp/keep/git"
noael="$tmp/keep:$(python3 -I -c 'import os; print(":".join(d for d in os.environ["PATH"].split(":") if not os.path.exists(os.path.join(d, "ael"))))')"

# 偽の ael: 引数と環境を記録し、STUB_OUT を出して STUB_EXIT で終わる
mkdir -p "$tmp/stub"
cat >"$tmp/stub/ael" <<'STUB'
#!/usr/bin/env bash
printf '%s AEL_NO_DAEMON=%s AEL_ARCHITECT=%s\n' "$*" "${AEL_NO_DAEMON:-}" "${AEL_ARCHITECT:-}" >>"$STUB_LOG"
cat >/dev/null
printf '%s' "${STUB_OUT:-}"
exit "${STUB_EXIT:-0}"
STUB
chmod +x "$tmp/stub/ael"
export STUB_LOG="$tmp/stub.log"

# repo <name> <committed|staged|untracked|nocommit|none>: fixture を写したリポジトリを作る
repo() {
  local d="$tmp/$1"
  cp -R "$fixture" "$d"
  git -C "$d" init -q
  git -C "$d" config user.email t@example.com
  git -C "$d" config user.name t
  case "$2" in
    committed) git -C "$d" add -A ;;
    staged) git -C "$d" add src tsconfig.json ;;
    untracked | none) git -C "$d" add src tsconfig.json ;;
  esac
  [ "$2" = none ] && rm -rf "$d/.ael"
  [ "$2" = nocommit ] || git -C "$d" commit -q -m init
  [ "$2" = staged ] && git -C "$d" add -f .ael
  printf '%s' "$d"
}

# payload <dir> <event-name> [stop_hook_active]
payload() {
  python3 -I -c 'import json,sys; d={"hook_event_name": sys.argv[2], "cwd": sys.argv[1], "session_id": "t", "tool_name": "Edit", "tool_input": {"file_path": sys.argv[1] + "/src/domain/rule.ts"}}
if len(sys.argv) > 3: d["stop_hook_active"] = sys.argv[3] == "true"
print(json.dumps(d))' "$@"
}

# fire <path> <event> <stdin>: hook を実行し、出力を out に、終了コードを rc に入れる
fire() {
  rc=0
  out="$(printf '%s' "$3" | PATH="$1" bash "$hook" "$2" 2>/dev/null)" || rc=$?
}

violate() { printf '%s\n' "$violation" | cat - "$1/src/domain/rule.ts" >"$1/x" && mv "$1/x" "$1/src/domain/rule.ts"; }
silent() { [ "$rc" -eq 0 ] && [ -z "$out" ]; }
blocks() { [ "$rc" -eq 0 ] && grep -q '"decision": *"block"' <<<"$out" && grep -q "$1" <<<"$out"; }
stub_unused() { [ ! -s "$STUB_LOG" ]; }

# 何もしない場合
d="$(repo noael committed)"
violate "$d"
fire "$noael" post-tool-use "$(payload "$d" PostToolUse)"
check "no ael on PATH is silent" silent

mkdir -p "$tmp/plain"
: >"$STUB_LOG"
fire "$tmp/stub:$PATH" post-tool-use "$(payload "$tmp/plain" PostToolUse)"
outside() { silent && stub_unused; }
check "outside a git repository is silent" outside

d="$(repo none none)"
: >"$STUB_LOG"
fire "$tmp/stub:$PATH" post-tool-use "$(payload "$d" PostToolUse)"
check "repository without .ael does not run ael" outside

d="$(repo nokcl untracked)"
rm "$d/.ael/kcl.mod"
: >"$STUB_LOG"
fire "$tmp/stub:$PATH" stop "$(payload "$d" Stop)"
check ".ael without kcl.mod is treated as absent" outside

: >"$STUB_LOG"
fire "$tmp/stub:$PATH" post-tool-use ''
empty_in() { silent && stub_unused; }
check "empty or broken hook input is silent" empty_in
fire "$tmp/stub:$PATH" post-tool-use '{'
check "empty or broken hook input is silent" empty_in

# 偽の ael で確かめる場合
d="$(repo stubrepo untracked)"
: >"$STUB_LOG"
fire "$tmp/stub:$PATH" post-tool-use "$(payload "$d/src" PostToolUse)"
subdir() { grep -q "check --json --root $(cd "$d" && pwd -P)" "$STUB_LOG"; }
check "subdirectory finds the top-level .ael" subdir
env_set() { grep -q 'AEL_NO_DAEMON=1 AEL_ARCHITECT=1' "$STUB_LOG"; }
check "ael runs without daemon and as architect" env_set

STUB_OUT='{"diagnostics":[{"severity":"warning","rule":"x/y","message":"m","loc":null}]}' STUB_EXIT=0 \
  fire "$tmp/stub:$PATH" post-tool-use "$(payload "$d" PostToolUse)"
check "uncommitted warnings only do not block" silent
STUB_OUT='not json' STUB_EXIT=1 fire "$tmp/stub:$PATH" post-tool-use "$(payload "$d" PostToolUse)"
check "uncommitted unreadable check output is silent" silent
STUB_OUT='{"diagnostics":[{"severity":"error","rule":"x/y","message":"m","loc":null}]}' STUB_EXIT=70 \
  fire "$tmp/stub:$PATH" post-tool-use "$(payload "$d" PostToolUse)"
check "uncommitted check that crashed is silent" silent
STUB_OUT='{"diagnostics":null}' STUB_EXIT=0 fire "$tmp/stub:$PATH" post-tool-use "$(payload "$d" PostToolUse)"
check "uncommitted check without a diagnostics list is silent" silent
STUB_OUT='{"diagnostics":[{"severity":"error","rule":"arch/x","message":"m1","loc":{"file":"src/a.ts","line":3}},{"severity":"warning","rule":"lint/w","message":"w","loc":null}]}' STUB_EXIT=1 \
  fire "$tmp/stub:$PATH" post-tool-use "$(payload "$d" PostToolUse)"
stub_block() { blocks 'ael check: 1 error' && grep -qF -- '- arch/x src/a.ts:3: m1' <<<"$(python3 -I -c 'import json,sys; print(json.loads(sys.stdin.read())["reason"])' <<<"$out")" && ! grep -q 'lint/w' <<<"$out"; }
check "uncommitted error diagnostics block with rule loc and message" stub_block

d="$(repo stubc committed)"
STUB_OUT='{"decision":"block","reason":"x"}' STUB_EXIT=70 fire "$tmp/stub:$PATH" stop "$(payload "$d" Stop)"
check "committed ael hook crash exits zero" silent

registered() {
  python3 -I -c 'import json,sys
h = json.load(open("hooks/hooks.json"))["hooks"]
def cmds(ev, matcher=None):
    return [c["command"] for e in h.get(ev, []) if matcher is None or e.get("matcher") == matcher for c in e["hooks"]]
ok = any("ael-hook.sh\" post-tool-use" in c for c in cmds("PostToolUse", "Write|Edit"))
ok = ok and any("ael-hook.sh\" stop" in c for c in cmds("Stop"))
ok = ok and not any("ael-hook.sh" in c for c in cmds("SessionStart"))
sys.exit(0 if ok else 1)'
}
check "hooks.json registers post-tool-use and stop only" registered

# 実物の ael で確かめる場合
if [ -z "$real_ael" ]; then
  msg skip "real ael cases"
  exit "$fail"
fi

d="$(repo clean committed)"
fire "$PATH" post-tool-use "$(payload "$d" PostToolUse)"
check "committed clean tree does not block" silent

d="$(repo committed committed)"
violate "$d"
fire "$PATH" post-tool-use "$(payload "$d" PostToolUse)"
forbidden() { blocks 'arch/forbidden-dep'; }
check "committed violation blocks on post-tool-use" forbidden
fire "$PATH" stop "$(payload "$d" Stop false)"
check "committed violation blocks on stop" forbidden
same() {
  local want
  want="$(payload "$d" PostToolUse | (cd "$d" && AEL_NO_DAEMON=1 AEL_ARCHITECT=1 ael hook --root "$d" claude-code post-tool-use))"
  fire "$PATH" post-tool-use "$(payload "$d" PostToolUse)"
  [ "$out" = "$want" ]
}
check "committed output equals the ael hook output" same
printf '\n# note\n' >>"$d/.ael/system.k"
fire "$PATH" post-tool-use "$(payload "$d" PostToolUse)"
not_readonly() { [ "$rc" -eq 0 ] && ! grep -q 'model/readonly-spec' <<<"$out"; }
check "committed spec edit is not blocked as readonly" not_readonly

d="$(repo uncommitted untracked)"
violate "$d"
fire "$PATH" post-tool-use "$(payload "$d" PostToolUse)"
detail() { blocks 'arch/forbidden-dep' && grep -q 'src/domain/rule.ts:1' <<<"$out" && grep -q 'forbidden by' <<<"$out"; }
check "uncommitted violation blocks with rule message and loc" detail
fire "$PATH" stop "$(payload "$d" Stop false)"
check "uncommitted violation blocks on stop" forbidden
fire "$PATH" stop "$(payload "$d" Stop true)"
check "uncommitted stop does not block twice in a row" silent

d="$(repo staged staged)"
violate "$d"
fire "$PATH" post-tool-use "$(payload "$d" PostToolUse)"
check "staged but uncommitted .ael is checked directly" forbidden

d="$(repo nocommit nocommit)"
violate "$d"
fire "$PATH" post-tool-use "$(payload "$d" PostToolUse)"
check "repository without commits is checked directly" forbidden

d="$(repo broken untracked)"
printf 'ael.Component(\n' >>"$d/.ael/system.k"
fire "$PATH" post-tool-use "$(payload "$d" PostToolUse)"
compile_error() { [ "$rc" -eq 0 ] && grep -q '"decision": *"block"' <<<"$out"; }
check "uncommitted broken spec blocks with the compile error" compile_error

exit "$fail"
