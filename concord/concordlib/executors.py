"""The harnesses: how a model name resolves to an executor and its billing, the guard that keeps Claude models off this
path, the command, environment and sandbox of a run, the process and its limits, the provider refusals in its output,
and the tokens it reports."""
import contextlib
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

from .plan import clean_executor_name
from .rules import RESOURCE_RC
from .base import HERE, PR_TIMEOUT, conf_flag, die, forget_git_layout, git, load_conf


DEFAULT_BINS = {
    "qwen": ["~/.local/bin/qwen"],
    "opencode": ["~/.opencode/bin/opencode"],
    "pi": ["/opt/homebrew/bin/pi"],
    "dsh": ["/opt/homebrew/bin/dsh"],
    "kimi": ["~/.kimi-code/bin/kimi"],
}
EXECUTORS = list(DEFAULT_BINS)
SESSION_EXECUTORS = {"claude", "planner"}      # run inside Claude Code, never through this script
MODE_ENFORCED = {"qwen", "opencode", "pi"}     # harnesses where readonly mode is enforced
CLAUDE_MODEL = re.compile(r"(?<![a-z])(claude|anthropic|sonnet|opus|haiku)(?![a-z])", re.I)

# Environment never forwarded to a harness: Claude Code's own session variables and any Anthropic
# credential or endpoint, so no harness can pick up Anthropic access by accident.
SCRUB_PREFIXES = ("ANTHROPIC_", "CLAUDE_")
SCRUB_EXACT = {"CLAUDECODE"}

# OpenCode bash rules for delegated runs (last matching rule wins). Defence in depth only.
OPENCODE_BASH_DENY = [
    "rm *", "/bin/rm *", "/usr/bin/rm *", "*xargs rm*", "find * -delete*", "find * -exec rm*",
    "git clean*", "git reset*", "git checkout*", "git switch*", "git restore*", "git stash*",
    "git add*", "git commit*", "git push*", "git rebase*", "git merge*", "git branch -D *", "git branch -d *",
    "git worktree *", "sudo *",
]
# Denied in every OpenCode mode: Code Mode's `execute` is a script runtime whose built-in fetch asks no
# permission, and `task` subagents may run another model whose cost is not read back (probe 2026-10-15).
OPENCODE_ALWAYS_DENY = {"execute": "deny", "task": "deny", "websearch": "deny"}
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
MEM_CAP_MIB = 8192             # run watchdog: memory of the run's process tree and free disk on its volume
DISK_FLOOR_GIB = 5             # (executors.conf: mem_cap_mib, disk_floor_gib; 0 turns a check off)
STATUS_LINE = re.compile(r"^[\s*_\x60>#-]*STATUS:[\s*_\x60]*(PASS|FAIL|BLOCKED)\b(?![\s*_\x60]*\|)", re.M)
QUESTIONS_LINE = re.compile(r"^[\s*_\x60>#-]*QUESTIONS:[\s*_\x60]*(.*)$")
REPORT_FIELD = re.compile(r"^[\s*_\x60>#-]*[A-Z][A-Z ]+:")

# Provider refusals in the executor log: (log text, report label, what to do). Not executor failures:
# a FAIL with one of these is recorded with --cause PROVIDER and never counts as an attempt.
PROVIDER_REFUSALS = (
    ("Provider blocked the response", "PROVIDER BLOCKED",
     "the model provider refused the content (a content filter); retrying will not help: give this material to a Claude subagent"),
    ("usage limit exceeded", "PROVIDER LIMIT",
     "the subscription allowance is used up; stop and ask before any zen-* run (Zen bills credits)"),
    ("Free usage limit reached", "PROVIDER LIMIT",
     "the Zen free tier's daily limit is used up; rerun on the Go alias (free-deepseek-flash -> deepseek-flash, "
     "free-glm-flash -> glm-flash)"),
)


# Transport failures in a review run's log (the connection dropped, no answer came back). A review run that fails
# with one of these is rerun on the same prompt after a short wait, up to TRANSPORT_RETRIES times. TRANSPORT_ERRORS
# are found anywhere in an error line; the key proxy's own 502 (keyproxy.py) is one of them. TRANSPORT_MESSAGES are
# whole error messages, too generic to find inside a longer one: those that pi prints alone once its own retries of a
# dropped model call run out (its Anthropic and OpenAI SDKs' connection and timeout errors, and the error of a
# response stream cut mid-answer).
TRANSPORT_ERRORS = ("ECONNRESET", "socket connection was closed unexpectedly", "Connection lost while reading",
                    "fetch failed", "ETIMEDOUT", "EAI_AGAIN", "ENOTFOUND", "socket hang up",
                    "concord key proxy: the model endpoint did not answer")
TRANSPORT_MESSAGES = ("Connection error.", "Request timed out.", "terminated")
ERROR_PREFIX = re.compile(r"^(?:error:\s*)+", re.I)
TRANSPORT_RETRIES = 2
TRANSPORT_WAIT_S = int(os.environ.get("CONCORD_TRANSPORT_WAIT_S", "15"))


