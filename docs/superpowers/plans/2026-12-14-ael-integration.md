# AEL Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** hymme ships the `ael` binary, runs AEL's checks from its own hooks in repositories that have `.ael/`, keeps `.ael/` out of git unless it is already tracked, teaches the workflow in a new `ael-flow` skill, and makes the integration gate require a passing `ael check --strict`.

**Architecture:** `ael` 0.2.0 comes from the GitHub release assets, pinned per system in `flake.nix`. A new hook pair (`hooks/ael-hook.sh` → `hooks/ael_hook.py`) forwards PostToolUse(Write|Edit) and Stop to `ael hook claude-code` when HEAD holds `.ael/kcl.mod`, and otherwise runs `ael check --json` itself. `hooks/git_guard.py` refuses to add an untracked `.ael/`. `agentloop/lib/hymme/hook.py` records direct `ael check` runs, and `checks.integration` requires one that passed on the current change and the current `.ael/` contents.

**Tech Stack:** Nix flake, bash, Python 3 (standard library only), unittest, AEL 0.2.0.

**Spec:** `docs/superpowers/specs/2026-12-14-ael-integration-design.md`

## Global Constraints

- `ael` version `0.2.0`; assets `ael-<triple>.tar.gz` from `https://github.com/0xff-ai/ael/releases/download/v0.2.0/`, hashes checked against the release's `SHA256SUMS`:
  - aarch64-darwin `ael-aarch64-apple-darwin.tar.gz` `sha256-KNmJ2R79EyQEIx9KQqtDxjrbUYwk4MbBg2qik9RgBdw=`
  - x86_64-darwin `ael-x86_64-apple-darwin.tar.gz` `sha256-f3/om3kOAVSy93dcsxt121VoypCmOOHTPE2PH90DL2E=`
  - aarch64-linux `ael-aarch64-unknown-linux-gnu.tar.gz` `sha256-Hi5/I9Cg/xZ1Wgq5SZBabt3aEChxuFl3F6nYDS1Y5fA=`
  - x86_64-linux `ael-x86_64-unknown-linux-gnu.tar.gz` `sha256-KX4562CLB2/vwgNPBem0CGHXCmY2COK4dEJ9TNEvbSk=`
- The Linux binaries may need the dynamic loader patched; run `autoPatchelfHook` on Linux (it does nothing to a static binary).
- Every `ael` call from a hook carries `AEL_NO_DAEMON=1` and `AEL_ARCHITECT=1`.
- A hook never breaks the session: on any failure it prints nothing and exits 0.
- "`.ael/` exists" means `<git toplevel>/.ael/kcl.mod` is a file. "HEAD holds `.ael/`" means `git cat-file -e HEAD:.ael/kcl.mod` succeeds. "Tracked" means `git ls-files .ael` prints a line.
- The `.ael/` contents hash covers every file under `.ael/` except `.ael/.gen/`, as `"<relative path>:<sha256>\n"` lines in sorted order, hashed again with sha256.
- No project names and no local paths in any committed file.
- Messages live in each file's `MESSAGES` table, as the codebase already does.
- Plugin version moves to `0.18.0` in `.claude-plugin/plugin.json` and `agentloop/lib/hymme/store.py`.

## Review Focus

- A repository whose `.ael/` spec does not compile: `ael check --json` reports it as an error diagnostic, so the hook blocks with the compile error; the user expects to be told, not silently passed. Pinned in Task 2 (`uncommitted broken spec blocks with the compile error`).
- A Stop hook that fires while the agent is already inside a Stop-hook continuation: AEL's own hook handles `stop_hook_active`; the uncommitted path must not block forever either. Pinned in Task 2 (`uncommitted stop does not block twice in a row`).
- `git add` given several paths where only one is under `.ael/`: the add is still refused. Pinned in Task 3.
- `ael check` run with `--root <dir>` from outside the repository: the record must belong to the repository it ran in, which is the hook's cwd; a run against another root is not counted. Pinned in Task 4 (`test_ael_check_with_another_root_is_not_counted`).
- A `.ael/` file renamed without content change: the contents hash changes (path is part of it), so an earlier record no longer counts. Pinned in Task 4 (`test_ael_check_record_expires_when_ael_changes`, rename case).

---

### Task 1: Ship `ael` in skill-tools

**Files:**
- Modify: `flake.nix` (packages, `tools`, a new `checks.ael-hook`)
- Create: `scripts/ael-hook.test.sh` (version and pin cases only in this task; Task 2 adds the hook cases)
- Modify: `README.md` ("含めているもの" and a new "AEL のバージョン" paragraph next to "TLA+ と Apalache のバージョン")

