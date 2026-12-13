"""Tests for the hymme core: every check has a case it lets through and a case it stops."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hymme import chart, checks, cli, hook, ledgers, store  # noqa: E402
from hymme.cmdparse import Gate  # noqa: E402

CLAIMS = """# 確認の一覧

## 実証する項目

| 要件 | 示すこと | 示さないこと | 破れたときの害 |
|---|---|---|---|
| 上限を超えて数えない | どの順で操作しても数は上限以下 | 上限の値そのものが妥当か | 在庫が実数より多く見える |

## 有限にした範囲

- 上限は 3 までで確かめる

## 扱わない領域

- 無し: 状態は数1つだけ

## 置いた仮定

- 無し: 操作の順序にも外の仕組みにも前提を置かない
"""

EXTRACT = """# 抽出台帳

## 台帳

- [x] S-001 a
- [x] S-002 b

## 閉じる前のチェック

- [x] 全 ID が [x]
      - 空・未設定: 該当なし: 入力が無い
"""


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class Repo(unittest.TestCase):
    """A scratch git repository with a main branch and a work branch, and a signing key in a scratch dir."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.root = base / "repo"
        self.root.mkdir()
        self.data = base / "data"
        self.env = {"CLAUDE_PLUGIN_DATA": str(self.data), "GIT_CONFIG_GLOBAL": "/dev/null"}
        self._old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        sh(self.root, "git", "init", "-q", "-b", "main")
        sh(self.root, "git", "config", "user.email", "t@example.com")
        sh(self.root, "git", "config", "user.name", "t")
        self.write("src/rules.py", "def allow(n):\n    return n < 3\n")
        self.commit("feat: base")
        sh(self.root, "git", "checkout", "-q", "-b", "work")
        self.key = store.load_key(create=True)
        self._cwd = os.getcwd()
        os.chdir(self.root)

    def tearDown(self):
        os.chdir(self._cwd)
        for k, v in self._old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.tmp.cleanup()

    def write(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def commit(self, message):
        sh(self.root, "git", "add", "-A", "--", "src", "tests") if (self.root / "tests").exists() else sh(
            self.root, "git", "add", "-A", "--", "src"
        )
        sh(self.root, "git", "commit", "-q", "-m", message)

    def fire(self, event, **payload):
        """Run one hook event; returns (exit code, stderr, stdout)."""
        data = {"hook_event_name": event, "cwd": str(self.root), **payload}
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hook.main(io.StringIO(json.dumps(data)))
        return code, err.getvalue(), out.getvalue()

    def bash(self, command, event="PreToolUse", **more):
        return self.fire(event, tool_name="Bash", tool_input={"command": command}, **more)

    def ran(self, command, code=0, output=""):
        if code:
            return self.bash(command, "PostToolUseFailure", error=f"Exit code {code}\n{output}")
        return self.bash(command, "PostToolUse", tool_response={"stdout": output, "stderr": ""})

    def approve(self, code):
        return self.fire("UserPromptSubmit", prompt=f"承認 {code}")

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def request_and_approve(self, *argv):
        code, text = self.cli(*argv)
        self.assertEqual(code, 0, text)
        self.approve(text.split("承認コード: ")[1].split()[0])


class StoreTest(Repo):
    def test_signed_record_is_read_and_forged_line_is_not(self):
        store.append("run", {"name": "A", "exit": 0}, self.root, self.key)
        with open(store.root(self.root) / "log.jsonl", "a") as f:
            f.write(json.dumps({"kind": "run", "name": "B", "exit": 0, "sig": "00"}) + "\n")
            f.write("not json\n")
        names = [r["name"] for r in store.records(self.root, self.key, kind="run")]
        self.assertEqual(names, ["A"])

    def test_edited_record_fails_verification(self):
        store.append("run", {"name": "A", "exit": 1}, self.root, self.key)
        log = store.root(self.root) / "log.jsonl"
        log.write_text(log.read_text().replace('"exit": 1', '"exit": 0'))
        self.assertEqual(store.records(self.root, self.key, kind="run"), [])

    def test_change_id_survives_a_rebase_and_changes_with_the_code(self):
        self.write("src/rules.py", "def allow(n):\n    return n < 4\n")
        self.commit("fix: limit")
        before = store.change_id(self.root)
        sh(self.root, "git", "checkout", "-q", "main")
        self.write("src/other.py", "x = 1\n")
        self.commit("feat: other")
        sh(self.root, "git", "checkout", "-q", "work")
        subprocess.run(["git", "rebase", "-q", "main"], cwd=self.root, check=True, capture_output=True)
        self.assertEqual(store.change_id(self.root), before)
        self.write("src/rules.py", "def allow(n):\n    return n < 5\n")
        self.commit("fix: limit again")
        self.assertNotEqual(store.change_id(self.root), before)

    def test_records_are_shared_with_a_second_worktree(self):
        store.append("run", {"name": "A", "exit": 0}, self.root, self.key)
        other = self.root.parent / "wt"
        sh(self.root, "git", "worktree", "add", "-q", str(other), "-b", "side")
        self.assertEqual(len(store.records(other, self.key, kind="run")), 1)

    def test_outside_a_repository(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(store.NoRepo):
                store.root(d)
            self.assertEqual(store.records(d, self.key), [])

    def test_no_key_outside_a_hook(self):
        os.environ.pop("CLAUDE_PLUGIN_DATA")
        self.assertIsNone(store.load_key(create=True))


class LedgerTest(unittest.TestCase):
    def test_claims_list_that_can_be_shown(self):
        self.assertEqual(ledgers.claims_problems(CLAIMS), [])

    def test_claims_list_with_an_empty_cell_a_missing_section_and_a_method_word(self):
        bad = (
            CLAIMS.replace("在庫が実数より多く見える", "")
            .replace("- 上限は 3 までで確かめる", "")
            .replace("数は上限以下", "TLC で Inv を検査")
        )
        problems = "\n".join(ledgers.claims_problems(bad))
        self.assertIn("破れたときの害", problems)
        self.assertIn("有限にした範囲", problems)
        self.assertIn("手法の用語", problems)
        self.assertEqual(
            ledgers.claims_problems(CLAIMS.replace("数は上限以下", "clean な inventory の数は上限以下")), []
        )
        self.assertEqual(ledgers.claims_problems(CLAIMS.replace("数は上限以下", "数 n は n < 4 を保つ")), [])
        self.assertTrue(ledgers.claims_problems(CLAIMS.replace("数は上限以下", "<検証が示すこと>")))

    def test_claims_list_needs_the_assumptions_it_rests_on(self):
        self.assertIn("置いた仮定", "\n".join(ledgers.claims_problems(CLAIMS.split("## 置いた仮定")[0])))

    def test_a_spec_that_assumes_fairness_needs_the_assumption_in_the_list(self):
        fair = "Spec == Init /\\ [][Next]_vars /\\ WF_vars(Next)\n"
        self.assertIn("公平性", "\n".join(ledgers.claims_problems(CLAIMS, fair)))
        self.assertIn("公平性", "\n".join(ledgers.claims_problems(CLAIMS, fair.replace("WF_", "SF_"))))
        said = CLAIMS.replace(
            "- 無し: 操作の順序にも外の仕組みにも前提を置かない", "- 公平性: 実行できる操作は、いつかは実行される"
        )
        self.assertEqual(ledgers.claims_problems(said, fair), [])
        # the word elsewhere in the list is not the assumption being stated
        self.assertTrue(ledgers.claims_problems(CLAIMS.replace("上限は 3 まで", "公平性のため上限は 3 まで"), fair))

    def test_a_fairness_line_left_from_the_template_or_denying_it_states_nothing(self):
        fair = "Spec == Init /\\ WF_vars(Next)\n"
        none = "- 無し: 操作の順序にも外の仕組みにも前提を置かない"
        for line in ("- <示すなら「公平性: …」と、実物でそう言える根拠>", "- 無し: 公平性は置かない", "- 公平性: 無し"):
            self.assertIn("公平性", "\n".join(ledgers.claims_problems(CLAIMS.replace(none, none + "\n" + line), fair)))

    def test_fairness_in_a_comment_of_the_spec_assumes_nothing(self):
        for spec in (
            "\\* WF_vars(Next) を外した\nSpec == Init\n",
            "(* SF_vars(Next)\n を外した *)\nSpec == Init\n",
            "",
        ):
            self.assertEqual(ledgers.claims_problems(CLAIMS, spec), [])

    def test_claims_list_without_a_table_or_a_column(self):
        self.assertEqual(len(ledgers.claims_problems("# x\n")), 1)
        self.assertIn("示さないこと", "\n".join(ledgers.claims_problems(CLAIMS.replace("| 示さないこと ", ""))))

    def test_extract_ledger_closed_and_open(self):
        self.assertEqual(ledgers.extract_problems(EXTRACT), [])
        self.assertTrue(ledgers.extract_problems(EXTRACT.replace("- [x] S-002", "- [ ] S-002")))
        self.assertTrue(ledgers.extract_problems(EXTRACT.replace("S-002", "S-003")))
        self.assertTrue(ledgers.extract_problems(EXTRACT.replace("- [x] 全 ID", "- [ ] 全 ID")))
        self.assertTrue(ledgers.extract_problems(EXTRACT.replace("該当なし: 入力が無い", "")))
        self.assertTrue(ledgers.extract_problems(EXTRACT.split("## 閉じる前")[0]))
        self.assertTrue(ledgers.extract_problems("## 台帳\n\n## 閉じる前のチェック\n- [x] a\n"))

    def test_a_field_value_written_as_code_loses_its_backticks(self):
        f = ledgers.fields("- テストのコマンド: `sh tests/unit.sh`\n- 症状: `a` と `b`\n- 空: \n")
        self.assertEqual(f["テストのコマンド"], "sh tests/unit.sh")
        self.assertEqual(f["症状"], "`a` と `b`")
        self.assertEqual(f["空"], "")

    def test_the_log_spec_line_is_read_plain_bulleted_or_as_code(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = Path(d) / "tasks" / "verifiability" / "Cart.md"
            ledger.parent.mkdir(parents=True)
            for line in ("実ログの spec: CartAtomic", "- 実ログの spec: CartAtomic", "実ログの spec: `CartAtomic`"):
                ledger.write_text(f"# x\n\n{line}\n")
                self.assertEqual(ledgers.log_spec(d, "Cart"), "CartAtomic", line)
            ledger.write_text("# x\n")
            self.assertEqual(ledgers.log_spec(d, "Cart"), "Cart")
            self.assertEqual(ledgers.log_spec(d, "Other"), "Other")

    def test_stage_of_command_and_path(self):
        decl = {
            "commands": [("unit", "pytest tests/unit"), ("e2e", "pytest tests/e2e")],
            "paths": [("unit", "tests/unit/*")],
            "none": None,
        }
        self.assertEqual(ledgers.stage_of_command(decl, "pytest tests/e2e -x"), "e2e")
        self.assertIsNone(ledgers.stage_of_command(decl, "ls"))
        self.assertEqual(ledgers.stage_of_path(decl, "tests/unit/test_a.py"), "unit")
        self.assertIsNone(ledgers.stage_of_path(decl, "src/a.py"))


class ChartTest(unittest.TestCase):
    def test_invariant_names_and_removal(self):
        cfg = "CONSTANT N = 3\nINIT Init\nNEXT Next\nINVARIANT A B\nINVARIANT C\nPROPERTY Live\n"
        self.assertEqual(chart.invariants(cfg), ["A", "B", "C"])
        self.assertEqual(chart.invariants(chart.without(cfg, "B")), ["A", "C"])
        self.assertEqual(chart.invariants(chart.without(chart.without(cfg, "C"), "A")), ["B"])
        self.assertNotIn("INVARIANT", chart.without("INIT Init\nINVARIANT A\n", "A"))

    def test_trace_and_mermaid(self):
        out = "Error: Invariant Inv is violated.\nState 1: <Initial predicate>\nc = 0\n\nState 2: <Inc line 5, col 9>\nc = 1\n\n"
        steps = chart.trace(out)
        self.assertEqual(steps, [(None, "0"), ("Inc", "1")])
        nodes, edges = chart.read_dot(
            '1 [label="c = 0",style = filled]\n2 [label="c = 1"];\n1 -> 2 [label="Inc",color="black"];\n2 -> 2 [label="Stay"];\n'
        )
        text = chart.mermaid(nodes, edges, {"Inv": steps})
        self.assertIn("s0 --> s1: Inc", text)
        self.assertNotIn("Stay", text)
        self.assertIn("class s1 breaks", text)
        self.assertIn("検査されなかった規則: 1", chart.report("X", "h", [], {"Inv": steps}, ["Other"], nodes, edges))

    def test_state_label_with_several_variables(self):
        self.assertEqual(chart.state_label(["/\\ a = 1", "/\\ b = 2"]), "a=1, b=2")

    def test_missing_spec(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(chart.main(d, "Nope"), 2)


class ParseTest(unittest.TestCase):
    def entries(self, command):
        gate = Gate()
        gate.parse(command, "/r", {})
        return gate.entries()

    def test_entry_behind_cd_and_direct_checker(self):
        self.assertEqual(
            self.entries("cd tasks/loopeng && agentloop-middle SPEC=Cart"), [("/r", "Cart", "agentloop-middle")]
        )
        self.assertEqual(self.entries("cd tasks/loopeng && tlc -deadlock Cart.tla"), [("/r", "Cart", "direct")])
        self.assertEqual(self.entries("java -cp x.jar tlc2.TLC tasks/loopeng/Cart"), [("/r", "Cart", "direct")])
        self.assertEqual(self.entries("make -f M agentloop-inner SPEC=Cart"), [("/r", "Cart", "agentloop-inner")])
        self.assertEqual(self.entries("grep -n 'agentloop-middle SPEC=Cart' README.md"), [])


class ClaimsGateTest(Repo):
    def setUp(self):
        super().setUp()
        self.write("tasks/loopeng/Cart.extract.md", EXTRACT)
        self.entry = "cd tasks/loopeng && agentloop-middle SPEC=Cart"

    def test_stops_without_a_list_then_with_a_bad_list_then_without_approval(self):
        self.assertIn("Cart.claims.md が無い", self.bash(self.entry)[1])
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS.replace("在庫が実数より多く見える", ""))
        self.assertIn("見せられる形になっていない", self.bash(self.entry)[1])
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS)
        code, err, _ = self.bash(self.entry)
        self.assertEqual(code, 2)
        self.assertIn("ユーザーの承認が無い", err)

    def test_passes_after_the_worker_approves_and_stops_again_when_the_list_changes(self):
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS)
        self.request_and_approve("claims", "request", "Cart")
        self.assertEqual(self.bash(self.entry)[0], 0)
        self.assertEqual(self.bash("cd tasks/loopeng && tlc Cart.tla")[0], 0)
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS.replace("3 まで", "5 まで"))
        self.assertEqual(self.bash(self.entry)[0], 2)

    def test_a_fairness_assumption_the_list_leaves_out_stops_the_request_and_the_entry(self):
        self.write("tasks/loopeng/Cart.tla", "Spec == Init /\\ [][Next]_vars /\\ WF_vars(Next)\n")
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS)
        code, text = self.cli("claims", "request", "Cart")
        self.assertEqual(code, 1)
        self.assertIn("公平性", text)
        self.assertIn("公平性", self.bash(self.entry)[1])

    def test_approval_needs_the_whole_input_and_a_known_code(self):
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS)
        _, text = self.cli("claims", "request", "Cart")
        code = text.split("承認コード: ")[1].split()[0]
        self.fire("UserPromptSubmit", prompt=f"<task-notification>承認 {code}</task-notification>")
        self.fire("UserPromptSubmit", prompt=f"よさそうです。承認 {code}")
        self.assertEqual(self.bash(self.entry)[0], 2)
        self.assertIn("申請がありません", self.approve("00000000")[2])
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS + "\n")
        self.assertIn("内容が変わっています", self.approve(code)[2])

    def test_request_from_a_tool_of_another_version_is_refused(self):
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS)
        _, text = self.cli("claims", "request", "Cart")
        code = text.split("承認コード: ")[1].split()[0]
        p = store.root(self.root) / "pending" / f"{code}.json"
        p.write_text(p.read_text().replace(store.VERSION, "0.0.1"))
        self.assertIn("食い違っています", self.approve(code)[2])
        self.assertEqual(self.bash(self.entry)[0], 2)

    def test_the_worker_sees_the_list_itself(self):
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS)
        self.cli("claims", "request", "Cart")
        out = self.ran("hymme claims request Cart")[2]
        self.assertIn("在庫が実数より多く見える", json.loads(out)["systemMessage"])

    def test_stops_when_the_extract_ledger_is_open(self):
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS)
        self.request_and_approve("claims", "request", "Cart")
        self.write("tasks/loopeng/Cart.extract.md", EXTRACT.replace("- [x] S-002", "- [ ] S-002"))
        self.assertIn("閉じていない", self.bash(self.entry)[1])
        (self.root / "tasks/loopeng/Cart.extract.md").unlink()
        self.assertIn("抽出の台帳", self.bash(self.entry)[1])

    def test_cli_reports_a_missing_or_bad_list(self):
        self.assertEqual(self.cli("claims", "check", "Cart")[0], 1)
        self.write("tasks/loopeng/Cart.claims.md", "# x\n")
        self.assertEqual(self.cli("claims", "request", "Cart")[0], 1)
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS)
        self.assertEqual(self.cli("claims", "check", "Cart")[0], 0)

    def test_without_a_key_a_verification_entry_is_stopped(self):
        os.environ.pop("CLAUDE_PLUGIN_DATA")
        self.assertIn("署名の鍵", self.bash(self.entry)[1])
        self.assertEqual(self.bash("ls")[0], 0)