def harness_errors(text, executor="opencode", rc=1):
    """The run output with pi's error in OpenCode's `Error:` form. pi prints only its unprefixed error when it fails
    and only its answer when it passes, so every line of a failed pi run is an error line and a passed one has none."""
    lines = (text or "").splitlines()
    return "\n".join(lines if executor != "pi" else [f"Error: {s}" for s in lines] if rc else [])


def transport_error(text, executor="opencode", rc=1):
    """True when an `Error:` line of the harness output (see harness_errors) reports a dropped connection: it holds a
    TRANSPORT_ERRORS needle, or its message is one of TRANSPORT_MESSAGES. Only error lines count, so a review that
    quotes these words from the code under review is not taken for a transport failure."""
    for line in harness_errors(text, executor, rc).splitlines():
        line = line.strip()
        if not line.lower().startswith("error:"):
            continue
        if ERROR_PREFIX.sub("", line) in TRANSPORT_MESSAGES or any(n.lower() in line.lower() for n in TRANSPORT_ERRORS):
            return True
    return False


def provider_refusals(text):
    """[(label, advice)] for every known provider refusal found in executor output (case-insensitive)."""
    low = (text or "").lower()
    return [(label, advice) for needle, label, advice in PROVIDER_REFUSALS if needle.lower() in low]


def review_refusals(text, executor="opencode", rc=1):
    """provider_refusals over the harness `Error:` lines only (see harness_errors), so a review answer that quotes a
    refusal phrase (from the code under review) is a parse failure, not a refusal (D1)."""
    return provider_refusals("\n".join(l for l in harness_errors(text, executor, rc).splitlines()
                                        if l.strip().lower().startswith("error:")))


def executor_blocked(log_text):
    """The executor's blocking question when the last STATUS line says BLOCKED, else None (ANSI already stripped)."""
    matches = list(STATUS_LINE.finditer(log_text or ""))
    if not matches or matches[-1].group(1) != "BLOCKED":
        return None
    lines = (log_text or "")[matches[-1].start():].splitlines()[1:]    # the lines after the STATUS line
    question, found = "", False
    for line in lines:
        m = QUESTIONS_LINE.match(line) if not found else None
        if m:
            question, found = m.group(1), True
        elif found and (not line.strip() or REPORT_FIELD.match(line)):
            break
        elif found:
            question += " " + line
    question = " ".join(question.split())
    if re.sub(r"[^a-z]", "", question.lower()) in ("", "none"): question = "(no question given)"
    return question[:297] + "..." if len(question) > 300 else question


def norm(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


def tokens(text):
    return set(re.findall(r"[a-z]+|\d+", text.lower()))


def billing(executor, model):
    if executor == "claude":
        return "Claude subscription (implementer subagent)"
    if executor == "planner":
        return "Claude subscription (planning session)"
    if executor == "opencode" or executor == "pi" and model.startswith(("opencode/", "opencode-go/")):
        if model.startswith("opencode-go/"):
            return "OpenCode Go subscription allowance"
        if model.startswith("opencode/") and model.split("#", 1)[0].endswith("-free"):
            return "OpenCode Zen free tier (no credits)"
        return "OpenCode Zen credits" if model.startswith("opencode/") else "provider key configured in OpenCode"
    return f"{executor}'s own login/key"


def try_resolve(target, entries):
    """Map a spoken model name to {name, executor, model, how}; (exit code, message) when unknown or ambiguous."""
    text = clean_executor_name(target)
    key = norm(text)
    if key in ("planner", "me", "self"):
        return {"name": "planner", "executor": "planner", "model": "", "how": "executor"}
    if text in EXECUTORS or text == "claude":           # an executor name wins over an alias such as qwen or kimi
        return {"name": text, "executor": text, "model": "", "how": "executor"}
    for e in entries:
        if any(norm(a) == key for a in e["aliases"]) or norm(e["model"]) == key:
            return {"name": e["aliases"][0], "executor": e["executor"], "model": e["model"], "how": "alias"}
    if "/" in text:
        zen_free = re.match(r"opencode/[^#]*-free(#|$)", text)     # Zen answers pi 429 "Free models work in OpenCode"
        via = "pi" if text.startswith(("opencode/", "opencode-go/")) and not zen_free else "opencode"
        return {"name": text, "executor": via, "model": text, "how": "model id"}
    wanted = tokens(text)
    candidates = []
    for e in entries:
        have = set(tokens(e["model"])) | tokens(e["executor"])
        for alias in e["aliases"]:
            have |= tokens(alias)
        if wanted and wanted <= have:
            extra = len((tokens(e["model"]) | tokens(e["executor"])) - wanted)
            candidates.append((extra, e))
    if candidates:
        candidates.sort(key=lambda c: c[0])
        best = [c[1] for c in candidates if c[0] == candidates[0][0]]
        if len(best) == 1:
            e = best[0]
            return {"name": e["aliases"][0], "executor": e["executor"], "model": e["model"], "how": "closest match"}
        return 4, f"'{target}' is ambiguous: " + ", ".join(e["aliases"][0] for e in best)
    return 4, f"unknown model '{target}'. Known names: " + ", ".join(e["aliases"][0] for e in entries)


def resolve_target(target, entries):
    """try_resolve, exiting on unknown or ambiguous names."""
    res = try_resolve(target, entries)
    if isinstance(res, tuple):
        die(res[1], code=res[0])
    return res


def guard(executor, model):
    """The billing guard (exit 5): a filter on the model id's text (CLAUDE_MODEL), not on the route a harness takes."""
    if executor not in SESSION_EXECUTORS and model and CLAUDE_MODEL.search(model):
        die(f"refusing to run Claude model '{model}' on {executor}: Claude models run only as the "
            "implementer subagent on the Claude subscription", code=5)
    if executor not in SESSION_EXECUTORS and not model:
        die(f"no explicit model for {executor}: name one, add it to models.conf, or set "
            f"{executor}.model in executors.conf (a harness default could bill an unexpected model)", code=5)


def resolve_bin(name, conf):
    candidates = [conf.get(f"{name}.bin"), shutil.which(name)] + DEFAULT_BINS[name]
    for cand in candidates:
        if cand:
            path = Path(os.path.expanduser(cand))
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    return None


def parse_wall(text):
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", text or "")
    if not m:
        die(f"bad --wall value: {text!r} (use e.g. 90s, 30m, 1h)")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2)]