**Interfaces:**
- Produces: `packages.<system>.ael` (an `ael` executable in `bin/`), `ael` in `skill-tools`, `checks.<system>.ael-hook` running `scripts/ael-hook.test.sh` with `ael`, `python3`, `git`, `bash` on PATH.
- Produces: `aelVersion = "0.2.0"` and `aelAssets = { <nix system> = { triple; hash; }; }` in the flake's `let`.

- [ ] **Step 1: Write the failing tests** in `scripts/ael-hook.test.sh`, in the style of `scripts/git-guard.test.sh` (a `msg` table, `合格`/`不合格` lines, `exit "$fail"`):
  - `skill-tools provides ael at the pinned version`: `ael --version` prints `ael 0.2.0`, where `0.2.0` is read from `aelVersion` in `flake.nix` (not written in the test).
  - `ael derivations evaluate for all four systems`: `flake.nix`'s `aelAssets` names exactly `aarch64-darwin x86_64-darwin aarch64-linux x86_64-linux`, each with a `sha256-` hash.
  - `README ael version matches flake`: README contains `ael` followed by the `aelVersion` value.
- [ ] **Step 2: Run** `bash scripts/ael-hook.test.sh` — Expected: `不合格` lines and exit 1 (no `ael` on PATH, no `aelVersion`).
- [ ] **Step 3: Implement** `ael` as `pkgs.stdenvNoCC.mkDerivation { pname = "ael"; version = aelVersion; src = pkgs.fetchurl { url; hash; }; sourceRoot = "."; nativeBuildInputs = lib.optionals isLinux [ autoPatchelfHook ]; buildInputs = lib.optionals isLinux [ stdenv.cc.cc.lib ]; installPhase = "install -Dm755 ael $out/bin/ael"; }`, add it to `tools` and `packages`, add `checks.ael-hook`, and write the README paragraph (how to bump: asset URL, `SHA256SUMS`, four hashes).
- [ ] **Step 4: Run** `nix build .#ael && ./result/bin/ael --version` — Expected: `ael 0.2.0`. Then `PATH="$(nix build --print-out-paths .#ael)/bin:$PATH" bash scripts/ael-hook.test.sh` — Expected: all `合格`, exit 0.
- [ ] **Step 5: Commit** with `hymme:micro-commit` (`feat(nix): ship ael 0.2.0 in skill-tools`).

### Task 2: Forward AEL's hooks from hymme

**Files:**
- Create: `hooks/ael-hook.sh`, `hooks/ael_hook.py`
- Create: `scripts/fixtures/ael-layers/` with `src/domain/rule.ts`, `src/infra/store.ts`, `.ael/kcl.mod`, `.ael/system.k` (components `domain` owning `src/domain/**` and `infra` owning `src/infra/**`; `domain` forbids `infra` per a `Decision`)
- Modify: `hooks/hooks.json`
- Modify: `scripts/ael-hook.test.sh`

**Interfaces:**
- Produces: `bash hooks/ael-hook.sh <post-tool-use|stop>` reading the Claude Code hook JSON on stdin; prints either nothing or one JSON object; always exits 0.
- Produces: `hooks/ael_hook.py` functions `main(event: str, raw: str) -> int`, `toplevel(cwd: str) -> str | None`, `head_holds_ael(top: str) -> bool`, `own_check(top: str) -> dict | None` (the block object or None).