class ReviewAndPremiseTest(Repo):
    def setUp(self):
        super().setUp()
        self.write("tasks/loopeng/Cart.extract.md", EXTRACT)
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS)
        self.request_and_approve("claims", "request", "Cart")
        self.entry = "cd tasks/loopeng && agentloop-middle SPEC=Cart"

    def reviewer(self, text, agent="hymme:verification-reviewer"):
        return self.fire("SubagentStop", agent_type=agent, last_assistant_message=text)

    def test_verifiability_review_is_a_record_tied_to_the_ledger_and_the_code(self):
        self.write("tasks/verifiability/Cart.md", "## 対象\n\n- src/rules.py::allow\n")
        self.assertIn("reviewer の合格", self.bash(self.entry)[1])
        self.reviewer("見ました。\n判定: 不合格 対象=verifiability 名前=Cart")
        self.assertEqual(self.bash(self.entry)[0], 2)
        self.reviewer("判定: 合格 対象=verifiability 名前=Cart", agent="general-purpose")
        self.assertEqual(self.bash(self.entry)[0], 2)
        self.reviewer("問題ありません。\n判定: 合格 対象=verifiability 名前=Cart\n")
        self.assertEqual(self.bash(self.entry)[0], 0)
        self.write("src/rules.py", "def allow(n):\n    return n < 4\n")
        self.assertEqual(self.bash(self.entry)[0], 2)

    def test_third_run_after_two_failures_on_one_rule_needs_the_premise(self):
        tla = self.write("tasks/loopeng/Cart.tla", "v1")
        self.ran(self.entry, 12, "Error: Invariant Cap is violated.")
        self.assertEqual(self.bash(self.entry)[0], 0)
        tla.write_text("v2")
        self.ran(self.entry, 12, "Error: Invariant Cap is violated.")
        code, err, _ = self.bash(self.entry)
        self.assertEqual(code, 2)
        self.assertIn("Cap", err)
        time.sleep(0.01)
        self.write(
            "tasks/loopeng/Cart.premise.md",
            "- 前提: 上限は加算の前に見ている\n- 観測: 加算の直前の値を記録した\n- 結果: 加算の後に見ていた\n",
        )
        self.assertEqual(self.bash(self.entry)[0], 0)

    def test_the_expected_failure_of_a_broken_build_is_not_counted_toward_the_premise(self):
        tla = self.write("tasks/loopeng/Cart.tla", "v1")
        self.ran_broken()
        tla.write_text("v2")
        self.ran_broken()
        self.assertNotIn("前提の確認ゲート", self.bash(self.entry)[1])

    def ran_broken(self):
        self.ran(
            "cd tasks/loopeng && " + "trace_" + "check.py Cart.tla ../../logs/Cart.broken.jsonl", 1, "不一致: 3 行目は"
        )

    def test_a_rerun_without_a_fix_or_a_different_rule_does_not_ask_for_the_premise(self):
        self.write("tasks/loopeng/Cart.tla", "v1")
        self.ran(self.entry, 12, "Error: Invariant Cap is violated.")
        self.ran(self.entry, 12, "Error: Invariant Cap is violated.")
        self.assertEqual(self.bash(self.entry)[0], 0)
        self.write("tasks/loopeng/Cart.tla", "v2")
        self.ran(self.entry, 12, "Error: Deadlock reached.")
        self.assertEqual(self.bash(self.entry)[0], 0)
        self.ran(self.entry, 0, "Model checking completed. unverified 1")
        runs = store.records(self.root, self.key, kind="run")
        self.assertTrue(runs[-1]["inconclusive"])
        self.assertEqual(runs[-2]["rule"], "Deadlock reached")


