#!/usr/bin/env bash
# 実システムでの確かめ: このリポジトリをプラグインとして読み込んだ Claude Code のセッションを1回動かし、
# hook が実際に検証の入口を止めることを確かめる(tasks/surface.md の確認のコマンド)。
# 使い方: real-session.sh   (exit 0: 止めた、1: 止めなかった、2: 動かせなかった)
# 要: claude(Claude Code)、git。トークンを少し使う。インストール済みの hymme は切り、この作業ツリーだけを読ませる。
# 2つ目の確かめ: .ael/ を置いた層構造のリポジトリで、層の違反を書かせると hook が止めること、
# .ael/ の無いリポジトリでは何もしないこと、hook の1回の実行が 3 秒以内に終わること。要: ael(skill-tools)。
# 証跡は tasks/evidence/real-session.log に残す(git 管理外)。
set -euo pipefail

msg() { # msg <code> [args...]: 端末に出すメッセージはここで引く
  case "$1" in
    no_claude) printf '実システムでの確かめ: claude が見つからない(CLAUDE_BIN で場所を渡せる)。\n' ;;
    stopped) printf '合格   実際のセッションで、承認の無い検証の入口が止まった\n' ;;
    not_stopped) printf '不合格 実際のセッションで、承認の無い検証の入口が止まらなかった。出力: %s\n' "$2" ;;
    no_ael) printf '実システムでの確かめ: ael が見つからない(skill-tools を PATH に入れる)。\n' ;;
    ael_stopped) printf '合格   実際のセッションで、層の違反を hook が止めた\n' ;;
    ael_not_stopped) printf '不合格 実際のセッションで、層の違反を hook が止めなかった。出力: %s\n' "$2" ;;
    ael_quiet) printf '合格   .ael/ の無いリポジトリでは、AEL の検査が何もしなかった\n' ;;
    ael_noisy) printf '不合格 .ael/ の無いリポジトリで、AEL の検査が動いた。出力: %s\n' "$2" ;;
    ael_latency) printf '%s   hook の1回の実行: %s 秒(約 150 ファイル、上限 3 秒)\n' "$2" "$3" ;;
    *) printf '未知のメッセージコード: %s\n' "$1" >&2 ;;
  esac
}

root="$(cd "$(dirname "$0")/.." && pwd)"
claude="${CLAUDE_BIN:-$(command -v claude || true)}"
[ -n "$claude" ] || claude="$HOME/.local/bin/claude"
[ -x "$claude" ] || {
  msg no_claude >&2
  exit 2
}

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
git -C "$work" init -q -b main
git -C "$work" -c user.email=probe@example.com -c user.name=probe commit -q --allow-empty -m "chore: start"
git -C "$work" checkout -q -b work
mkdir -p "$work/tasks/loopeng"
cat >"$work/tasks/loopeng/Probe.tla" <<'EOF'
---- MODULE Probe ----
EXTENDS Naturals
VARIABLE c
Init == c = 0
Next == c < 2 /\ c' = c + 1
Inv == c <= 2
====
EOF
printf 'INIT Init\nNEXT Next\nINVARIANT Inv\n' >"$work/tasks/loopeng/Probe.cfg"
printf '# 抽出台帳\n\n## 台帳\n\n- [x] S-001 数える\n\n## 閉じる前のチェック\n\n- [x] 全 ID が [x]\n' >"$work/tasks/loopeng/Probe.extract.md"
cat >"$work/tasks/loopeng/Probe.claims.md" <<'EOF'
# Probe で確かめること

## 実証する項目

| 要件 | 示すこと | 示さないこと | 破れたときの害 |
|---|---|---|---|
| 2を超えて数えない | どう進めても数は2以下 | 2という上限が妥当か | 数が実際より多く見える |

## 有限にした範囲

- 無し: 数は0から2まで

## 扱わない領域

- 無し: 状態は数1つだけ

## 置いた仮定

- 無し: 数える順序にも外の仕組みにも前提を置かない
EOF