- [ ] **Step 1: Write the failing tests** in `scripts/ael-hook.test.sh`. Each case copies the fixture into a fresh temp git repository. A stub `ael` (a bash script on a temp PATH) records its arguments and environment to a file and prints a canned output; real-`ael` cases run only when `ael` is on PATH:
  - `no ael on PATH is silent`; `outside a git repository is silent`; `repository without .ael does not run ael` (stub log stays empty); `.ael without kcl.mod is treated as absent`; `subdirectory finds the top-level .ael`.
  - `empty or broken hook input is silent`: stdin `''` and `{` → no output, exit 0.
  - Real `ael`, `.ael/` committed, an `import` of `../infra/store.ts` added to `src/domain/rule.ts`: `committed violation blocks on post-tool-use` and `committed violation blocks on stop` (output has `"decision":"block"` and `arch/forbidden-dep`); `committed clean tree does not block`; `committed output equals the ael hook output` (byte-equal to `AEL_NO_DAEMON=1 AEL_ARCHITECT=1 ael hook claude-code <event>` on the same input); `committed spec edit is not blocked as readonly` (append a comment to `.ael/system.k`, no `model/readonly-spec` in the output).
  - Real `ael`, `.ael/` not committed: `uncommitted violation blocks with rule message and loc` (reason has `arch/forbidden-dep`, the message, and `src/domain/rule.ts:`); `uncommitted violation blocks on stop`; `staged but uncommitted .ael is checked directly`; `repository without commits is checked directly`; `uncommitted broken spec blocks with the compile error`; `uncommitted stop does not block twice in a row` (input with `"stop_hook_active": true` → no output).
  - Stub `ael`: `uncommitted warnings only do not block` (diagnostics with only `warning`); `uncommitted unreadable check output is silent` (prints `not json`, and separately exits 70); `committed ael hook crash exits zero` (stub exits 70); `ael runs without daemon and as architect` (stub log shows both variables `=1`).
  - `hooks.json registers post-tool-use and stop only`: `hooks/hooks.json` has `ael-hook.sh post-tool-use` under PostToolUse with matcher `Write|Edit`, `ael-hook.sh stop` under Stop, and no `ael-hook.sh` under SessionStart.
- [ ] **Step 2: Run** `bash scripts/ael-hook.test.sh` — Expected: the new cases `不合格` (no `hooks/ael-hook.sh`).
- [ ] **Step 3: Implement** `hooks/ael-hook.sh` (resolve its own directory like `hooks/git-guard.sh`, then `exec python3 -I "$here/ael_hook.py" "$1"`) and `hooks/ael_hook.py`: parse stdin (fail → 0); find the toplevel from the payload's `cwd`; return 0 without `ael`, outside git, or without `.ael/kcl.mod`; with HEAD holding `.ael/`, pipe the raw input to `ael hook claude-code <event> --root <top>` and print its stdout as is; otherwise, unless `stop_hook_active` is true, run `ael check --json --root <top>`, return 0 unless the exit is 0 or 1 and the output parses, and print `{"decision":"block","reason":"ael check: <n> error(s).\n- <rule> <file>:<line>: <message>..."}` when any diagnostic has `severity == "error"`. Register both events in `hooks/hooks.json`.
- [ ] **Step 4: Run** `PATH="$(nix build --print-out-paths .#ael)/bin:$PATH" bash scripts/ael-hook.test.sh` — Expected: all `合格`, exit 0. Then `nix flake check` — Expected: exit 0.
- [ ] **Step 5: Commit** with `hymme:micro-commit` (`feat(hooks): run AEL's checks from hymme's hooks`).

### Task 3: Refuse adding an untracked `.ael/`

**Files:**
- Modify: `hooks/git_guard.py` (`check_git`, `MESSAGES`)
- Modify: `hooks/git-guard.sh` (header comment)
- Modify: `scripts/git-guard.test.sh`

**Interfaces:**
- Produces: `MESSAGES["ael_add"]` and a `sub == "add"` branch in `check_git(args)` that calls `block("ael_add")`.

- [ ] **Step 1: Write the failing tests** in `scripts/git-guard.test.sh` (a second temp repo with `.ael/kcl.mod`, `.ael/` written to `.git/info/exclude`):
  - `git add .ael is blocked while untracked` → exit 2.
  - `path and force variants of adding .ael are blocked`: `git add .ael/system.k`, `git add ./.ael`, `git add -f .ael`, `git add src/a.ts .ael` → exit 2.
  - `relative and double-dash adds of .ael are blocked`: from `src/`, `git add ../.ael`; and `git add -- .ael` → exit 2.
  - `git add -A and dot are allowed with untracked .ael`: `git add -A`, `git add .` → exit 0.
  - `git add .ael is allowed while tracked`: after `git add -f .ael && git commit` in the fixture → exit 0.
  - `git add without .ael is not checked`: the first temp repo, `git add .ael` → exit 0.
- [ ] **Step 2: Run** `bash scripts/git-guard.test.sh` — Expected: the blocked cases `不合格` with exit 0.
- [ ] **Step 3: Implement** the branch: when `<top>/.ael/kcl.mod` exists and `git ls-files .ael` is empty, any non-option argument (all arguments after `--`) whose path, joined to the cwd and made relative to the toplevel, is `.ael` or starts with `.ael/` blocks with `ael_add`. The message says `.ael/` is kept out of git by `.git/info/exclude`, and only when the user asked to commit it, remove that line first.
- [ ] **Step 4: Run** `bash scripts/git-guard.test.sh` — Expected: all `合格`, exit 0.
- [ ] **Step 5: Commit** with `hymme:micro-commit` (`feat(hooks): refuse to add an untracked .ael`).