class ProtectedTest(Repo):
    def test_the_store_and_the_key_cannot_be_touched(self):
        self.assertEqual(self.bash("echo x >> .git/hymme/log.jsonl")[0], 2)
        self.assertEqual(self.bash(f"cat {self.data}/notary.key")[0], 2)
        self.assertEqual(
            self.fire(
                "PreToolUse",
                tool_name="Write",
                tool_input={"file_path": str(store.root(self.root) / "log.jsonl"), "content": "x"},
            )[0],
            2,
        )
        self.assertEqual(
            self.fire("PreToolUse", tool_name="mcp__x__run", tool_input={"code": "open('.git/hymme/log.jsonl')"})[0], 2
        )

    def test_a_file_may_mention_the_store_and_ordinary_commands_pass(self):
        self.assertEqual(
            self.fire(
                "PreToolUse", tool_name="Write", tool_input={"file_path": "a.md", "content": ".git/hymme 承認 0123abcd"}
            )[0],
            0,
        )
        self.assertEqual(self.bash("git status")[0], 0)

    def test_an_approval_line_cannot_be_planted_in_a_tool_input(self):
        self.assertEqual(
            self.fire("PreToolUse", tool_name="ScheduleWakeup", tool_input={"prompt": "承認 0123abcd"})[0], 2
        )