def clean_env():
    return {k: v for k, v in os.environ.items()
            if not k.startswith(SCRUB_PREFIXES) and k not in SCRUB_EXACT}


# An executor inherits only these names (a trailing * ends a prefix) plus the names `<harness>.env` of executors.conf
# lists for it; the defaults cover every variable concord.py sets or reads for that harness.
BASE_ENV = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG", "LC_*", "TZ", "XDG_*")
HARNESS_ENV = {"opencode": ("OPENCODE_*",), "pi": ("PI_*", "OPENCODE_API_KEY"), "qwen": ("QWEN_*", "OPENAI_*", "DASHSCOPE_*"),
               "dsh": ("DSH_*",), "kimi": ("KIMI_*", "MOONSHOT_*")}


def executor_env(executor, conf):
    """The environment an executor starts with: the base names, the harness's names and what `<harness>.env` adds,
    minus the hard-denied names (SCRUB_PREFIXES, SCRUB_EXACT), which go even when `<harness>.env` lists them."""
    allowed = list(BASE_ENV) + list(HARNESS_ENV.get(executor, ())) + (conf.get(f"{executor}.env") or "").replace(",", " ").split()
    return {k: v for k, v in os.environ.items()
            if any(k == a or (a.endswith("*") and k.startswith(a[:-1])) for a in allowed)
            and not k.startswith(SCRUB_PREFIXES) and k not in SCRUB_EXACT}


SANDBOX_EXEC = "/usr/bin/sandbox-exec"
PROFILE = HERE / "opencode.sandbox.sb"      # template; sandbox_cmd renders it per run
# Foreign credential stores the executor never needs: denied so a compromised run cannot read or exfiltrate them.
# Notes from probing a live Go run under the profile (2026-10-23):
#  - OpenCode's OWN creds are NOT denied (service.json, ~/.config/concord-keys): the binary reads them to
#    authenticate to the Go/Zen endpoints, so denying them breaks every run. Their readability to the agent is the
#    limit the ticket already accepts; the stronger fix is the OpenShell pilot.
#  - ~/Library/Keychains IS denied and safe: that is where Claude Code's own OAuth token lives, and OpenCode runs
#    fine without the keychain.
#  - Claude Code's data is denied: its config file (~/.claude.json, which can hold MCP tokens), transcripts
#    (projects/), session state, command history and the Concord install, its temporary folder (other sessions'
#    scratchpads) and the desktop app's folder. An agent that cannot read them neither leaks them nor spends minutes
#    searching them for Concord's source. ~/.claude as a whole is denied to pi only (build_command): OpenCode stops
#    with an error before its first model call when it cannot read that folder (seen again with 2.0.26, 2026-12-09).
SANDBOX_DENY_READ = ("~/.ssh", "~/.aws", "~/.config/gcloud", "~/.config/gh", "~/.gnupg", "~/.docker",
                     "~/Library/Keychains", "~/.netrc", "~/.npmrc", "~/.pypirc", "~/.git-credentials",
                     "~/.cache/huggingface/token", "~/.cache/huggingface/stored_tokens", "~/.kube",
                     "~/.claude.json", "~/.claude/projects", "~/.claude/sessions", "~/.claude/session-data",
                     "~/.claude/history.jsonl", "~/.claude/concord", f"/tmp/claude-{os.getuid()}",
                     "~/Library/Application Support/Claude")


def opencode_dirs():
    """(data, cache, config) of OpenCode, honouring XDG_* the way OpenCode does."""
    home = Path.home()

    def pick(var, fallback):
        base = os.environ.get(var)
        return (Path(base) if base else home / fallback) / "opencode"

    return (pick("XDG_DATA_HOME", ".local/share"), pick("XDG_CACHE_HOME", ".cache"),
            pick("XDG_CONFIG_HOME", ".config"))


