"""AEL's checks from hymme's hooks (hooks/ael-hook.sh): PostToolUse(Write|Edit) and Stop.

Silent unless the git top level holds .ael/kcl.mod and ael is on PATH. When HEAD holds .ael/,
AEL's own Claude Code hook decides. Otherwise (.ael/ not committed, or no commit at all) the hook
runs `ael check --json` itself, since AEL's hook says nothing there, and blocks on error diagnostics.
Any failure is silent: a hook must never break the session.
"""

import json
import os
import shutil
import subprocess
import sys

ENV = {"AEL_NO_DAEMON": "1", "AEL_ARCHITECT": "1"}
EVENTS = ("post-tool-use", "stop")
TIMEOUT = 60

MESSAGES = {
    "head": "ael check: {n} error(s).",
    "item": "- {rule} {loc}: {message}",
}


def msg(code, **kw):
    return MESSAGES[code].format(**kw)


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=TIMEOUT)


def ael(top, *args, stdin=""):
    return subprocess.run(
        ["ael", *args],
        input=stdin,
        capture_output=True,
        text=True,
        cwd=top,
        env={**os.environ, **ENV},
        timeout=TIMEOUT,
    )


def toplevel(cwd):
    r = git(cwd, "rev-parse", "--show-toplevel")
    return r.stdout.strip() if r.returncode == 0 else None


def head_holds_ael(top):
    return git(top, "cat-file", "-e", "HEAD:.ael/kcl.mod").returncode == 0


def where(loc):
    if not isinstance(loc, dict) or not loc.get("file"):
        return "-"
    return f"{loc['file']}:{loc['line']}" if loc.get("line") else loc["file"]


def own_check(top):
    """The block object for `ael check --json` in top, or None."""
    r = ael(top, "check", "--json", "--root", top)
    if r.returncode not in (0, 1):
        return None
    errors = [d for d in json.loads(r.stdout).get("diagnostics", []) if d.get("severity") == "error"]
    if not errors:
        return None
    lines = [msg("head", n=len(errors))]
    for d in errors:
        lines.append(msg("item", rule=d.get("rule", "?"), loc=where(d.get("loc")), message=d.get("message", "")))
    return {"decision": "block", "reason": "\n".join(lines)}


def main(event, raw):
    try:
        data = json.loads(raw)
    except ValueError:
        return 0
    if event not in EVENTS or not isinstance(data, dict) or not shutil.which("ael"):
        return 0
    try:
        top = toplevel(data.get("cwd") or os.getcwd())
        if not top or not os.path.isfile(os.path.join(top, ".ael", "kcl.mod")):
            return 0
        if head_holds_ael(top):
            r = ael(top, "hook", "--root", top, "claude-code", event, stdin=raw)
            if r.returncode == 0:
                sys.stdout.write(r.stdout)
            return 0
        # AEL's own hook does not block twice in a row; neither does this path.
        if event == "stop" and data.get("stop_hook_active"):
            return 0
        out = own_check(top)
        if out:
            print(json.dumps(out, ensure_ascii=False))
    except (OSError, ValueError, AttributeError, TypeError, subprocess.SubprocessError):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "", sys.stdin.read()))
