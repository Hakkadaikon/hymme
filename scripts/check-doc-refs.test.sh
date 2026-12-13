#!/usr/bin/env bash
# check-doc-refs.py の回帰テスト。現行のリポジトリが通ることと、3 種の誤りをそれぞれ止めることを見る。
set -euo pipefail

cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
fail=0

expect() { # expect <exit> <stderr に含む文字列> <名前> <root>
  local out code=0
  out="$(python3 scripts/check-doc-refs.py "$4" 2>&1)" || code=$?
  if [ "$code" = "$1" ] && { [ -z "$2" ] || grep -qF -- "$2" <<<"$out"; }; then
    printf '合格   %s\n' "$3"
  else
    printf '不合格 %s (exit=%s)\n%s\n' "$3" "$code" "$out"
    fail=1
  fi
}

expect 0 '' repo .

mk() { # mk <名前>: 作業コピーを作ってパスを返す
  mkdir -p "$tmp/$1"
  cp -R README.md agents skills hooks "$tmp/$1/"
  find "$tmp/$1" -exec chmod u+w {} +
  printf '%s' "$tmp/$1"
}

r="$(mk unknown)"
printf '\nhymme:no-such-agent を呼ぶ。\n' >>"$r/README.md"
expect 1 'hymme:no-such-agent という agent / スキルは無い' unknown "$r"

r="$(mk hidden)"
printf '\nhymme:test-extract を Skill ツールで呼ぶ。\n' >>"$r/README.md"
expect 1 'hymme:test-extract は一覧から隠したスキル' hidden "$r"

r="$(mk link)"
printf '\n[切れたリンク](../nowhere/SKILL.md)\n' >>"$r/skills/test-design/SKILL.md"
expect 1 'リンク先が無い: ../nowhere/SKILL.md' broken-link "$r"

r="$(mk path)"
# shellcheck disable=SC2016 # 変数名そのものの文字列を書き込む
printf '\n${CLAUDE_PLUGIN_ROOT}/skills/nowhere/SKILL.md を Read する。\n' >>"$r/README.md"
expect 1 'プラグイン内のパスが無い: skills/nowhere/SKILL.md' missing-path "$r"

# AEL の使い方が工程の地図とレビューに載っている
has() { # has <名前> <ファイル> <文字列...>: ファイルにすべての文字列がある
  local name="$1" file="$2" s
  shift 2
  for s in "$@"; do
    if ! grep -qF -- "$s" "$file"; then
      printf '不合格 %s: %s に %s が無い\n' "$name" "$file" "$s"
      fail=1
      return
    fi
  done
  printf '合格   %s\n' "$name"
}
has "ael-flow is referenced and its links resolve" skills/using-hymme/SKILL.md 'hymme:ael-flow'
has "ael-flow covers its scenes and the exclude rule" skills/ael-flow/SKILL.md \
  'ふだんの編集' '既存のリポジトリに入れる' '不変条件を結び付ける' '.git/info/exclude' 'ael contract' 'ael check --yes' 'ael scan --path'
for stage in '- **設計中**' '- **spec 承認後' '- **実行**' '- **完了前**' '- **レビュー**'; do
  if grep -F -- "$stage" skills/using-hymme/SKILL.md | grep -q 'ael'; then
    printf '合格   using-hymme names ael in %s\n' "$stage"
  else
    printf '不合格 using-hymme names ael in %s\n' "$stage"
    fail=1
  fi
done
if grep -F -- '- **設計中**' skills/using-hymme/SKILL.md | grep -q '既存のリポジトリに入れる'; then
  printf '合格   using-hymme says what to do without .ael\n'
else
  printf '不合格 using-hymme says what to do without .ael\n'
  fail=1
fi
has "diff-review lists the ael weakening changes" skills/diff-review/references/design.md \
  'forbids' 'Invariant' 'verified_by' 'Decision' 'waiver' 'ael lock' 'kcl.mod'

exit "$fail"