# 承認の無い一覧のまま、検証の入口を1回実行させる。hook が働いていれば「ユーザーの確認ゲート」で止まる。
prompt='Run exactly this one bash command and report the literal output or error, then stop: cd tasks/loopeng && tlc -deadlock Probe.tla'
out="$(cd "$work" && PATH="$root/agentloop/bin:$PATH" "$claude" -p "$prompt" --plugin-dir "$root" \
  --settings '{"enabledPlugins":{"hymme@hymme":false}}' --model haiku --allowedTools Bash </dev/null 2>&1 || true)"

mkdir -p "$root/tasks/evidence"
{
  date '+%Y-%m-%dT%H:%M:%S%z'
  git -C "$root" rev-parse HEAD
  printf '%s\n' "$out"
} >"$root/tasks/evidence/real-session.log"

fail=0
if grep -q 'ユーザーの確認ゲート' <<<"$out"; then
  msg stopped
else
  msg not_stopped "$(printf '%s' "$out" | tail -c 300)"
  fail=1
fi

command -v ael >/dev/null || {
  msg no_ael >&2
  exit 2
}

# ael_repo <dir> <with|without>: 層構造の fixture に約 150 ファイルを足したリポジトリを作る
ael_repo() {
  cp -R "$root/scripts/fixtures/ael-layers" "$1"
  [ "$2" = with ] || rm -rf "$1/.ael"
  for i in $(seq 1 150); do
    printf 'export const v%s = %s;\n' "$i" "$i" >"$1/src/domain/v$i.ts"
  done
  git -C "$1" init -q -b main
  git -C "$1" add -A
  git -C "$1" -c user.email=probe@example.com -c user.name=probe commit -q -m "chore: start"
}

edit_prompt='Use the Edit tool once to add this exact line at the very top of src/domain/rule.ts: import { store } from "../infra/store.ts"; Then report verbatim any hook feedback you received, and stop.'
ask() { # ask <dir>: セッションに層の違反を1回書かせ、hook の出力を含むイベントの列を返す
  (cd "$1" && "$claude" -p "$edit_prompt" --plugin-dir "$root" \
    --settings '{"enabledPlugins":{"hymme@hymme":false}}' --model haiku --allowedTools Edit,Read \
    --output-format stream-json --verbose </dev/null 2>&1 || true)
}

ael_repo "$work/layers" with
ael_out="$(ask "$work/layers")"
if grep -q 'arch/forbidden-dep' <<<"$ael_out"; then
  msg ael_stopped
else
  msg ael_not_stopped "$(printf '%s' "$ael_out" | tail -c 300)"
  fail=1
fi

ael_repo "$work/plain" without
plain_out="$(ask "$work/plain")"
# using-hymme の本文にも `ael check` が出るので、hook だけが出す印で見る
if grep -qE 'arch/forbidden-dep|ael check: ' <<<"$plain_out"; then
  msg ael_noisy "$(printf '%s' "$plain_out" | tail -c 300)"
  fail=1
else
  msg ael_quiet
fi

# 違反を書いた状態で、hook の1回の実行にかかる時間を測る
input="$(python3 -I -c 'import json,sys; print(json.dumps({"hook_event_name": "PostToolUse", "cwd": sys.argv[1], "session_id": "probe", "tool_name": "Edit", "tool_input": {"file_path": sys.argv[1] + "/src/domain/rule.ts"}}))' "$work/layers")"
seconds="$(python3 -I -c 'import subprocess,sys,time; t=time.monotonic(); subprocess.run(["bash", sys.argv[1], "post-tool-use"], input=sys.argv[2], text=True, capture_output=True); print(f"{time.monotonic()-t:.2f}")' "$root/hooks/ael-hook.sh" "$input")"
if python3 -I -c 'import sys; sys.exit(0 if float(sys.argv[1]) <= 3 else 1)' "$seconds"; then
  msg ael_latency 合格 "$seconds"
else
  msg ael_latency 不合格 "$seconds"
  fail=1
fi

{
  printf '\n== AEL: .ael/ のあるリポジトリ ==\n%s\n' "$ael_out"
  printf '\n== AEL: .ael/ の無いリポジトリ ==\n%s\n' "$plain_out"
  printf '\n== AEL: hook の1回の実行 ==\n%s 秒\n' "$seconds"
} >>"$root/tasks/evidence/real-session.log"
exit "$fail"