### Task 4: Record `ael check` and gate integration on it

**Files:**
- Modify: `agentloop/lib/hymme/checks.py` (new `ael_hash`, next to `proof_hash`)
- Modify: `agentloop/lib/hymme/hook.py` (`post_tool`)
- Modify: `agentloop/lib/hymme/checks.py` (`MESSAGES["ael_not_checked"]`, `integration`)
- Modify: `agentloop/lib/tests/test_hymme.py` (new `AelTest(IntegrationTest)`)

**Interfaces:**
- Produces: `checks.ael_hash(root: Path) -> str | None` (None without `.ael/kcl.mod`).
- Produces: run records `{"name": "ael", "entry": "ael", "exit": int, "strict": bool, "change": str, "ael": str | None}`.
- Consumes: `ctx.change()`, `store.append`, `ctx.recs("run", entry="ael", change=...)`.

- [ ] **Step 1: Write the failing tests** in `AelTest`, whose `setUp` writes `.ael/kcl.mod` and `.ael/system.k` (untracked) and calls `self.review()` so only the AEL condition is left:
  - `test_ael_check_run_is_recorded`: `self.ran("ael check --strict --yes")` → one `run` record with `entry == "ael"`, `exit == 0`, `strict is True`, `change == Ctx(...).change()`, `ael == checks.ael_hash(self.root)`.
  - `test_ael_check_after_cd_is_recorded`: `cd . && ael check --strict --yes` → recorded with `exit == 0`.
  - `test_ael_check_with_other_commands_is_not_a_pass`: `ael check --strict | tail -3` and `ael check --strict; true` → records with `exit != 0`, and `self.bash(self.pr)[0] == 2`.
  - `test_ael_check_inside_script_is_not_recorded`: `bash check.sh` → no `entry == "ael"` record.
  - `test_ael_check_with_another_root_is_not_counted`: `ael check --strict --root /elsewhere` → the PR is still stopped.
  - `test_integration_requires_ael_check_record`: no record → exit 2 and `ael check --strict` in stderr.
  - `test_integration_passes_with_ael_check_record`: after `self.ran("ael check --strict --yes")` → exit 0.
  - `test_integration_counts_strict_check_without_yes`: `ael check --strict` → exit 0.
  - `test_integration_rejects_failed_ael_check`: `self.ran("ael check --strict --yes", code=1)` → exit 2.
  - `test_integration_ignores_ael_check_without_strict`: `ael check --yes` → exit 2.
  - `test_integration_rejects_ael_check_on_changed_diff`: record, then change `src/rules.py` and commit → exit 2.
  - `test_ael_check_record_survives_a_rebase`: record, then move the branch onto a new commit on `main` that touches another file (patch-id unchanged) → exit 0.
  - `test_ael_check_record_expires_when_ael_changes`: record, then edit `.ael/system.k` → exit 2; record again, then rename `.ael/system.k` to `.ael/arch.k` → exit 2.
  - `test_ael_check_record_ignores_generated_files`: record, then write `.ael/.gen/x.k` → exit 0.
  - `test_ael_check_record_without_merge_base`: on an orphan branch, no record → exit 2; record → exit 0.
  - `test_integration_requires_ael_check_for_untracked_ael`: `.ael/` untracked (the setUp state) → exit 2 without a record.
  - `test_integration_without_ael_is_unchanged`: remove `.ael/` → exit 0 with only the review.
  - `test_integration_ignores_ael_without_kcl_mod`: `.ael/system.k` only → exit 0.
  - `test_ael_rule_removal_is_not_counted_as_weakening`: `checks.weakened("-    forbids = [ref.component(\"infra\")]\n")` → `[]`.
- [ ] **Step 2: Run** `python3 -m unittest discover -s agentloop/lib/tests -k Ael` — Expected: failures (no `ael_hash`, no record, no gate).
- [ ] **Step 3: Implement** `checks.ael_hash`, the record in `hook.post_tool` (for each `ael` command whose first argument is `check`: `strict = "--strict" in args`; a pass only when the command line has no verb other than `cd` and `ael` and no `--root`; otherwise record `exit = code or 1`), and the gate in `checks.integration` placed before the `ledgers.managed(root)` early return, so it holds in every repository: with `ael_hash(root)` not None, require a record with `exit == 0`, `strict`, `change == ctx.change()`, `ael == ael_hash(root)`; otherwise append `msg("ael_not_checked")`. The check is not in `EXEMPTABLE`.
- [ ] **Step 4: Run** `python3 -m unittest discover -s agentloop/lib/tests` — Expected: OK. Then `nix flake check` — Expected: exit 0.
- [ ] **Step 5: Commit** with `hymme:micro-commit` (`feat(hymme): require a passing ael check before a change leaves`).