KEYPROXY = Path(__file__).with_name("keyproxy.py")      # run as a script in front of a pi command (build_command)


def keyproxy_upstream():
    """The key proxy's default upstream, imported only when a pi command needs it: keyproxy loads http.client and
    http.server, about 40 ms of every dispatcher start."""
    from .keyproxy import UPSTREAM
    return UPSTREAM


CHECK_TIMEOUT_S = 300          # per acceptance, baseline or characterization command (executors.conf: check_timeout)
# A pi extension (build_command writes it into the run's agent folder): pi's bash tool has no default timeout, so a
# call that names none gets check_timeout seconds, the limit of an acceptance command.
PI_BASH_TIMEOUT = """export default function (pi) {
  pi.on("tool_call", (event) => {
    if (event.toolName === "bash" && event.input.timeout == null) event.input.timeout = %d;
  });
}
"""


def key_stores():
    """What a pi run behind the key proxy never reads, so the profile denies it: the OpenCode key file and the stores
    that may hold the same key (pi's own auth.json, OpenCode's auth.json and service.json). An OpenCode run still
    reads OpenCode's own (SANDBOX_DENY_READ's notes)."""
    data, _cache, config = opencode_dirs()
    home = Path.home()
    return (home / ".config" / "concord-keys", home / ".pi" / "agent" / "auth.json", data / "auth.json",
            config / "service.json")


def pi_egress_port(conf, proxied):
    """The key proxy's port when `pi.egress = proxy` limits a pi run's outbound connections to it, chosen now so that
    the profile can name it; None under `pi.egress = open`, the default. Seatbelt filters by address and port, not by
    host name, so the limit is the loopback port of the proxy, which alone reaches the model endpoint."""
    egress = conf.get("pi.egress") or "open"
    if egress == "open":
        return None
    if egress != "proxy":
        die(f"pi.egress = {egress!r} in executors.conf: use open or proxy")
    if not proxied:
        die("pi.egress = proxy limits a pi run's network to the key proxy, which runs only for an opencode/ or "
            "opencode-go/ model with an OpenCode key and pi.key_proxy = yes")
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            return probe.getsockname()[1]
    except OSError as exc:
        die(f"pi.egress = proxy: no free port on 127.0.0.1 for the key proxy ({exc})")