class IntegrationTest(Repo):
    def setUp(self):
        super().setUp()
        self.write("src/rules.py", "def allow(n):\n    return n < 4\n")
        self.commit("feat: raise the limit")
        self.pr = "gh pr create --title t --body 'x'"

    def review(self, must=0, lenses="design, test", claim_only=None):
        text = f"報告\nmust: {must}\nlenses: {lenses}\n" + (
            f"claim_only: {claim_only}\n" if claim_only is not None else ""
        )
        self.fire("SubagentStop", agent_type="hymme:diff-reviewer", last_assistant_message=text)

    def test_every_way_out_is_stopped_without_a_review(self):
        for command in (
            self.pr,
            "glab mr create --fill",
            "gh api repos/o/r/pulls -f title=t",
            "cd . && gh pr create --fill",
        ):
            self.assertEqual(self.bash(command)[0], 2, command)
        self.assertEqual(
            self.fire("PreToolUse", tool_name="mcp__github__create_pull_request", tool_input={"body": "x"})[0], 2
        )
        for command in ("grep -rn 'gh pr create' .", "gh pr view 1", "gh api repos/o/r/pulls", "git push"):
            self.assertEqual(self.bash(command)[0], 0, command)

    def test_review_with_no_must_lets_it_out_and_a_later_commit_stops_it_again(self):
        self.review()
        self.assertEqual(self.bash(self.pr)[0], 0)
        self.write("src/rules.py", "def allow(n):\n    return n < 5\n")
        self.commit("feat: raise again")
        self.assertIn("diff-review の記録が無い", self.bash(self.pr)[1])

    def test_must_or_unproven_claims_stop_it_per_lens_set(self):
        self.review(must=2)
        self.assertIn("must 指摘が 2 件", self.bash(self.pr)[1])
        self.review(must=0)
        self.review(must=0, lenses="conformance", claim_only=1)
        self.assertIn("主張のみ", self.bash(self.pr)[1])
        self.review(must=0, lenses="conformance", claim_only=0)
        self.assertEqual(self.bash(self.pr)[0], 0)

    def test_a_reviewer_without_the_verdict_lines_records_nothing(self):
        self.fire("SubagentStop", agent_type="hymme:diff-reviewer", last_assistant_message="問題ありません")
        self.assertEqual(self.bash(self.pr)[0], 2)

    def test_push_after_the_pr_and_local_merge_are_checked_too(self):
        self.review()
        self.ran(self.pr)
        self.assertEqual(self.bash("git push")[0], 0)
        self.write("src/rules.py", "def allow(n):\n    return n < 6\n")
        self.commit("feat: more")
        self.assertEqual(self.bash("git push")[0], 2)
        sh(self.root, "git", "checkout", "-q", "main")
        self.assertEqual(self.bash("git merge work")[0], 2)
        self.assertEqual(self.bash("git merge --abort")[0], 0)
        sh(self.root, "git", "checkout", "-q", "work")
        self.review()
        sh(self.root, "git", "checkout", "-q", "main")
        self.assertEqual(self.bash("git merge --no-ff work")[1], "")
        self.assertEqual(self.bash("git merge -m 'take the work' --no-ff work")[1], "")
        sh(self.root, "git", "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual(self.bash("git merge origin/main")[1], "")
        self.assertEqual(hook.merged_ref(["-s", "ours", "--no-ff"]), "HEAD")

    def test_a_remote_default_branch_is_found_without_origin_head(self):
        sh(self.root, "git", "checkout", "-q", "main")
        sh(self.root, "git", "update-ref", "refs/remotes/origin/main", "HEAD")
        self.write("src/rules.py", "def allow(n):\n    return n < 2\n")
        self.commit("feat: straight onto main")
        self.assertIn("diff-review の記録が無い", self.bash("git push origin main")[1])

    def test_commits_made_on_the_default_branch_cannot_be_pushed_without_a_review(self):
        sh(self.root, "git", "checkout", "-q", "main")
        sh(self.root, "git", "update-ref", "refs/remotes/origin/main", "HEAD")
        sh(self.root, "git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.assertEqual(self.bash("git push origin main")[0], 0)
        self.write("src/rules.py", "def allow(n):\n    return n < 2\n")
        self.commit("feat: straight onto main")
        self.assertIn("diff-review の記録が無い", self.bash("git push origin main")[1])
        self.review()
        self.assertEqual(self.bash("git push origin main")[1], "")

    def test_fix_commit_needs_an_escape_record(self):
        self.write("src/rules.py", "def allow(n):\n    return n < 3\n")
        self.commit("fix(rules): restore the limit")
        self.review()
        self.assertIn("fix 型のコミット", self.bash(self.pr)[1])
        self.request_and_approve(
            "exception", "request", "fix_without_escape", "--until", "2099-01-01", "--reason", "typo"
        )
        self.assertEqual(self.bash(self.pr)[0], 0)

    def test_weakened_checks_need_the_worker(self):
        self.write("tests/test_rules.py", "import pytest\n\n@pytest.mark.skip\ndef test_a():\n    pass\n")
        self.commit("test: skip")
        self.review()
        self.assertIn("検査を弱める", self.bash(self.pr)[1])
        self.assertEqual(checks.weakened("-    assert a == 1\n+    pass\n"), ["アサーションを足した数より多く消した"])
        self.assertEqual(checks.weakened("-    assert a == 1\n+    assert a == 2\n"), [])

    def test_exception_rules(self):
        self.assertEqual(self.cli("exception", "request", "claims", "--until", "2099-01-01", "--reason", "x")[0], 1)
        self.assertEqual(self.cli("exception", "request", "review", "--until", "2001-01-01", "--reason", "x")[0], 1)
        self.assertEqual(self.cli("exception", "request", "review", "--until", "soon", "--reason", "x")[0], 1)
        self.request_and_approve("exception", "request", "review", "--until", "2099-01-01", "--reason", "docs only")
        rec = store.records(self.root, self.key, kind="exception")[-1]
        self.assertLess(rec["until"], "2099-01-01")
        self.assertEqual(self.bash(self.pr)[0], 0)

    def test_outside_a_repository_and_without_a_key(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIn(
                "git リポジトリ", self.fire("PreToolUse", tool_name="Bash", tool_input={"command": self.pr}, cwd=d)[1]
            )
        os.environ.pop("CLAUDE_PLUGIN_DATA")
        self.assertIn("署名の鍵", self.bash(self.pr)[1])


class AelTest(Repo):
    """A repository with an untracked .ael/: the change also needs a passing `ael check --strict`."""

    CHECK = "ael check --strict --yes"
    review = IntegrationTest.review

    def setUp(self):
        super().setUp()
        self.write("src/rules.py", "def allow(n):\n    return n < 4\n")
        self.commit("feat: raise the limit")
        self.pr = "gh pr create --title t --body 'x'"
        self.write(".ael/kcl.mod", '[package]\nname = "t"\n')
        self.write(".ael/system.k", 'ael.Component("domain") {\n    forbids = [ref.component("infra")]\n}\n')
        self.review()

    def ael_runs(self):
        return [r for r in store.records(self.root, self.key, kind="run") if r.get("entry") == "ael"]

    def out(self):
        return self.bash(self.pr)[0]

    def test_ael_check_run_is_recorded(self):
        self.ran(self.CHECK)
        (r,) = self.ael_runs()
        self.assertEqual(r["exit"], 0)
        self.assertIs(r["strict"], True)
        self.assertEqual(r["change"], checks.Ctx(str(self.root), self.key).change())
        self.assertEqual(r["ael"], checks.ael_hash(self.root))
        self.assertIsNotNone(r["ael"])

    def test_ael_check_after_cd_is_recorded(self):
        self.ran("cd . && " + self.CHECK)
        self.assertEqual([r["exit"] for r in self.ael_runs()], [0])
        self.assertEqual(self.out(), 0)

    def test_ael_check_with_other_commands_is_not_a_pass(self):
        self.ran("ael check --strict | tail -3")
        self.ran("ael check --strict; true")
        self.assertTrue(self.ael_runs())
        self.assertTrue(all(r["exit"] != 0 for r in self.ael_runs()))
        self.assertEqual(self.out(), 2)

    def test_ael_check_inside_script_is_not_recorded(self):
        self.ran("bash check.sh")
        self.assertEqual(self.ael_runs(), [])

    def test_ael_check_with_another_root_is_not_counted(self):
        self.ran(self.CHECK + " --root /elsewhere")
        self.assertEqual(self.out(), 2)
        self.ran(self.CHECK + " --root .")
        self.assertEqual(self.out(), 0)

    def test_ael_check_after_cd_to_another_repository_is_not_counted(self):
        other = Path(self.tmp.name) / "other"
        other.mkdir()
        sh(other, "git", "init", "-q")
        self.ran(f"cd {other} && {self.CHECK}")
        self.assertEqual(self.out(), 2)

    def test_integration_requires_ael_check_record(self):
        code, err, _ = self.bash(self.pr)
        self.assertEqual(code, 2)
        self.assertIn("ael check --strict", err)

    def test_integration_passes_with_ael_check_record(self):
        self.ran(self.CHECK)
        self.assertEqual(self.out(), 0)

    def test_integration_counts_strict_check_without_yes(self):
        self.ran("ael check --strict")
        self.assertEqual(self.out(), 0)

    def test_integration_rejects_failed_ael_check(self):
        self.ran(self.CHECK, code=1)
        self.assertEqual(self.out(), 2)

    def test_integration_ignores_ael_check_without_strict(self):
        self.ran("ael check --yes")
        self.assertEqual(self.out(), 2)

    def test_integration_rejects_ael_check_on_changed_diff(self):
        self.ran(self.CHECK)
        self.write("src/rules.py", "def allow(n):\n    return n < 9\n")
        self.commit("feat: raise once more")
        self.review()
        self.assertEqual(self.out(), 2)

    def test_ael_check_record_survives_a_rebase(self):
        self.ran(self.CHECK)
        sh(self.root, "git", "checkout", "-q", "main")
        self.write("src/other.py", "X = 1\n")
        self.commit("feat: other")
        sh(self.root, "git", "checkout", "-q", "work")
        sh(self.root, "git", "rebase", "-q", "main")
        self.assertEqual(self.out(), 0)

    def test_ael_check_record_expires_when_ael_changes(self):
        self.ran(self.CHECK)
        self.write(".ael/system.k", "# changed\n")
        self.assertEqual(self.out(), 2)
        self.ran(self.CHECK)
        self.assertEqual(self.out(), 0)
        (self.root / ".ael" / "system.k").rename(self.root / ".ael" / "arch.k")
        self.assertEqual(self.out(), 2)

    def test_ael_check_record_ignores_generated_files(self):
        self.ran(self.CHECK)
        self.write(".ael/.gen/ael/x.k", "generated\n")
        self.assertEqual(self.out(), 0)

    def test_ael_check_record_without_merge_base(self):
        sh(self.root, "git", "checkout", "-q", "--orphan", "lone")
        sh(self.root, "git", "commit", "-q", "-m", "feat: alone")
        self.review()
        self.assertEqual(checks.Ctx(str(self.root), self.key).change(), "none")
        self.assertEqual(self.out(), 2)
        self.ran(self.CHECK)
        self.assertEqual(self.out(), 0)

    def test_integration_requires_ael_check_for_untracked_ael(self):
        self.assertEqual(sh(self.root, "git", "ls-files", ".ael"), "")
        self.assertEqual(self.out(), 2)

    def test_integration_without_ael_is_unchanged(self):
        shutil.rmtree(self.root / ".ael")
        self.assertEqual(self.out(), 0)

    def test_integration_ignores_ael_without_kcl_mod(self):
        (self.root / ".ael" / "kcl.mod").unlink()
        self.assertEqual(self.out(), 0)

    def test_ael_rule_removal_is_not_counted_as_weakening(self):
        self.assertEqual(checks.weakened('-    forbids = [ref.component("infra")]\n'), [])


class ManagedRepoTest(Repo):
    """A repository that keeps hymme ledgers is also held to stages, the real surface and fresh verification."""

    def setUp(self):
        super().setUp()
        self.write("tasks/verifiability/Cart.md", "## 対象\n\n- src/rules.py::allow\n")
        self.write(
            "tasks/stages.md",
            "- unit コマンド: `pytest tests/unit`\n- e2e コマンド: `pytest tests/e2e`\n- unit パス: tests/unit/*\n- e2e パス: tests/e2e/*\n",
        )
        surface = "".join(f"## {h}\n\nx\n\n" for h in ledgers.SURFACE_SECTIONS)
        self.write(
            "tasks/surface.md",
            surface + "- 確認のコマンド: `./run-check.sh`\n- 検証と本番で違う値: 無し: 定数を共有している\n",
        )
        self.write("src/rules.py", "def allow(n):\n    return n < 4\n")
        self.commit("feat: raise the limit")
        self.pr = "gh pr create --fill"
        self.fire("SubagentStop", agent_type="hymme:diff-reviewer", last_assistant_message="must: 0\nlenses: design")

    def test_stale_verification_and_missing_surface_run_stop_it(self):
        err = self.bash(self.pr)[1]
        self.assertIn("Cart の検証が写したコード", err)
        self.assertIn("確認のコマンド", err)
        self.ran("verifiability.py tasks/verifiability/Cart.md")
        self.ran("./run-check.sh --all")
        self.assertEqual(self.bash(self.pr)[0], 0)

    def test_a_proof_needs_its_axioms_checked_as_it_stands(self):
        self.write("tasks/fv/Cart/Cart.lean", "theorem t : 1 = 1 := rfl\n")
        self.ran("verifiability.py tasks/verifiability/Cart.md")
        self.ran("./run-check.sh --all")
        self.assertIn("axioms", self.bash(self.pr)[1])
        self.ran("lean_axioms.py tasks/fv/Cart", 1)
        self.assertIn(hook.AXIOMS_OK, (Path(__file__).parents[2] / "bin" / "lean_axioms.py").read_text("utf-8"))
        self.assertIn("axioms", self.bash(self.pr)[1])
        self.ran(
            "lean_axioms.py tasks/fv/Cart 2>&1 | tail -3", 0, "holed は証明されていない前提に依存している: sorryAx。"
        )
        self.assertIn("axioms", self.bash(self.pr)[1])  # the pipe hid the exit code; the output did not say ok
        self.ran("cd tasks/fv && python3 /opt/bin/lean_axioms.py Cart", 0, "1 個の宣言を調べた。" + hook.AXIOMS_OK)
        self.assertEqual(self.bash(self.pr)[0], 0)
        self.write("tasks/fv/Cart/Cart.lean", "axiom cheat : 1 = 2\n")  # the proof changed after the check
        self.assertIn("axioms", self.bash(self.pr)[1])

    def test_two_axiom_checks_in_one_command_pass_neither(self):
        for name in ("Cart", "Other"):
            self.write(f"tasks/fv/{name}/{name}.lean", "theorem t : 1 = 1 := rfl\n")
        self.ran("verifiability.py tasks/verifiability/Cart.md")
        self.ran("./run-check.sh --all")
        # the exit code and the ok line may both belong to the other project
        self.ran("lean_axioms.py tasks/fv/Cart; lean_axioms.py tasks/fv/Other", 0, hook.AXIOMS_OK)
        self.assertIn("axioms", self.bash(self.pr)[1])
        # nor may another command supply them: an old passing output shown after a failing check
        told = self.ran("lean_axioms.py tasks/fv/Cart; cat tasks/fv/Cart.axioms.txt", 0, hook.AXIOMS_OK)[2]
        self.assertIn("additionalContext", told)  # the tool printed ok: say why the record is a failure
        self.assertIn("単独", told)
        self.assertIn("axioms", self.bash(self.pr)[1])
        # the ok line went to a file: the record fails, and the hook says so once
        told = self.ran("lean_axioms.py tasks/fv/Cart > tasks/fv/Cart.axioms.txt")[2]
        self.assertEqual(len(told.splitlines()), 1)
        self.assertIn("単独", told)
        self.assertEqual(
            len(self.ran("lean_axioms.py tasks/fv/Cart; lean_axioms.py tasks/fv/Other")[2].splitlines()), 1
        )
        self.assertEqual(self.ran("lean_axioms.py tasks/fv/Cart", 1)[2], "")  # a plain failure needs no note

    def test_a_proof_that_is_gone_asks_for_no_axiom_check(self):
        self.write("tasks/fv/Cart/Cart.lean", "theorem t : 1 = 1 := rfl\n")
        self.ran("lean_axioms.py tasks/fv/Cart", 0, hook.AXIOMS_OK)
        shutil.rmtree(self.root / "tasks/fv/Cart")
        self.ran("verifiability.py tasks/verifiability/Cart.md")
        self.ran("./run-check.sh --all")
        self.assertEqual(self.bash(self.pr)[0], 0)

    def test_a_run_recorded_under_the_old_command_name_asks_for_the_new_one(self):
        for entry in ("loop-middle", "loop-inner", "loop-outer"):  # written before the 0.15 rename
            store.append("run", {"name": "Cart", "entry": entry, "exit": 0, "change": "old"}, self.root, self.key)
        self.ran("verifiability.py tasks/verifiability/Cart.md")
        self.ran("./run-check.sh --all")
        err = self.bash(self.pr)[1]
        self.assertRegex(err, r"agentloop-middle")
        self.assertNotRegex(err, r"(?<!agent)loop-|agentloop-(inner|outer)")  # inner and outer are never asked for
        self.ran("cd tasks/loopeng && agentloop-middle SPEC=Cart")
        self.assertEqual(self.bash(self.pr)[0], 0)

    def test_a_passing_run_under_the_old_command_name_still_counts(self):
        change = store.change_id(self.root, "HEAD")  # passed on 0.14, then the plugin moved to 0.15
        store.append("run", {"name": "Cart", "entry": "loop-middle", "exit": 0, "change": change}, self.root, self.key)
        self.ran("verifiability.py tasks/verifiability/Cart.md")
        self.ran("./run-check.sh --all")
        self.assertEqual(self.bash(self.pr)[0], 0)

    def test_a_failed_or_inconclusive_run_is_not_a_pass(self):
        self.ran("verifiability.py tasks/verifiability/Cart.md", 1)
        self.ran("./run-check.sh", 2)
        err = self.bash(self.pr)[1]
        self.assertIn("写したコード", err)
        self.assertIn("通った記録が無い", err)

    def chart_report(self, broken="なし", unchecked=0):
        digest = chart.spec_hash(self.root / "tasks/loopeng", "Cart")
        text = f"# Cart\n\nspec: {digest}\n検査されなかった規則: {unchecked}\n\n## 破れた規則\n\n{broken}\n\n## 守られた規則\n\n- Cap\n"
        self.write("tasks/loopeng/Cart.chart.md", text)

    def spec(self):
        self.write("tasks/loopeng/Cart.tla", "x")
        self.write("tasks/loopeng/Cart.cfg", "INVARIANT Cap\n")
        self.write("tasks/loopeng/Cart.extract.md", EXTRACT)
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS)
        self.request_and_approve("claims", "request", "Cart")
        self.fire(
            "SubagentStop",
            agent_type="hymme:verification-reviewer",
            last_assistant_message="判定: 合格 対象=verifiability 名前=Cart",
        )

    def test_real_logs_are_required_for_a_spec_and_the_broken_one_must_fail(self):
        self.spec()
        self.chart_report()
        self.request_and_approve("chart", "request", "Cart")
        self.ran("verifiability.py tasks/verifiability/Cart.md")
        self.ran("./run-check.sh")
        self.assertIn("normal, load, fault, broken", self.bash(self.pr)[1])
        for label in ("normal", "load", "fault", "broken"):
            self.write(f"logs/Cart.{label}.jsonl", f'{{"c": "{label}"}}\n')
        for label in ("normal", "load", "fault"):
            self.ran(f"trace_check.py tasks/loopeng/Cart.tla logs/Cart.{label}.jsonl")
        self.ran("trace_check.py tasks/loopeng/Cart.tla logs/Cart.broken.jsonl")
        self.assertIn("足りないもの: broken", self.bash(self.pr)[1])
        self.ran("trace_check.py tasks/loopeng/Cart.tla logs/Cart.broken.jsonl", 2, "判定できなかった")
        self.assertIn("足りないもの: broken", self.bash(self.pr)[1])
        self.ran("trace_check.py tasks/loopeng/Cart.tla logs/Cart.broken.jsonl", 1, "不一致: 3 行目は")
        self.assertIn("`hymme capture` で採ったものではない", self.bash(self.pr)[1])
        for label in ("normal", "load", "fault", "broken"):
            self.ran(f"hymme capture logs/Cart.{label}.jsonl -- ./drive {label}")
        self.assertEqual(self.bash(self.pr)[0], 0)

    def test_real_logs_may_be_checked_against_a_coarser_spec_named_in_the_ledger(self):
        self.spec()
        self.chart_report()
        self.request_and_approve("chart", "request", "Cart")
        self.ran("verifiability.py tasks/verifiability/Cart.md")
        self.ran("./run-check.sh")
        self.assertIn("Cart の実ログの突き合わせが足りない", self.bash(self.pr)[1])
        ledger = self.root / "tasks/verifiability/Cart.md"
        ledger.write_text(ledger.read_text() + "\n- 実ログの spec: `CartAtomic`\n")
        self.fire(
            "SubagentStop",
            agent_type="hymme:verification-reviewer",
            last_assistant_message="判定: 合格 対象=verifiability 名前=Cart",
        )
        self.assertIn("CartAtomic の実ログの突き合わせが足りない", self.bash(self.pr)[1])
        for label in ("normal", "load", "fault", "broken"):
            self.write(f"logs/CartAtomic.{label}.jsonl", f'{{"c": "{label}"}}\n')
            self.ran(f"hymme capture logs/CartAtomic.{label}.jsonl -- ./drive {label}")
            self.ran_trace(label)
        self.assertEqual(self.bash(self.pr)[1], "")

    def ran_trace(self, label):
        command = "trace_" + f"check.py tasks/loopeng/CartAtomic.tla logs/CartAtomic.{label}.jsonl"
        self.ran(command, 1 if label == "broken" else 0, "不一致: 2 行目は" if label == "broken" else "")

    def test_the_chart_must_match_the_spec_leave_nothing_open_and_be_approved(self):
        self.spec()
        check = "trace_check.py tasks/loopeng/Cart.tla logs/Cart.normal.jsonl"
        self.assertIn("状態遷移図が無い", self.bash(check)[1])
        self.chart_report(broken="### Cap\n\n最短の経路は 1 手です。")
        self.assertIn("破れた規則か検査されなかった規則", self.bash(check)[1])
        self.chart_report(unchecked=1)
        self.assertIn("破れた規則か検査されなかった規則", self.bash(check)[1])
        self.chart_report()
        self.assertIn("ユーザーの承認が無い", self.bash(check)[1])
        self.request_and_approve("chart", "request", "Cart")
        self.assertIn("守られた規則", json.loads(self.ran("hymme chart request Cart")[2])["systemMessage"])
        self.assertIn("Cart.claims.md", json.loads(self.ran("hymme claims request Cart")[2])["systemMessage"])
        self.cli("exception", "request", "review", "--until", "2099-01-01", "--reason", "docs")
        shown = json.loads(self.ran("hymme exception request review --until 2099-01-01 --reason docs")[2])[
            "systemMessage"
        ]
        self.assertIn("検査「review」", shown)
        self.assertEqual(self.ran("hymme exception request review --until 2099-01-02 --reason other")[2], "")
        self.assertEqual(self.bash(check)[0], 0)
        self.write("tasks/loopeng/Cart.tla", "y")
        self.assertIn("状態遷移図が無い", self.bash(check)[1])
        self.assertEqual(self.cli("chart", "request", "Nope")[0], 1)

    def test_a_model_of_a_pure_decision_needs_the_real_function_compared(self):
        self.write("tasks/loopeng/Cart.smt.py", "x")
        self.write(
            "tasks/verifiability/Cart.md", "突き合わせ: `python3 tests/parity.py`\n\n## 対象\n\n- src/rules.py::allow\n"
        )
        self.ran("verifiability.py tasks/verifiability/Cart.md")
        self.ran("./run-check.sh")
        self.assertIn("必要な実行: parity", self.bash(self.pr)[1])
        self.ran("python3 tests/parity.py --seed 1")
        self.assertEqual(self.bash(self.pr)[0], 0)

    def test_capture_runs_the_system_and_needs_the_log_it_wrote(self):
        self.assertEqual(self.cli("capture", "out.jsonl", "--", "true")[0], 1)
        self.assertEqual(self.cli("capture", "out.jsonl", "--", "echo '{}' > out.jsonl")[0], 0)
        self.assertEqual(self.cli("capture", "out.jsonl", "--", "false")[0], 1)
        self.assertEqual(self.cli("capture", "two words.jsonl", "--", "touch", "two words.jsonl")[0], 0)
        self.assertTrue((self.root / "two words.jsonl").exists())

    def test_missing_declarations_stop_it_and_pr_body_needs_its_headings(self):
        self.ran("verifiability.py tasks/verifiability/Cart.md")
        self.ran("./run-check.sh")
        (self.root / "tasks/stages.md").unlink()
        self.assertIn("コマンドの宣言が無い", self.bash(self.pr)[1])
        self.write("tasks/stages.md", "段なし: ライブラリで後段のテストが無い\n")
        self.assertIn("コマンドの宣言が無い", self.bash(self.pr)[1])
        self.request_and_approve("exception", "request", "stages", "--until", "2099-01-01", "--reason", "library")
        self.assertEqual(self.bash(self.pr)[0], 0)
        (self.root / "tasks/surface.md").write_text("## 起動\n\nx\n")
        self.assertIn("surface.md が足りない", self.bash(self.pr)[1])
        template = "".join(f"## {h}\n\n<書く>\n\n" for h in ledgers.SURFACE_SECTIONS)
        (self.root / "tasks/surface.md").write_text(
            template + "- 確認のコマンド: `<コマンド>`\n- 検証と本番で違う値: <一覧>\n"
        )
        self.assertEqual(len(ledgers.surface(self.root)["problems"]), 7)
        (self.root / "tasks/surface.md").unlink()
        self.assertIn("tasks/surface.md が無い", self.bash(self.pr)[1])
        self.request_and_approve("exception", "request", "surface", "--until", "2099-01-01", "--reason", "library")
        self.assertIn("影響の範囲", self.bash("gh pr create --title t --body 'やった'")[1])
        self.assertEqual(self.bash("gh pr create --title t --body '## 影響の範囲\nなし\n## 検証\n通した'")[0], 0)
        self.assertEqual(self.bash("gh pr create --title t --body '## Blast Radius\nnone\n## Verification\nran'")[0], 0)
        self.assertEqual(self.bash('glab mr create --description "$(cat body.md)"')[0], 0)
        self.write(".github/pull_request_template.md", "## Summary\n")
        self.assertEqual(self.bash("gh pr create --title t --body 'やった'")[0], 0)

    def test_declaring_only_an_early_stage_is_not_enough(self):
        self.write("tasks/stages.md", "- unit コマンド: `pytest tests/unit`\n")
        self.assertIn("後段(integration か e2e)のコマンドの宣言が無い", self.bash(self.pr)[1])

    def test_specs_command_lists_what_the_change_touches(self):
        self.assertIn("Cart\tsrc/rules.py", self.cli("specs")[1])
        sh(self.root, "git", "checkout", "-q", "main")
        self.assertIn("ありません", self.cli("specs")[1])


class EscapeTest(Repo):
    def setUp(self):
        super().setUp()
        self.write(
            "tasks/stages.md",
            "- unit コマンド: `sh tests/unit.sh`\n- e2e コマンド: `sh tests/e2e.sh`\n- unit パス: tests/unit*\n- e2e パス: tests/e2e*\n",
        )
        self.fire("SubagentStop", agent_type="hymme:diff-reviewer", last_assistant_message="must: 0\nlenses: design")

    def open_one(self):
        out = self.ran("sh tests/e2e.sh", 1, "FAILED cart total")[2]
        self.assertIn("欠陥の記録", json.loads(out)["systemMessage"])
        return checks.open_escapes(checks.Ctx(self.root, self.key))[0]

    def fill(self, eid, **over):
        f = {"症状": "合計がずれる", "見つかった段": "e2e", "拾えたはずの段": "unit", "抜けた理由": "テストの書き漏れ"}
        f.update(
            {"前段に足したテスト": "tests/unit.sh", "テストのコマンド": "sh tests/unit.sh", "水平展開": "該当なし"},
            **over,
        )
        self.write(f"tasks/escapes/{eid}.md", "\n".join(f"- {k}: {v}" for k, v in f.items()) + "\n")

    def test_a_failing_later_stage_opens_a_record_that_holds_the_change(self):
        eid = self.open_one()
        self.assertIn(eid, self.bash("gh pr create --fill")[1])
        self.ran("sh tests/e2e.sh", 1, "again")
        self.assertEqual(len(checks.open_escapes(checks.Ctx(self.root, self.key))), 1)

    def test_a_unit_failure_or_a_stage_under_construction_opens_nothing(self):
        self.ran("sh tests/unit.sh", 1)
        self.write("tests/e2e_new.sh", "exit 1\n")
        self.ran("sh tests/e2e.sh", 1)
        self.assertEqual(checks.open_escapes(checks.Ctx(self.root, self.key)), [])

    def test_closing_needs_a_test_in_an_earlier_stage_that_was_red_before_the_fix(self):
        eid = self.open_one()
        self.assertEqual(self.cli("escape", "verify", eid)[0], 1)
        self.fill(eid, **{"前段に足したテスト": "tests/e2e2.sh"})
        self.assertIn("より前でない", self.cli("escape", "verify", eid)[1])
        self.fill(eid, **{"拾えたはずの段": "e2e"})
        self.assertIn("より前でない", self.cli("escape", "verify", eid)[1])
        self.fill(eid, **{"抜けた理由": "気のせい"})
        self.assertIn("次のどれか", self.cli("escape", "verify", eid)[1])
        self.fill(eid)
        self.write("tests/unit.sh", "grep -q 'n < 3' src/rules.py && exit 0 || exit 1\n")
        self.assertIn("失敗しません", self.cli("escape", "verify", eid)[1])
        self.write("tests/unit.sh", "grep -q 'n < 9' src/rules.py\n")
        self.assertIn("通りません", self.cli("escape", "verify", eid)[1])
        self.write("src/rules.py", "def allow(n):\n    return n < 9\n")
        self.fill(eid, **{"再現のコマンド": "grep -q 'n < 9' src/rules.py"})
        code, text = self.cli("escape", "verify", eid)
        self.assertEqual(code, 0, text)
        self.ran(f"hymme escape verify {eid}")
        self.assertEqual(checks.open_escapes(checks.Ctx(self.root, self.key)), [])

    def test_a_result_is_not_recorded_when_path_was_changed(self):
        eid = self.open_one()
        out = self.ran(f"PATH=/tmp/fake:$PATH hymme escape verify {eid}")[2]
        self.assertIn("PATH", out)
        self.assertEqual(checks.open_escapes(checks.Ctx(self.root, self.key)), [eid])

    def test_unreachable_needs_the_worker(self):
        eid = self.open_one()
        self.fill(eid, **{"抜けた理由": "前段では原理的に拾えない"})
        self.assertIn("承認が要ります", self.cli("escape", "verify", eid)[1])
        self.ran(f"hymme escape verify {eid}")
        self.assertEqual(checks.open_escapes(checks.Ctx(self.root, self.key)), [eid])
        self.request_and_approve("escape", "unreachable", eid, "--reason", "外部の課金の応答が要る")
        self.ran(f"hymme escape verify {eid}")
        self.assertEqual(checks.open_escapes(checks.Ctx(self.root, self.key)), [])

    def test_open_by_hand_list_and_stats(self):
        self.assertIn("ありません", self.cli("escape", "list")[1])
        code, text = self.cli("escape", "open", "--stage", "ci", "--symptom", "本番で二重計上")
        self.assertEqual(code, 0)
        self.ran("hymme escape open --stage ci --symptom x")
        eid = checks.open_escapes(checks.Ctx(self.root, self.key))[0]
        self.assertIn(f"開いている\t{self.root}/tasks/escapes/{eid}.md", self.cli("escape", "list")[1])
        self.fill(eid)
        self.cli("escape", "open", "--symptom", "y")
        self.assertIn("テストの書き漏れ", self.cli("escape", "stats")[1])
        self.assertEqual(self.cli("escape", "verify", "E0")[0], 1)


COUNTER = """---- MODULE Counter ----
EXTENDS Naturals
CONSTANT N
VARIABLE c
Init == c = 0
Inc  == c < LIMIT /\\ c' = c + 1
Done == c >= LIMIT /\\ UNCHANGED c
Next == Inc \\/ Done
Spec == Init /\\ [][Next]_c /\\ WF_c(Inc)
Inv  == c <= N
Low  == c >= 0
Never == <>(c = N + 5)
====
"""


@unittest.skipUnless(shutil.which("tlc"), "tlc is not installed")
class ChartRunTest(Repo):
    def spec(self, limit, cfg="CONSTANT N = 3\nINIT Init\nNEXT Next\nINVARIANT Inv\nINVARIANT Low\n"):
        self.write("tasks/loopeng/Counter.tla", COUNTER.replace("LIMIT", limit))
        self.write("tasks/loopeng/Counter.cfg", cfg)

    def test_a_design_that_holds_draws_every_state_and_leaves_no_rule_open(self):
        self.spec("N")
        code, text = self.cli("chart", "draw", "Counter")
        self.assertEqual(code, 0, text)
        report = (self.root / "tasks/loopeng/Counter.chart.md").read_text()
        self.assertIn("検査されなかった規則: 0", report)
        self.assertRegex(report, r"## 破れた規則\n\nなし")
        self.assertIn("- Inv", report)
        self.assertIn("s0 --> s1: Inc", report)

    def test_a_broken_rule_gets_its_shortest_path_and_the_other_rules_are_still_checked(self):
        self.spec("N + 1")
        code, text = self.cli("chart", "draw", "Counter")
        self.assertEqual(code, 1, text)
        report = (self.root / "tasks/loopeng/Counter.chart.md").read_text()
        self.assertIn("### Inv", report)
        self.assertIn("最短の経路は 4 手です。", report)
        self.assertIn("- Low", report)
        self.assertIn("breaks", (self.root / "tasks/loopeng/Counter.chart.mmd").read_text())

    def test_a_broken_temporal_property_is_reported_without_a_path(self):
        self.spec("N", "CONSTANT N = 3\nSPECIFICATION Spec\nINVARIANT Inv\nPROPERTY Never\n")
        self.assertEqual(self.cli("chart", "draw", "Counter")[0], 1)
        report = (self.root / "tasks/loopeng/Counter.chart.md").read_text()
        self.assertIn("### Never(時相の性質)", report)
        self.assertIn("同じ状態にとどまる", report)
        self.assertIn("- Inv", report)

    def test_a_spec_the_checker_cannot_read_is_an_error_not_a_pass(self):
        self.write("tasks/loopeng/Counter.tla", "---- MODULE Counter ----\nInit == nonsense\n====\n")
        self.write("tasks/loopeng/Counter.cfg", "INIT Init\nNEXT Next\nINVARIANT Inv\n")
        self.assertEqual(self.cli("chart", "draw", "Counter")[0], 2)

    def test_without_the_checker_on_path(self):
        self.spec("N")
        with unittest.mock.patch.object(chart.shutil, "which", return_value=None):
            self.assertEqual(self.cli("chart", "draw", "Counter")[0], 2)


class EdgeTest(Repo):
    def ctx(self):
        return checks.Ctx(self.root, self.key)

    def test_a_large_chart_is_not_drawn(self):
        nodes = {str(i): str(i) for i in range(chart.MAX_STATES + 1)}
        self.assertIn("図は描いていません", chart.report("X", "h", ["A"], {}, [], nodes, []))

    def test_every_rule_broken_leaves_nothing_to_draw(self):
        self.assertEqual(chart.invariants(chart.without("INVARIANTS\n  A\nINIT Init\n", "A")), [])
        self.assertEqual(chart.trace("no trace here"), [])

    def test_a_throwaway_module_that_extends_a_spec_is_checked_under_the_spec_name(self):
        gate = Gate()
        self.write("tasks/loopeng/Cart.tla", "x")
        gate.parse("cd tasks/loopeng && tlc -config MCCart.cfg MCCart.tla", str(self.root), {})
        self.assertEqual(gate.entries(), [(str(self.root), "Cart", "direct")])
        gate = Gate()
        gate.parse("cd tasks/loopeng && tlc MCOther.tla", str(self.root), {})
        self.assertEqual(gate.entries(), [(str(self.root), "MCOther", "direct")])

    def test_proof_work_under_tasks_fv_needs_the_list_but_no_extraction_ledger(self):
        self.write("tasks/loopeng/Other.tla", "x")
        self.write("tasks/fv/Sort/x.lean", "")
        entry = "cd tasks/fv/Sort && lake build"
        self.assertIn("Sort.claims.md が無い", self.bash(entry)[1])
        self.write("tasks/fv/Sort.claims.md", CLAIMS)
        self.request_and_approve("claims", "request", "Sort")
        self.assertEqual(self.bash(entry)[0], 0)

    def test_helpers_outside_a_repository_or_without_a_base(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(checks.branch_log(d), [])
            self.assertEqual(checks.branch_diff(d), "")
            self.assertIsNone(hook.current_branch(d))
            self.assertFalse(hook.on_default_branch(d))
            self.assertEqual(store.changed_files(d), set())
            self.assertIsNone(store.change_id(d))
            self.assertIsNone(store.sha256_file(Path(d) / "nope"))
            self.assertEqual(self.fire("PostToolUse", tool_name="Bash", tool_input={"command": "ls"}, cwd=d)[0], 0)
            self.assertEqual(
                self.fire("SubagentStop", agent_type="hymme:diff-reviewer", last_assistant_message="x", cwd=d)[0], 0
            )
            self.assertIn("申請がありません", self.fire("UserPromptSubmit", prompt="承認 0123abcd", cwd=d)[2])
        self.assertEqual(self.fire("PostToolUse", tool_name="Write", tool_input={})[0], 0)

    def test_a_branch_with_no_common_history_has_no_change_id(self):
        sh(self.root, "git", "checkout", "-q", "--orphan", "lonely")
        sh(self.root, "git", "commit", "-q", "-m", "chore: alone")
        self.assertIsNone(store.merge_base(self.root))
        self.assertIsNone(store.change_id(self.root))
        sh(self.root, "git", "checkout", "-q", "main")
        self.assertEqual(store.change_id(self.root), "empty")

    def test_a_repository_whose_default_branch_has_another_name(self):
        sh(self.root, "git", "branch", "-m", "main", "trunk")
        self.assertIsNone(store.default_base(self.root))

    def test_without_plugin_data_nothing_is_recorded(self):
        os.environ.pop("CLAUDE_PLUGIN_DATA")
        self.assertIsNone(store.load_key())
        self.assertEqual(
            self.fire("SubagentStop", agent_type="hymme:diff-reviewer", last_assistant_message="must: 0\nlenses: a")[0],
            0,
        )
        self.assertEqual(self.fire("UserPromptSubmit", prompt="承認 0123abcd")[2], "")
        self.assertEqual(store.records(self.root), [])

    def test_a_key_is_not_made_unless_asked(self):
        os.environ["CLAUDE_PLUGIN_DATA"] = str(self.data / "fresh")
        self.assertIsNone(store.load_key())

    def test_pr_body_from_a_file_or_an_equals_form(self):
        body = self.write("body.md", "## 影響の範囲\n")
        self.assertEqual(hook.pr_body(["--title", "t", "--body-file", str(body)]), "## 影響の範囲\n")
        self.assertEqual(hook.pr_body(["--body=x"]), "x")
        self.assertEqual(hook.pr_body([f"--body-file={body}"]), "## 影響の範囲\n")
        self.assertIsNone(hook.pr_body(["--fill"]))

    def test_git_options_before_the_subcommand_are_skipped(self):
        self.write("src/rules.py", "def allow(n):\n    return n < 4\n")
        self.commit("feat: raise the limit")
        sh(self.root, "git", "checkout", "-q", "main")
        self.assertEqual(self.bash("git -C . merge work")[0], 2)
        self.assertEqual(self.bash("git -c a=b status")[0], 0)

    def test_a_failure_with_no_known_rule_is_recorded_by_its_exit_code(self):
        self.ran("cd tasks/loopeng && agentloop-middle SPEC=Cart", 7, "boom")
        self.assertEqual(store.records(self.root, self.key, kind="run")[-1]["rule"], "exit-7")
        self.assertEqual(hook.exit_code({"hook_event_name": "PostToolUseFailure", "error": "interrupted"}), 1)

    def test_the_exception_request_is_found_from_equals_form_options(self):
        self.cli("exception", "request", "review", "--until", "2099-01-01", "--reason", "docs")
        out = self.ran("true && hymme exception request review --until=2099-01-01 --reason=docs")[2]
        self.assertIn("検査「review」", json.loads(out)["systemMessage"])

    def test_stale_and_trace_can_be_excepted(self):
        self.write("tasks/verifiability/Cart.md", "## 対象\n\n- src/rules.py::allow\n")
        self.write("tasks/loopeng/Cart.tla", "x")
        self.write("src/rules.py", "def allow(n):\n    return n < 4\n")
        self.commit("feat: raise the limit")
        self.fire("SubagentStop", agent_type="hymme:diff-reviewer", last_assistant_message="must: 0\nlenses: design")
        for check in ("stale", "trace", "stages", "surface"):
            self.request_and_approve("exception", "request", check, "--until", "2099-01-01", "--reason", "spike")
        self.assertIn("状態遷移図が無い", self.bash("gh pr create --fill")[1])
        (self.root / "tasks/loopeng/Cart.tla").unlink()
        self.assertEqual(self.bash("gh pr create --fill")[0], 0)

    def test_escape_record_fields_are_validated(self):
        decl = {"commands": [], "paths": [("unit", "tests/unit*")], "none": None}
        base = {"症状": "x", "見つかった段": "e2e", "拾えたはずの段": "unit", "抜けた理由": "テストの書き漏れ"}
        base.update(
            {"前段に足したテスト": "tests/unit.sh", "テストのコマンド": "sh tests/unit.sh", "水平展開": "該当なし"}
        )

        def problems(**over):
            return "\n".join(
                ledgers.escape_problems("\n".join(f"- {k}: {v}" for k, v in {**base, **over}.items()), decl)
            )

        self.assertEqual(problems(), "")
        self.assertIn("見つかった段", problems(**{"見つかった段": "どこか"}))
        self.assertIn("どの段のパスにも当たらない", problems(**{"前段に足したテスト": "misc/x.sh"}))
        self.assertIn(
            "どの段のパスにも当たらない",
            "\n".join(ledgers.escape_problems("\n".join(f"- {k}: {v}" for k, v in base.items()), None)),
        )
        self.assertEqual(
            problems(**{"抜けた理由": "要件の抜け", "前段に足したテスト": "tasks/loopeng/Cart.claims.md"}), ""
        )


class EscapeClosingTest(EscapeTest):
    def test_a_requirement_gap_closes_only_after_the_list_is_approved_again(self):
        eid = self.open_one()
        self.fill(
            eid,
            **{"抜けた理由": "要件の抜け", "拾えたはずの段": "spec", "前段に足したテスト": "", "テストのコマンド": ""},
        )
        self.assertIn("承認を取り直す", self.cli("escape", "verify", eid)[1])
        sh(self.root, "git", "checkout", "-q", "-b", "fix-on-another-branch")
        self.ran(f"hymme escape verify {eid}")
        self.assertEqual(checks.open_escapes(checks.Ctx(self.root, self.key)), [eid])
        self.write("tasks/loopeng/Cart.claims.md", CLAIMS)
        self.request_and_approve("claims", "request", "Cart")
        self.assertIn("承認の記録があります", self.cli("escape", "verify", eid)[1])
        self.ran(f"hymme escape verify {eid}")
        self.assertEqual(checks.open_escapes(checks.Ctx(self.root, self.key)), [])
        self.assertIn("閉じた", self.cli("escape", "list")[1])
        self.write("src/rules.py", "def allow(n):\n    return n < 8\n")
        self.commit("fix: requirement")
        self.fire("SubagentStop", agent_type="hymme:diff-reviewer", last_assistant_message="must: 0\nlenses: design")
        self.assertNotIn("fix 型のコミット", self.bash("gh pr create --fill")[1])

    def test_a_fix_commit_is_covered_by_a_record_opened_on_this_branch_even_after_more_commits(self):
        eid = self.open_one()
        self.fill(eid, **{"抜けた理由": "前段では原理的に拾えない"})
        self.request_and_approve("escape", "unreachable", eid, "--reason", "外部")
        self.ran(f"hymme escape verify {eid}")
        self.write("src/rules.py", "def allow(n):\n    return n < 7\n")
        self.commit("fix: limit")
        self.fire("SubagentStop", agent_type="hymme:diff-reviewer", last_assistant_message="must: 0\nlenses: design")
        self.request_and_approve("exception", "request", "surface", "--until", "2099-01-01", "--reason", "library")
        self.assertEqual(self.bash("gh pr create --fill")[1], "")

    def test_a_fix_branch_with_its_record_can_be_merged_and_then_pushed_from_the_default_branch(self):
        eid = self.open_one()
        self.fill(eid, **{"抜けた理由": "前段では原理的に拾えない"})
        self.request_and_approve("escape", "unreachable", eid, "--reason", "外部")
        self.ran(f"hymme escape verify {eid}")
        self.write("src/rules.py", "def allow(n):\n    return n < 7\n")
        self.commit("fix: limit")
        self.fire("SubagentStop", agent_type="hymme:diff-reviewer", last_assistant_message="must: 0\nlenses: design")
        self.request_and_approve("exception", "request", "surface", "--until", "2099-01-01", "--reason", "library")
        sh(self.root, "git", "checkout", "-q", "main")
        self.assertEqual(self.bash("git merge work")[1], "")
        sh(self.root, "git", "update-ref", "refs/remotes/origin/main", "HEAD")
        sh(self.root, "git", "merge", "-q", "work")
        self.fire("SubagentStop", agent_type="hymme:diff-reviewer", last_assistant_message="must: 0\nlenses: design")
        self.assertEqual(self.bash("git push origin main")[1], "")

    def test_a_record_on_another_branch_does_not_cover_a_fix_branch(self):
        self.open_one()
        sh(self.root, "git", "checkout", "-q", "-b", "other")
        self.write("src/rules.py", "def allow(n):\n    return n < 7\n")
        self.commit("fix: limit")
        self.assertIn("fix 型のコミット", self.bash("gh pr create --fill")[1])
        sh(self.root, "git", "checkout", "-q", "main")
        self.assertIn("fix 型のコミット", self.bash("git merge other")[1])

    def test_the_reproduction_must_fail_before_the_fix_and_pass_after(self):
        eid = self.open_one()
        self.write("tests/unit.sh", "grep -q 'n < 9' src/rules.py\n")
        self.write("src/rules.py", "def allow(n):\n    return n < 9\n")
        self.fill(eid, **{"再現のコマンド": "true", "準備のコマンド": "true"})
        self.assertIn("再現になっていません", self.cli("escape", "verify", eid)[1])
        self.fill(eid, **{"再現のコマンド": "grep -q 'n < 10' src/rules.py"})
        self.assertIn("直っていません", self.cli("escape", "verify", eid)[1])

    def test_the_unreachable_request_is_shown_to_the_worker(self):
        eid = self.open_one()
        self.fill(eid, **{"抜けた理由": "前段では原理的に拾えない"})
        self.cli("escape", "unreachable", eid, "--reason", "外部の応答が要る")
        out = self.ran(f"hymme escape unreachable {eid} --reason 外部の応答が要る")[2]
        self.assertIn("前段では原理的に拾えない", json.loads(out)["systemMessage"])


class CliTest(unittest.TestCase):
    def test_outside_a_repository(self):
        old = os.getcwd()
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stderr(io.StringIO()):
            os.chdir(d)
            try:
                self.assertEqual(cli.main(["specs"]), 1)
            finally:
                os.chdir(old)

    def test_the_library_and_the_plugin_carry_one_version(self):
        manifest = Path(__file__).resolve().parents[3] / ".claude-plugin" / "plugin.json"
        self.assertEqual(json.loads(manifest.read_text())["version"], store.VERSION)

    def test_bad_payload_and_unknown_event_do_nothing(self):
        self.assertEqual(hook.main(io.StringIO("not json")), 0)
        self.assertEqual(hook.main(io.StringIO('{"hook_event_name": "Stop"}')), 0)


if __name__ == "__main__":
    unittest.main()