### Task 5: The `ael-flow` skill, the map and the review lens

**Files:**
- Create: `skills/ael-flow/SKILL.md`
- Modify: `skills/using-hymme/SKILL.md` (設計中, spec 承認後, 実行, 完了前, レビュー)
- Modify: `skills/diff-review/references/design.md` (a section on changes that loosen `.ael/`)
- Modify: `scripts/check-doc-refs.test.sh`
- Modify: `README.md` (skill list)

**Interfaces:**
- Produces: skill `hymme:ael-flow` with three sections `ふだんの編集`, `既存のリポジトリに入れる`, `不変条件を結び付ける`, and a section on `.git/info/exclude`.

- [ ] **Step 1: Write the failing tests** in `scripts/check-doc-refs.test.sh`:
  - `ael-flow is referenced and its links resolve`: `skills/using-hymme/SKILL.md` contains `hymme:ael-flow`; `python3 scripts/check-doc-refs.py .` exits 0 (the existing case).
  - `ael-flow covers its scenes and the exclude rule`: `skills/ael-flow/SKILL.md` contains `ふだんの編集`, `既存のリポジトリに入れる`, `不変条件を結び付ける`, `.git/info/exclude`, `ael contract`, `ael check --yes`, `ael scan --path`.
  - `using-hymme names ael in each stage`: each of the lines starting `- **設計中**`, `- **spec 承認後`, `- **実行**`, `- **完了前**`, `- **レビュー**` contains `ael`.
  - `diff-review lists the ael weakening changes`: `skills/diff-review/references/design.md` contains `forbids`, `Invariant`, `verified_by`, `Decision`, `waiver`, `ael lock`, `kcl.mod`.
- [ ] **Step 2: Run** `bash scripts/check-doc-refs.test.sh` — Expected: the new cases `不合格`.
- [ ] **Step 3: Write** the skill and the edits from sections 3, 4 and 6 of the spec. The skill points to `ael doc <topic>` for syntax instead of copying it, and says the `forbids` come only from written intent, safety and security invariants are copied with `category` decided by the agent, and bindings come from `ael scan --path <file> --anchors`. Prose goes through the `yomiyasu` skill.
- [ ] **Step 4: Run** `bash scripts/check-doc-refs.test.sh` and `bash scripts/check-reviewer-checklist.test.sh` — Expected: exit 0.
- [ ] **Step 5: Commit** with `hymme:micro-commit` (`feat(skills): add ael-flow and place AEL in the workflow map`).

### Task 6: Version, real session, and the surface definition

**Files:**
- Modify: `.claude-plugin/plugin.json`, `agentloop/lib/hymme/store.py` (`0.18.0`)
- Modify: `scripts/real-session.sh` (an AEL scenario after the existing one)
- Modify: `tasks/surface.md` (the AEL operation and its observable result)

- [ ] **Step 1: Extend** `scripts/real-session.sh`: copy `scripts/fixtures/ael-layers` into a temp repository, add about 150 generated `.ts` files under `src/domain/`, commit with `.ael/`; ask the session (haiku) to add `import { store } from "../infra/store.ts";` at the top of `src/domain/rule.ts` with the Edit tool and report; expect `arch/forbidden-dep` in the output (`real-surface: layer violation is blocked in a real session`). Repeat in a copy without `.ael/` and expect no `ael check` text (`real-surface: repository without .ael is untouched`). Time one `bash hooks/ael-hook.sh post-tool-use` run on the 150-file repository and print it; more than 3 seconds fails (`real-surface: hook latency is reported`). Keep the evidence in `tasks/evidence/real-session.log`.
- [ ] **Step 2: Run** `bash scripts/real-session.sh` with `skill-tools` from this tree on PATH — Expected: three `合格` lines, exit 0.
- [ ] **Step 3: Bump** the version and update `tasks/surface.md`.
- [ ] **Step 4: Run** `nix flake check` and `python3 -m unittest discover -s agentloop/lib/tests` — Expected: exit 0 and OK.
- [ ] **Step 5: Commit** with `hymme:micro-commit` (`chore: bump to 0.18.0` and `test(surface): watch AEL stop a layer violation in a real session`).