def sandbox_cmd(cmd, repo, run_dir, conf, args, executor, deny=(), egress_port=None):
    """cmd (OpenCode or pi) under sandbox-exec with the Seatbelt profile. The sandbox is off only by name: --no-sandbox,
    CONCORD_NO_SANDBOX=1 or `<executor>.sandbox = no` in executors.conf. Where it cannot apply (sandbox-exec or the
    profile is missing, or sandbox-exec cannot apply, as in a nested sandbox) the launch is refused, never made
    unsandboxed. The on/off state is recorded to run_dir/sandbox.state so the run report and runs.jsonl show whether a
    run was protected. deny: more paths whose reads the profile denies; egress_port: the only port outbound connections
    may reach, on the loopback interface. Only the profile enforces that limit, so a run that asks for it with the
    sandbox off is refused, never launched with open egress."""
    def off(state):
        if egress_port is not None:
            die(f"pi.egress = proxy limits the run's network through the sandbox profile, and the sandbox is {state}: "
                "set pi.egress = open in executors.conf, or run where sandbox-exec applies")
        try:
            (Path(run_dir) / "sandbox.state").write_text(state)
        except OSError:
            pass
        return cmd

    if getattr(args, "no_sandbox", False):
        return off("off (--no-sandbox)")
    if os.environ.get("CONCORD_NO_SANDBOX") == "1":
        return off("off (CONCORD_NO_SANDBOX)")
    if not conf_flag(conf, f"{executor}.sandbox", True):
        return off(f"off ({executor}.sandbox = no)")
    switch = f"set `{executor}.sandbox = no` in executors.conf, or pass --no-sandbox, to run unsandboxed"
    if not os.path.isfile(SANDBOX_EXEC) or not PROFILE.is_file():
        die(f"{executor} not launched: sandbox-exec or its profile is missing; {switch}")
    try:
        probe = subprocess.run([SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"],
                               capture_output=True, timeout=PR_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        probe = None
    if probe is None or probe.returncode != 0:
        die(f"{executor} not launched: sandbox-exec cannot apply here (nested sandbox?); {switch}")
    rendered = render_profile(repo, run_dir, conf, deny, egress_port)
    (Path(run_dir) / "sandbox.state").write_text(
        "on" if egress_port is None else f"on (egress: only the key proxy, 127.0.0.1:{egress_port})")
    return [SANDBOX_EXEC, "-f", str(rendered), *cmd]


def render_profile(repo, run_dir, conf, deny=(), egress_port=None):
    """Render the template to a concrete per-run profile, <run>/sandbox.sb (like dsh.patch.yml), and return its path:
    the {{...}} write-subpaths, the {{READ_DENY}} block (SANDBOX_DENY_READ and `deny`, less an entry that holds the run's
    worktree, git directory or $TMPDIR, then opencode.sandbox_deny) and the {{EGRESS}} block (empty, or the outbound
    limit to egress_port) are substituted, and sandbox-exec loads the rendered copy with -f (no -D params)."""
    data, cache, _config = opencode_dirs()      # config dir stays readable (not writable), so it is not templated
    gitdir = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    values = {"WORKTREE": Path(repo), "OC_DATA": data, "OC_CACHE": cache,
              "TMP": Path(os.environ.get("TMPDIR") or "/tmp"), "GITDIR": Path(gitdir)}
    values = {k: str(v.resolve()) for k, v in values.items()}
    # Concord's own entry that holds the run's folders would lock the run out (a checkout in Claude Code's temporary
    # folder), so it is left out; the owner's opencode.sandbox_deny entries apply as written.
    own = [Path(values[k]) for k in ("WORKTREE", "GITDIR", "TMP")]
    denied = [p for p in [Path(os.path.expanduser(e)) for e in SANDBOX_DENY_READ] + [Path(e) for e in deny]
              if not any(o.is_relative_to(p.resolve()) for o in own)]
    for raw in conf.get("opencode.sandbox_deny", "").split(":"):
        if raw.strip():
            p = Path(raw.strip()).expanduser()
            denied.append(p if p.is_absolute() else Path(repo) / p)
    text = PROFILE.read_text()
    for name, value in values.items():
        text = text.replace("{{" + name + "}}", json.dumps(value))
    text = text.replace("{{READ_DENY}}", "\n".join(
        f"(deny file-read* (subpath {json.dumps(str(p.resolve()))}))" for p in denied))
    text = text.replace("{{EGRESS}}", "" if egress_port is None else
                        f'(deny network-outbound)\n(allow network-outbound (remote ip "localhost:{egress_port}"))')
    rendered = Path(run_dir) / "sandbox.sb"
    rendered.write_text(text)
    return rendered


def build_command(executor, binary, task, contract, model, mode, wall_text, run_dir, conf, repo=None, args=None,
                  deny_edit=()):
    """mode: full (edits + shell), readonly (lint: no edits, no shell). deny_edit: the paths OpenCode's edit tools may
    not write in full mode (the plan and the grading files); they may write every other file."""
    env = executor_env(executor, conf)
    combined = f"{contract}\n\n---\n\n{task}"
    if executor == "qwen":
        approval = {"readonly": "plan"}.get(mode) or conf.get("qwen.approval", "yolo")
        # --safe-mode: no QWEN.md/AGENTS.md, hooks, extensions or MCP from the repo (token cost, noise)
        cmd = [binary, task, "--safe-mode", "--append-system-prompt", contract, "--approval-mode", approval,
               "--max-wall-time", wall_text, "-o", "text", "-m", model]
    elif executor == "opencode":
        if mode == "readonly":
            perm = {"edit": "deny", "bash": "deny", "webfetch": "deny", "external_directory": "deny"}
        else:
            bash_rules = {"*": "allow", **{p: "deny" for p in OPENCODE_BASH_DENY}}
            perm = {"bash": bash_rules, "webfetch": "deny", "external_directory": "deny"}
            if deny_edit:
                # Last matching rule wins: everything first, then the plan and the grading files, which an executor
                # never writes (in_write_scope). Files: is the planner's estimate, not a limit (CONTRACT.md).
                perm["edit"] = {"*": "allow", **{p: "deny" for p in deny_edit}}
        perm.update(OPENCODE_ALWAYS_DENY)
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps({"permission": perm})
        # Tool set stays the verified version; a repo's own opencode.json/.opencode plugins never load.
        env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"
        env["OPENCODE_DISABLE_PROJECT_CONFIG"] = "1"
        # Never auto-load ~/.claude/CLAUDE.md, the repo's CLAUDE.md or .claude/skills: they are written
        # for Claude Code and would be re-sent on every turn. The phase text is already in the message.
        env["OPENCODE_DISABLE_CLAUDE_CODE"] = "1"
        cmd = [binary, "run", "--standalone", "--auto", "--title", f"delegate {run_dir.name}",
               "-m", model, combined]
        cmd = sandbox_cmd(cmd, repo, run_dir, conf, args, executor)
    elif executor == "pi":
        # pi loads no models unless it can write its agent folder and its session folder, and Seatbelt allows $TMPDIR
        # but not the run folder: they live in a temporary folder, and <run>/pi links to the sessions for pi_usage. A
        # second command for the same run (a review's retry) reuses that folder, so pi_usage counts every attempt.
        link = run_dir / "pi"
        if link.is_symlink() and link.resolve().is_dir():
            scratch = link.resolve().parent
        else:
            scratch = Path(tempfile.mkdtemp(prefix="concord-pi-"))
            (scratch / "agent").mkdir()
            (scratch / "sessions").mkdir()
            link.symlink_to(scratch / "sessions")
        agent = scratch / "agent"
        for name in ("models.json", "models-store.json", "settings.json"):      # never auth.json
            if (src := Path.home() / ".pi" / "agent" / name).is_file():
                shutil.copy2(src, agent / name)
        env.update(PI_OFFLINE="1", PI_CODING_AGENT_DIR=str(agent))
        # The OpenCode key (the key file's, else OPENCODE_API_KEY's) stays out of pi's environment: for an OpenCode
        # model the key proxy (keyproxy.py) runs in front of the sandboxed pi, outside the sandbox, and adds the key
        # to pi's model calls. pi.key_proxy = no puts the key into pi's environment instead.
        keyfile = Path.home() / ".config" / "concord-keys" / "opencode.key"
        env_key = env.pop("OPENCODE_API_KEY", None)
        on = conf_flag(conf, "pi.key_proxy", True)
        proxied = on and model.startswith(("opencode/", "opencode-go/")) and (keyfile.is_file() or bool(env_key))
        if not on and (keyfile.is_file() or env_key):
            env["OPENCODE_API_KEY"] = "".join(keyfile.read_text().split()) if keyfile.is_file() else env_key
        (agent / "bash-timeout.js").write_text(
            PI_BASH_TIMEOUT % parse_wall(conf.get("check_timeout") or f"{CHECK_TIMEOUT_S}s"))
        # --no-approve: never execute repo-local .pi/ extension code; --no-context-files: skip AGENTS.md/CLAUDE.md;
        # -e: the bash timeout
        cmd = [binary, "-p", "--session-dir", str(scratch / "sessions"), "--no-approve", "--no-context-files",
               "-e", str(agent / "bash-timeout.js"), "--append-system-prompt", contract,
               "--model", model.replace("#", ":")]
        if mode == "readonly":
            cmd += ["--tools", "read"]
        cmd += ["--", task]
        port = pi_egress_port(conf, proxied)
        deny = (Path.home() / ".claude", *(key_stores() if proxied else ()))       # pi reads nothing in ~/.claude
        cmd = sandbox_cmd(cmd, repo, run_dir, conf, args, executor, deny=deny, egress_port=port)
        if proxied:
            if env_key and not keyfile.is_file():
                env["OPENCODE_API_KEY"] = env_key       # for the proxy, which reads it and removes it from pi's env
            cmd = [sys.executable, "-I", "-B", str(KEYPROXY), "--models", str(agent / "models.json"),
                   "--upstream", conf.get("pi.upstream") or keyproxy_upstream(), "--key-file", str(keyfile),
                   "--port", str(port or 0), "--", *cmd]
    elif executor == "dsh":
        # Sandbox stays workspace-write; approval prompts are disabled so headless runs never stall.
        env["DSH_PERMISSION_MODE"] = conf.get("dsh.permission", "workspace-write")
        provider, _, name = model.rpartition("/")
        patch = run_dir / "dsh.patch.yml"
        patch.write_text(
            "- id: agent-default-model\n  config:\n"
            f"    provider: {json.dumps(provider or 'deepseek-official')}\n"
            f"    model: {json.dumps(name)}\n"
            "- id: approval\n  config:\n"
            f"    policy: {json.dumps(conf.get('dsh.approval', 'never'))}\n")
        cmd = [binary, "--profile", "headless", "--patch", str(patch), combined]
    elif executor == "kimi":
        cmd = [binary, "-p", combined, conf.get("kimi.approval", "--auto"), "-m", model]
    else:
        die(f"unknown executor {executor!r}")
    return cmd, env, combined


def redact_cmd(cmd, contract, combined, task):
    return [f"<{len(a)} chars, see prompt.txt>" if a in (contract, combined, task) else a for a in cmd]


def run_tree(root):
    """{pid: (pgid, rss KiB)} of root's process group and all its descendants (OpenCode and pi start shell commands
    in process groups of their own); None when ps cannot list processes (Claude Code's own sandbox denies it)."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid=,rss="], capture_output=True, text=True,
                             timeout=10, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    rows = {int(r[0]): tuple(map(int, r[1:])) for r in map(str.split, out.splitlines()) if len(r) == 4}
    tree = {p for p, (_, g, _) in rows.items() if root in (p, g)}
    while grown := {p for p, (pp, _, _) in rows.items() if pp in tree} - tree:
        tree |= grown
    return {p: rows[p][1:] for p in tree}


def run_process(cmd, env, cwd, log_path, timeout_s, on_start=None):
    # PWD must match cwd: OpenCode takes its project directory from PWD, so an inherited PWD (the caller's
    # directory) made in-repo absolute paths "external" and pointed relative searches at the wrong tree.
    env = {**env, "PWD": str(cwd)}
    conf = load_conf()
    cap, floor = float(conf.get("mem_cap_mib") or MEM_CAP_MIB), float(conf.get("disk_floor_gib") or DISK_FLOOR_GIB)
    def low_disk():
        free = shutil.disk_usage(cwd).free / 2**30
        return f"free disk {free:.1f} GiB is below the floor of {floor:g} GiB" if free < floor else ""

    start, why = time.time(), low_disk()
    if why:
        Path(log_path).write_text(f"RESOURCE LIMIT: {why}; the run did not start (free disk, re-run; not an attempt)\n")
        return RESOURCE_RC, 0.0

    def on_term(signum, frame):
        raise KeyboardInterrupt                   # SIGTERM (what --abort sends) and SIGHUP unwind through the finally below

    with open(log_path, "wb") as log:
        rc, tree, proc = None, {}, None
        old = {sig: signal.signal(sig, on_term) for sig in (signal.SIGTERM, signal.SIGHUP)}
        try:
            proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
            if on_start:
                on_start(proc.pid)
            while rc is None:
                try:
                    rc = proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    tree = run_tree(proc.pid) if cap else {}
                    if tree is None:
                        log.write(b"\nconcord: memory watchdog off for this run: ps cannot list processes here\n")
                        cap, tree = 0, {}
                    mib = sum(rss for _, rss in tree.values()) / 1024
                    why = f"memory {mib:,.0f} MiB is above the cap of {cap:,.0f} MiB" if cap and mib > cap else low_disk()
                    if why or time.time() - start > timeout_s:
                        for sig in (signal.SIGTERM, signal.SIGKILL):     # every group of the tree; 30 s to exit on TERM
                            for group in ({proc.pid} | {g for g, _ in tree.values()}) - {0, 1, os.getpgrp()}:
                                with contextlib.suppress(ProcessLookupError, PermissionError):
                                    os.killpg(group, sig)
                            with contextlib.suppress(subprocess.TimeoutExpired):
                                proc.wait(timeout=30)
                        rc = RESOURCE_RC if why else 124
        finally:
            # Every way out (the end, the wall limit, the watchdog, an exception, an interrupt or --abort): the executor's
            # groups and what they left behind die and the child is reaped before the caller releases the run's lock.
            for sig in old:
                signal.signal(sig, signal.SIG_IGN)
            if proc is not None:
                for group in ({proc.pid} | {g for g, _ in tree.values()}) - {0, 1, os.getpgrp()}:
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(group, signal.SIGKILL)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=30)
            forget_git_layout()                   # the child may have made, moved or removed a worktree
            for sig, handler in old.items():
                signal.signal(sig, handler)
        if why:
            log.write(f"\nRESOURCE LIMIT: {why}; the run was stopped (FAIL EXECUTOR, or PLAN_GAP if it needs more)\n".encode())
    return rc, time.time() - start


TAIL_BYTES = 256 * 1024        # read from the end of a log for its tail: a long line can shorten the tail, never the read


def tail(path, n=60):
    """The last `n` lines of a log, read from its last TAIL_BYTES only (a log can be far larger than memory needs)."""
    with open(path, "rb") as fh:
        fh.seek(max(0, os.fstat(fh.fileno()).st_size - TAIL_BYTES))
        data = fh.read(TAIL_BYTES)
    text = ANSI.sub("", data.decode("utf-8", "replace"))
    return "\n".join(line.rstrip() for line in text.splitlines()[-n:])


def _kill_group(proc):
    """SIGKILL the child's process group; a group that is already gone is not an error."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


OPENCODE_DB = Path("~/.local/share/opencode/opencode.db").expanduser()


def opencode_usage(run_id):
    """Exact tokens and cost of an OpenCode run from OpenCode's own SQLite store (the session is titled
    'delegate <run-id>'), or None. Read-only; any failure returns None because the figure is informational."""
    if not OPENCODE_DB.is_file():
        return None
    try:
        import sqlite3
        con = sqlite3.connect(f"file:{OPENCODE_DB}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "select cost, tokens_input, tokens_output, tokens_reasoning, tokens_cache_read, tokens_cache_write "
                "from session_v2 where title = ? order by time_created desc limit 1", (f"delegate {run_id}",)).fetchone()
        finally:
            con.close()
    except Exception:
        return None
    if not row:
        return None
    cost, inp, out, reasoning, cache_r, cache_w = [x or 0 for x in row]
    return {"cost_usd": round(float(cost), 6), "input": int(inp), "output": int(out), "reasoning": int(reasoning),
            "cache_read": int(cache_r), "cache_write": int(cache_w),
            "total": int(inp + out + reasoning + cache_r + cache_w)}


def pi_usage(run_dir):
    """opencode_usage's dict, summed over the usage records in pi's session files (<run>/pi), or None without any: those of
    the messages, and those of the `compaction` and `branch_summary` entries, which pi's own totals include. A record counts
    whole or not at all. `events` counts the usable records, `incomplete` the invalid ones and the lines that are no JSON,
    `missing` the assistant messages without one. When a record is incomplete or missing, the cost and the total are unknown
    (None), the sums hold the usable part, and `cost_at_least` is its cost."""
    t = dict.fromkeys(("cost_usd", "input", "output", "cache_read", "cache_write"), 0)
    n = dict.fromkeys(("events", "incomplete", "missing"), 0)
    for f in (Path(run_dir) / "pi").glob("*.jsonl"):
        for line in filter(None, f.read_text(errors="replace").split("\n")):      # a JSON text may hold U+2028 as it is
            try:
                entry = json.loads(line)
                holder = entry if entry.get("type") in ("compaction", "branch_summary") else entry.get("message") or {}
                u = holder.get("usage")
                if u is None:
                    n["missing"] += holder.get("role") == "assistant"
                    continue
                record = (u["cost"]["total"], u["input"], u["output"], u["cacheRead"], u["cacheWrite"])
                if not all(type(v) in (int, float) and 0 <= v < math.inf for v in record):
                    raise ValueError(record)
            except (ValueError, KeyError, TypeError, AttributeError):
                n["incomplete"] += 1
                continue
            t = {k: t[k] + v for k, v in zip(t, record)}
            n["events"] += 1
    if not any(n.values()):
        return None
    cost, tokens = round(t["cost_usd"], 6), t["input"] + t["output"] + t["cache_read"] + t["cache_write"]
    if n["incomplete"] or n["missing"]:
        return {**t, **n, "cost_usd": None, "reasoning": 0, "total": None, "cost_at_least": cost}
    return {**t, **n, "cost_usd": cost, "reasoning": 0, "total": tokens}


def tool_calls_from_messages(rows):
    """Pure: count tool items and collect webfetch hosts from decoded session_message.data dicts.
    Each row has a content[] list; a tool item is {"type": "tool", "tool"|"name": ..., "state": {"input": ...}}.
    Every level is type-guarded and a malformed URL is skipped, so a malformed store can never raise here."""
    calls, hosts = 0, set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        content = row.get("content")
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "tool":
                continue
            calls += 1
            if (item.get("tool") or item.get("name")) != "webfetch":
                continue
            state = item.get("state")
            inp = state.get("input") if isinstance(state, dict) else None
            url = inp.get("url") if isinstance(inp, dict) else None
            if not isinstance(url, str):
                continue
            try:
                host = urllib.parse.urlparse(url).hostname
            except ValueError:
                continue
            if host and host.isprintable():
                hosts.add(host)
    return {"tool_calls": calls, "webfetch_attempts": sorted(hosts)}


def opencode_tool_calls(run_id):
    """Tool calls and denied-webfetch hosts of an OpenCode run from its own SQLite store (session titled
    'delegate <run-id>'), or None. Read-only; any failure returns None because the figure is informational."""
    if not OPENCODE_DB.is_file():
        return None
    try:
        import sqlite3
        con = sqlite3.connect(f"file:{OPENCODE_DB}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute("select id from session_v2 where title = ? order by time_created desc limit 1",
                              (f"delegate {run_id}",)).fetchone()
            if not row:
                return None
            rows = [json.loads(data) for (data,) in con.execute(
                "select data from session_message where session_id = ? order by seq", (row[0],))]
        finally:
            con.close()
        return tool_calls_from_messages(rows)
    except Exception:
        return None


def fmt_k(n):
    return f"{n / 1000:.1f}k" if n >= 1000 else str(int(n))


def usage_line(usage, model="", tool_calls=None):
    """The report's line for a usage record. An uncertain one (pi_usage) says `at least` with its counts, or `unknown` when
    none of its records was usable."""
    at_least, counts, total, usd = "", "", usage["total"], usage["cost_usd"]
    if total is None:
        counts = (f"usage records: {usage['events']} usable, {usage['incomplete']} incomplete, "
                  f"{usage['missing']} missing")
        if not usage["events"]:
            return f"usage: unknown ({counts})"
        at_least, counts, usd = "at least ", f"; {counts}", usage["cost_at_least"]
        total = sum(usage[k] for k in ("input", "output", "cache_read", "cache_write"))
    cost = (f"{at_least}${usd:.4f} of Go allowance at official prices (not charged to credits)"
            if model.startswith("opencode-go/") else f"cost {at_least}${usd:.4f} (OpenCode's own accounting)")
    line = (f"usage: {at_least}{fmt_k(total)} tokens (in {fmt_k(usage['input'])}, out {fmt_k(usage['output'])}, "
            f"reasoning {fmt_k(usage['reasoning'])}, cache read {fmt_k(usage['cache_read'])}), {cost}{counts}")
    return line + (f", tool calls {tool_calls}" if tool_calls is not None else "")


def executor_tokens(log_path):
    """Fallback for harnesses without a usage store: largest token count on a short usage-style line of the output
    ("tokens: 44,210", "44.2k tokens"), or None. Code-like lines are skipped; values under 500 ignored. Heuristic."""
    try:
        text = ANSI.sub("", log_path.read_bytes().decode("utf-8", "replace"))
    except OSError:
        return None
    best = None
    for line in text.splitlines():
        s = line.strip()
        if not (8 <= len(s) <= 120) or "token" not in s.lower() or any(c in s for c in "=();{}[]"):
            continue
        for m in re.finditer(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*([kKmM]?)(?![\w.])", s):
            try:
                value = float(m.group(1).replace(",", "")) * {"": 1, "k": 1e3, "m": 1e6}[m.group(2).lower()]
            except (ValueError, KeyError):
                continue
            if value >= 500:
                best = max(best or 0, int(value))
    return best
