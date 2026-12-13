# hymme に AEL を組み込む設計

## 目的

利用者は TypeScript、Go、C、Rust、Python のプロジェクトを、hymme と superpowers の工程でエージェントと開発している。hymme はこれまで振る舞いの正しさ(TLA+、Gherkin、テスト、カバレッジ)を確かめてきた。一方、構成が崩れること(層をまたぐ import、決めた理由の忘却、守るべき性質を確かめるテストの消失)を確かめる仕組みは、プロジェクトごとに自前で書いていた(例: 層の依存の向きを確かめるテスト)。

AEL(https://ael.sh、`0xff-ai/ael`、Apache-2.0)は、`.ael/` に書いた構成と決定に対してコードを手元で検査する。hymme がこれを前提にすれば、どのプロジェクトでも同じ形で構成を守らせられる。

担当は次のように分ける。

- hymme: 振る舞いが正しいか。
- AEL: 構成と決定が守られているか。加えて、大事な不変条件を確かめるテストが結び付いたまま残っているか。

## 試して分かったこと(2026-12-14、層構造を持つ TypeScript のリポジトリの写し、ael 0.2.0)

- 設計文書に書かれた層の決まりを `.ael/system.k`(部品 23、`Decision` 1)に写すと、既存のコードは `ael check` を通った。検査は 0.7 秒だった。
- domain から infrastructure への import を足すと `arch/forbidden-dep` で落ちた。エラーには決定の理由と却下した案が載る。
- `ael contract <file>` は持ち主の部品、import してはいけない先、結び付いていないテストを出す。
- `ael hook claude-code post-tool-use` と `stop` は、違反があると `{"decision":"block", ...}` を返す。`.ael/` が無いリポジトリでは何も出さず、終了コードは 0 になる。
- テストのファイル(`*.test.ts`)は AEL の索引に入らない。ownership の glob をテストに向けると `bind/broken-anchor` になる。
- 「domain は `fs` を import しない」のような、外部のモジュールに対する禁止は試していない。

## 到達点

- hymme の `skill-tools` を入れると `ael` が PATH に載る(dotfiles は今のまま hymme の `skill-tools` を入れるだけでよい)。
- `.ael/` を持つリポジトリでは、hymme の plugin を入れているだけで、AEL の hook が編集の直後と作業の終わりに違反を止める。
- hymme の工程表(using-hymme)の各工程に、AEL を使う場所が書かれている。
- `.ael/` の作り方と、大事な不変条件をテストに結び付ける手順を、hymme のスキルが示す。
- `.ael/` を持つリポジトリでは、統合の入口が `ael check --strict` の合格を求める。

## 目標としないこと

- 利用者の各プロジェクトに `.ael/` を作ること。この設計のあとで、プロジェクトごとに行う。
- Gherkin や TLA+ から `.ael/` を自動で生成すること。AEL の書き方がまだ変わりうるので、生成器を持たない。
- `.ael/` を持たないリポジトリに AEL を強制すること。`.ael/` の有無で入る・入らないを決める。
- プロジェクトがすでに持っている、層の依存を確かめる自前のテストを消すこと。

## 失敗とみなすもの

- `.ael/` を持たないリポジトリで、AEL の hook が作業を止めたり、遅くしたり、出力を足したりする。
- AEL の hook が hymme の hook と食い違う指示を出す。
- 編集のたびに、目に見えるほど待たされる。
- hymme と AEL の両方に同じ性質を書き、片方だけ更新されて食い違う。

## 制約

- AEL は 0.2.0 で、0.1.0 から 1 日で上がった。書き方と CLI はまだ変わりうる。
- 中身まで解析するのは Rust、TypeScript(と JavaScript)、Go、Python、C だけ。Go と Python は experimental、C はヘッダに注意がある。
- 利用者の手元の Mac は x86_64-darwin。AEL は 4 つのシステム(aarch64-darwin、x86_64-darwin、aarch64-linux、x86_64-linux)すべてに、ビルド済みのバイナリを GitHub Release で出している。
- hymme の検査は hook が書いた記録だけを根拠にする(using-hymme の「強制のしくみ」)。

## 考えた案

| 案 | 中身 | 判断 |
|---|---|---|
| A | AEL には構成(部品、`forbids`、`Decision`)だけを書く | 安いが、hymme で決めた不変条件と AEL がつながらない |
| **B(採用)** | A に加えて、safety と security の不変条件だけを `Invariant` に写し、テストを `verified_by` で結び付ける | 担当が分かれたまま、大事な性質だけがつながる。写す量が少ないので二重管理の手間も小さい |
| C | Gherkin や TLA+ から `.ael/` を自動で生成する | 写せるのは一部だけで、AEL の変化に生成器が追いつけない |

利用者は B を選んだ。`ael` は dotfiles ではなく hymme から入れることも、利用者が決めた。

## 利用者が決めたこと

- 案 B を採る。
- `ael` は hymme の flake の `skill-tools` に入れる。
- hymme は現状のまま残し、AEL だけに作り替えない。
- `.ael/` を git に含めるのは次のどちらかのときだけにする。
  - `.ael/` がすでに git の管理下にある(`git ls-files .ael` が何か返す)。
  - `.ael/` が管理外で、利用者がそのリポジトリでコミットに含めるようはっきり指示した。
- `.ael/` の書き換えはエージェントに任せる。AEL の「コミット済みの spec は読み取り専用」の保護(`model/readonly-spec`)は切る。ルールを緩める変更は diff-review で捕まえる。

## 設計

### 1. `ael` を `skill-tools` に入れる(flake.nix)

GitHub Release の `ael-<triple>.tar.gz` を、システムごとに `fetchurl` で取る。版とハッシュは固定する。

| Nix の system | 資産 |
|---|---|
| aarch64-darwin | `ael-aarch64-apple-darwin.tar.gz` |
| x86_64-darwin | `ael-x86_64-apple-darwin.tar.gz` |
| aarch64-linux | `ael-aarch64-unknown-linux-gnu.tar.gz` |
| x86_64-linux | `ael-x86_64-unknown-linux-gnu.tar.gz` |

ハッシュは Release の `SHA256SUMS` と照合してから付ける。展開した `ael` を `tools` に足す。npm 版は使わない。Node に依存するうえ、hook は PATH 上の `ael` を呼ぶからである。

### 2. AEL の hook を hymme の hook から呼ぶ(hooks/hooks.json)

`ael hook install` でリポジトリごとに `.claude/settings.json` を書き換える方法は採らない。hymme の `hooks.json` に、AEL の Claude Code の hook を登録する。

| Claude Code のイベント | 呼ぶもの |
|---|---|
| PostToolUse(Write、Edit) | `ael hook claude-code post-tool-use` |
| Stop | `ael hook claude-code stop` |

- 薄い包み(`hooks/ael-hook.sh`)を経由する。包みは、`ael` が PATH に無いとき、または作業ディレクトリの git のトップに `.ael/kcl.mod` が無いときに、何も出さず 0 で終わる。
- 包みは `AEL_NO_DAEMON=1` を付けて呼び、worktree ごとの常駐プロセスを残さない(0.7 秒で終わるので常駐は要らない)。
- 包みは `AEL_ARCHITECT=1` を付けて呼ぶ。コミット済みの `.ael/` をエージェントが書き換えても、AEL の hook が `model/readonly-spec` で止めないようにするためである(利用者の決定)。hook の外で実行する `ael check` は、端末が無いと `.ael/` の未コミットの変更で終了コード 3 になるので、スキルと工程表では `ael check --yes` と書く。
- SessionStart の hook は登録しない。AEL の session-start は起動、clear、compact のたびに約 7.6 KB の全体の地図を文脈に足す。地図は、スキルが必要なときに `ael map` で引かせる(設計者の判断)。
- AEL の `decision: block` はそのまま Claude Code に返す。hymme の側で言い換えない。
- **HEAD のコミットに `.ael/kcl.mod` が無いとき**(管理外のときと、`git add` したがまだコミットしていないとき): AEL の hook は何も出さない(2026-12-14 に確かめた。HEAD に `.ael/` が無いと、違反があっても `post-tool-use` と `stop` の出力は空だった。一方 `ael check` は同じ違反を検出した)。そこで包みは、HEAD に `.ael/kcl.mod` が無ければ(`git cat-file -e HEAD:.ael/kcl.mod` が失敗すれば)AEL の hook を呼ばず、自分で `ael check --json` を実行する。`diagnostics` に `severity` が `error` のものがあれば、`{"decision":"block","reason":...}` を返す。reason には `rule`、`message`、`loc` を並べる。`ael check` の出力が JSON として読めないときと、終了コードが 0 と 1 以外のときは、block を出さず 0 で終わる。
- 包みは、自分の入力(hook の JSON)が空か壊れていても、何も出さず 0 で終わる。AEL の hook が異常終了しても 0 で終わる。hook の失敗でセッションを壊さないためである。

### 3. AEL のスキルを hymme に置く(skills/ael-flow)

`ael hook install claude-code` がリポジトリごとに書く `.claude/skills/ael/SKILL.md` は使わない。hymme に `hymme:ael-flow` を置き、次の三つの場面を受け持たせる。

- **ふだんの編集**: 作業の初めに `ael map`、ファイルを直す前に `ael contract <file>`、直した後に `ael check --yes`。
- **既存のリポジトリに入れる**: `ael doc onboarding` の手順(`ael scan` → 部品の割り当てだけの下書き → `ael reconcile` → 書かれた意図からだけ `forbids` を足す → `ael check --strict --depth` → `ael lock`)に従う。`forbids` は観測した import から作らず、README や設計文書に書かれた意図から作る。
- **不変条件を結び付ける(案 B の中心)**: hymme の設計で見つけた不変条件のうち、safety と security に当たるものを `ael.Invariant` に写す。拾う元は agent-loop の TLA+ の設定ファイルの `INVARIANT` と、test-design の抽出の台帳である。safety か security かは写すときにエージェントが判断して `category` に書く。hymme の成果物に分類の欄は足さない(設計者の判断。分類の誤りは diff-review で見る)。`scope` で部品を指定し、検証しているテストを `verified_by` で結び付ける。結び付けの書き方は推測せず、`ael scan --path <file> --anchors` の出力から写す。

AEL の書き方の細部はスキルに写さず `ael doc <topic>` を引かせる。AEL の版が上がっても、スキルが古くならないようにするためである。

### 4. 工程表に書き足す(skills/using-hymme/SKILL.md)

| 工程 | 書き足すこと |
|---|---|
| 設計中 | 構成の決定(部品の境界、依存の禁止、却下した案)は `.ael/` の `Decision` と `forbids` にする。対象のリポジトリに `.ael/` が無ければ、`hymme:ael-flow` の「既存のリポジトリに入れる」を先に行うか、利用者に尋ねる |
| spec 承認後 | test-design で safety と security の不変条件が出たら、`hymme:ael-flow` で `Invariant` にし、テストができた時点で `verified_by` を結び付ける |
| 実行 | 編集の前に `ael contract`。違反は hook が止める |
| 完了前 | `.ael/` があれば `ael check --strict --yes` |
| レビュー | `.ael/` の変更のうち、ルールを緩めるものは diff-review の必須の確認にする。対象: `forbids`、`Invariant`、`verified_by`、`Decision` を消す。waiver を足す。`ael lock` で関数の形や検証の固定を付け直す。`.ael/kcl.mod` を消す |

### 5. 統合の入口(agentloop/lib/hymme/checks.py の integration)

git のトップに `.ael/kcl.mod` があるリポジトリでは、統合の入口が次を求める。

- この変更で `ael check --strict` が 0 で終わった記録(`--yes` の有無は問わない)。hymme の hook が、Bash から直接実行された `ael check` を、ほかの検査の記録と同じく変更の識別子と終了コードつきで記録する。`cd` 以外のコマンドと一緒に実行したもの(パイプ、`;`、`&&` でつないだもの)は、終了コードがどのコマンドのものか区別できないので、合格として記録しない。記録には `.ael/` の中身のハッシュ(`.ael/` の下の、`.gen/` を除くファイルの内容)も入れ、統合の入口は今の中身と合う記録だけを数える。`.ael/` が管理外だと、書き換えても変更の識別子が変わらないためである。`--base` は既定の HEAD のままにする。読み取り専用の保護を切ったので、base は違反の判定に関わらない。
- `.ael/` のルールを緩める変更は、統合の入口の自動の検査には数えない。diff-review で捕まえる(利用者の決定)。

`.ael/` が無いリポジトリでは何も足さない。

### 6. `.ael/` を git に含めるかどうか

利用者が決めた規則(上の「利用者が決めたこと」)を、スキルと hook の両方で守らせる。

- **管理下のとき**: `.ael/` の変更はほかのコードと同じく `hymme:micro-commit` でコミットする。
- **管理外のとき(既定)**: `.ael/` を手元だけに置く。`hymme:ael-flow` が `.ael/` を作ったら、`.git/info/exclude` に `.ael/` を書く。`.gitignore` は書き換えない(書き換えるとそれ自体がコミットに入る変更になるため。これは設計者の判断)。こうすると、hymme の「未コミットの変更を残さない」規則にも、`git status` にも出ない。
- **管理外から含めるようになるとき**: 利用者の指示があったときだけ、`.git/info/exclude` から `.ael/` の行を消し、`.ael/` をコミットする。指示の有無はエージェントが会話から判断する。hook で承認を記録する仕組み(`hymme claims request` など)は使わない。
- **hook による予防**: `.ael/` が管理外のリポジトリで、`git add` が `.ael/` を含めようとしたら、hymme の PreToolUse の hook が止め、「利用者の指示があるときだけ `.git/info/exclude` から外してから追加する」と案内する。`git add -A` や `git add .` は、exclude があれば `.ael/` を拾わないので止めない。
- **管理外のときの検査**: `ael check` と AEL の hook は、管理下かどうかに関係なく動く。統合の入口が求める `ael check --strict` の記録も同じ。一方、diff-review は git の差分を見るので、管理外の `.ael/` の書き換えはレビューに出ない。利用者が手元だけに置くと決めたものなので、これは受け入れる。

### 7. README

「含めているもの」に `ael` と版を書く。「TLA+ と Apalache のバージョン」と並べて、AEL の版の上げ方(資産の URL、`SHA256SUMS` との照合、4 つのハッシュ)を書く。

## 確かめ方

- `nix flake check` に次を足す。
  - 包みの hook の検査: `.ael/` が無い git リポジトリで出力が空で 0 になる。`.ael/` があり違反があるときに `decision: block` が出る。これを `.ael/` が管理下のときと管理外のときの両方で確かめる。`ael` が PATH に無いときに出力が空で 0 になる。
  - git add の予防の検査: `.ael/` が管理外のとき、`git add .ael` を止める。管理下のときは止めない。
  - 統合の入口の検査: `.ael/` があり `ael check` の記録が無いときに止める。記録があれば通す。`.ael/` が無いときは関係しない。
- 実システムでの確かめ: 層構造を持つ小さな TypeScript のリポジトリ(テストの fixture と同じもの)に `.ael/` を置き、plugin を入れた Claude Code で層の違反を書かせ、hook が止めることを見る。`.ael/` の無いリポジトリでは何も起きないことも見る。

## 作る人に任せること

- 包みのスクリプトの言語(bash か、`hymme_hook.py` への組み込み)。
- `hymme:ael-flow` の文の組み立てと、ほかのスキルからの参照のしかた。
- 統合の入口の記録の形。既存の記録の形にそろえる。
- 検査のための小さな `.ael/` の置き場(テストの fixture)。
