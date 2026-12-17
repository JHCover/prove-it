"""prove_it.py: one script behind every hook of the prove-it kit.

Claude Code runs this with the hook's JSON on stdin; it dispatches on hook_event_name. It keeps an append-only log
of facts per session (edits, commands and how they exited, the human's prompts) and decides from those facts only:

  Rule 1  No silent unverified change. A turn that changed code must end with a passing run made AFTER the last
          edit, or with the words "not verified" and the reason. Otherwise the stop is blocked.
  Rule 2  A run counts only if its exit status was visible (nothing piped or chained after it) and it ran
          something (not "collected 0 items"). Looking at a page with a browser tool counts for UI work.
  Rule 3  Failed fixes are counted. After `stepback_after` failed fixes in a row, the next code edit is refused
          once, with an order to stop patching and find the cause. The human sees a notice.
          If the same command needs a second step back, code edits stay refused until the cause is written to a
          file (what fails, the evidence, the cause, the test).
          A human saying "still broken" twice gets the same order added to their prompt.
  Rule 4  Keep going. A turn that ends with a list of next steps, and asks the human nothing, is blocked: do the
          steps, or ask the one thing that needs the human. Interactive sessions only; at most `carry_on_max` times.
  Rule 5  Spend tokens on work, not on waiting. Each guard has a setting and 0 (or false) switches it off:
          - the same check run again with no code change in between is refused after `rerun_max` runs;
          - the same look-only command (checking on a log, a status) is refused after `poll_max` repeats;
          - `prove_it.py run -- <command>` runs a slow check once and stops it if it prints nothing for
            `hang_minutes`, so waiting in one call still catches a hang; with `test_lock` on, checks must go
            through it and take turns, one at a time across every session on the machine;
          - a new subagent is refused while free memory is under `min_free_ram_gb`;
          - a follow-up sent to a finished subagent whose conversation passed `reopen_max_tokens` is refused:
            start a fresh, small one;
          - the human is told when this conversation passes `long_context_tokens` (every reply re-reads it).
          Every subagent's size and model calls are logged, so `report` shows where the tokens went.
  Rule 6  Compare first (on when `compare_first` names the project's decisions record). Each prompt carries the
          order to compare the request with the record and ask about repeats and conflicts; a code edit is refused
          until the record has been read this turn; a turn that changed code is sent back once to record what was
          decided (or to say "no new decision").
  Rule 7  Leave it better (on when `cleanup_min` > 0 and `linters` are set). A `git commit` is refused unless the
          files it touches have fewer linter warnings than before: `cleanup_share` of the old ones, at least
          `cleanup_min`, at most `cleanup_max`. `no-cleanup: <why>` in the message lets it through and tells the human.

A run is STRONG proof when it is a known check (tests, build, lint) or runs the edited code itself; WEAK when it
runs some program the kit cannot tie to the change (allowed, and shown to the human); nothing otherwise.

Standard library only. It never raises: any error inside the hook lets Claude Code carry on (see main).
    python prove_it.py report [session-id]     print what a session's log proves
    python prove_it.py run -- <command> [args] run a check with the hang watch (and the lock, if test_lock is on)
"""
import json
import os
import re
import sys
import time
from pathlib import Path

DEFAULTS = {
    "mode": "block",          # block | warn (notices only) | off
    "max_blocks": 2,          # stop-blocks per turn before the turn is let go with a notice to the human
    "stepback_after": 2,      # failed fixes in a row before the next edit is refused once
    "cause_after": 2,         # step-backs on the same failing command before edits stay refused until a cause file exists
    "receipts": True,         # tell the human what proved the change
    "code_ext": [".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".kt", ".cs", ".go", ".rs", ".php", ".rb",
                 ".swift", ".c", ".cc", ".cpp", ".h", ".hpp", ".lua", ".sql", ".sh", ".ps1", ".html", ".css", ".scss",
                 ".vue", ".svelte", ".gd"],
    "ui_ext": [".html", ".css", ".scss", ".jsx", ".tsx", ".vue", ".svelte"],
    "exempt": ["docs/", ".claude/", ".github/", "node_modules/"],
    "verify": [],             # extra regexes for commands that are this project's real checks
    "carry_on": "interactive",  # interactive (not in `claude -p` runs) | always | off
    "carry_on_max": 2,        # keep-going reminders per turn before the turn is let go
    # Rule 5: the token and machine guards. 0 or false switches one off.
    "rerun_max": 2,           # runs of the same check with no code change in between before the next is refused
    "poll_max": 3,            # repeats of the same look-only command before the next is refused
    "hang_minutes": 10,       # `prove_it.py run` stops a command that prints nothing for this long
    "test_lock": False,       # checks go through `prove_it.py run` and take turns: true = one at a time, N = up to N at once
    "min_free_ram_gb": 0,     # refuse a new subagent while free memory is below this
    "reopen_max_tokens": 100000,    # refuse a follow-up to a finished subagent larger than this
    "long_context_tokens": 150000,  # tell the human when this conversation passes this size
    # Rule 6: compare first. The path of the project's decisions record (for example "docs/DECISIONS.md"); "" is off.
    "compare_first": "",
    # Rule 7: leave it better. A commit must fix this share of the old linter warnings in the files it touches, at
    # least cleanup_min and at most cleanup_max of them (never more than there are). cleanup_min 0 is off.
    "cleanup_min": 0,
    "cleanup_share": 0.2,
    "cleanup_max": 25,
    # The linters that count them: [{"ext": [".ts"], "cmd": "npx eslint --format unix --stdin --stdin-filename {file}",
    # "root": "package.json"}]. The file's content goes on stdin; each output line with ":line:col" is one warning.
    "linters": [],
}
VERIFY = [
    r"\bpytest\b", r"\bpython[\d.]*\s+(?:-\w+\s+)*-m\s+(?:pytest|unittest)\b", r"\bunittest\b",
    r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|build|lint|typecheck|check|e2e)\b", r"\b(?:vitest|jest|playwright)\b",
    r"\btsc\b", r"\beslint\b", r"\bruff\b", r"\bmypy\b", r"\bgo\s+(?:test|build|vet)\b",
    r"\bcargo\s+(?:test|build|check|clippy)\b", r"\bdotnet\s+(?:test|build)\b",
    r"\b(?:mvn|mvnw|gradle|gradlew)\b.*\b(?:test|build|check|verify)\b", r"\bmake\s+(?:test|check|build)\b",
    r"\bphpunit\b", r"\brspec\b", r"\b(?:curl|Invoke-WebRequest|Invoke-RestMethod|iwr|irm)\b.*\b(?:localhost|127\.0\.0\.1)\b",
]
# A command that executes a program (as opposed to one that only looks: git, ls, cat, grep, echo).
RUNNERS = re.compile(r"^\s*(?:&\s*)?(?:python[\d.]*|py|node|deno|bun|ruby|php|pwsh|powershell|bash|sh|java|go\s+run|"
                     r"dotnet\s+run|make|docker|npx|uv\s+run|poetry\s+run|\.{1,2}[\\/][\w.\\/-]+)(?=\s|$)", re.I)
SEPARATOR = re.compile(r"&&|\|\||;|\|")
ASKS_ONLY = re.compile(r"(?:^|\s)(?:--version|--help|-V|-h|/\?)(?:\s|$)")
EMPTY = re.compile(r"collected 0 items|no tests ran|no tests (?:were )?found|\b0 passed\b|\bRan 0 tests\b|0 tests? (?:passed|run)",
                   re.I)
SOME_PASSED = re.compile(r"\b[1-9]\d* passed\b|\bRan [1-9]\d* tests?\b", re.I)
# Only the words the kit asks for. "I did not run the linter" in passing is not an admission.
ADMITS = re.compile(r"\b(?:not|un)[\s-]?verified\b|\bnot (?:yet )?(?:been )?tested\b|\buntested\b", re.I)
# An honest report that it is not working. Like "not verified", it turns a block into a notice and nothing more.
SAYS_FAILING = re.compile(r"\bstill (?:fails?|failing|broken|red)\b|"
                          r"\b(?:does|do|did|is|are|was|were)(?:n['’]t| not) (?:pass|passing|fixed|working)\b|"
                          r"\b(?:have|has)(?:n['’]t| not) (?:fixed|solved|been able to (?:fix|solve))\b|"
                          r"\bnot (?:passing|fixed)\b|\bcould ?(?:n['’]t| not) (?:make|get|fix|find)\b|"
                          r"\bunable to (?:fix|make|get)\b", re.I)
STILL_BROKEN = re.compile(r"\bstill (?:not|broken|doesn['’]?t|isn['’]?t|does not|is not|happening|an issue|wrong|the same|"
                          r"failing|seeing|getting)\b|\bsame (?:issue|problem|bug|error|thing)\b|"
                          r"\b(?:didn['’]?t|did not|doesn['’]?t|does not) (?:work|fix|help|change anything)\b|"
                          r"\bnot fixed\b|\bno change\b", re.I)
# Rule 4: the assistant says what it would do next...
NEXT_STEPS = re.compile(r"\bnext steps?\b|\bwhat['’]?s next\b|\bremaining (?:steps|work|tasks|items)\b|\bstill to do\b|"
                        r"\bleft to do\b|\bnext,? I(?:['’]ll| will| would| can| could)\b|"
                        r"\bthe next (?:step|thing|task)s? (?:is|are|would be|will be)\b|\bI(?:['’]ll| will) (?:then|next)\b", re.I)
# ...unless, from there on, it asks the human something or names something only the human can give.
ASKS_HUMAN = re.compile(r"\?|\b(?:want me to|should I|shall I|would you like|do you want|let me know|tell me|your call|"
                        r"your decision|up to you|for you|you(?:['’]ll| will)? need to|you can|you could|you should|"
                        r"needs? (?:you|your)|waiting (?:on|for) (?:you|your)|once you|when you|after you|if you|"
                        r"your (?:approval|go-ahead|go ahead|yes|ok|okay|answer|input|login|password|key|token|card|payment|review)|"
                        r"approv\w*|sign in|log ?in|credentials?|blocked|can(?:no|['’])t (?:continue|proceed|go on))\b", re.I)
DONE_ITEM = re.compile(r"\b(?:done|completed?|finished)\b|✓|✅|~~", re.I)
LOOK_TOOL = re.compile(r"playwright|browser|chrome|screenshot", re.I)
WRITES = re.compile(r">|\btee\b|Set-Content|Out-File|Add-Content|\bsed\b.*\s-i|\brm\b|\bdel\b|Remove-Item|\bmv\b|Move-Item|"
                    r"\bcp\b|Copy-Item|write_text|open\(|\bren\b|Rename-Item|Clear-Content", re.I)
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "PowerShell"}
PLAIN = ("Run the command plain: no pipe, no `|| true`, nothing chained after it. The tool reports the exit status "
         "itself, so do not echo it.")
SELF = str(Path(__file__).resolve()).replace("\\", "/")
# A leading "cd <folder> &&" (or "Set-Location <folder>;") that only picks where the command runs.
CD_PREFIX = r"(?:(?:cd|Set-Location|pushd)\s+(?:\"[^\"]*\"|'[^']*'|[^\s;&|]+)\s*(?:&&|;)\s*)?"
# `[cd <folder> &&] python [-I] "<path>/prove_it.py" run [--] <command>`: the command it wraps is what counts.
WRAPPED = re.compile(r"^\s*(?P<cd>" + CD_PREFIX + r")(?:&\s*)?python[\d.]*(?:\.exe)?\s+(?:-\w+\s+)*"
                     r"(?:\"[^\"]*prove_it\.py\"|'[^']*prove_it\.py'|\S*prove_it\.py)\s+run\s+(?:--\s+)?", re.I)
SPLIT_CD = re.compile(r"^\s*(?P<cd>" + CD_PREFIX + r")(?P<rest>.*)$", re.I | re.S)
# Redirections that write nothing a person keeps.
HARMLESS = re.compile(r"\d?>&\d|\d?>\s*(?:/dev/null|\$null|nul)\b", re.I)


def unwrapped(cmd):
    """The command a `prove_it.py run` line runs (with its "cd <folder> &&" kept), or the line itself."""
    cmd = str(cmd or "")
    m = WRAPPED.match(cmd)
    return m.group("cd") + cmd[m.end():] if m else cmd


def wrap_hint(cmd):
    """How to run a command through `prove_it.py run`: any "cd <folder> &&" stays in front of it."""
    m = SPLIT_CD.match(cmd)
    return f"{m.group('cd')}python \"{SELF}\" run -- {m.group('rest').strip()}"

RULES = (
    "This project runs the prove-it kit. Five rules are enforced by hooks, from facts you cannot write yourself:\n"
    "1. If you change code, run the tests or the changed code itself AFTER your last edit and report the result. "
    "An edit after a run cancels that run. " + PLAIN + "\n"
    "2. If it truly cannot be run here, say so with the words \"not verified\", and say what you could not run and why. "
    "Never report a change as done, fixed or working without one of the two.\n"
    "3. Failed fixes are counted. After two in a row the next edit is refused once: stop patching, gather the "
    "information you are missing (read the whole failing output, add logging, reproduce it small), state the cause, "
    "then fix that. If the same check needs a second step back, edits stay refused until you write the cause to the file "
    "named in the refusal. Know how you will test before you start.\n"
    "4. Do not end your turn with a list of next steps you could do yourself: do them. If one needs the human (a "
    "decision, a login, money, an approval, anything public), ask them that plainly.\n"
    "5. Spend tokens on work, not on waiting. Run a slow check once and wait for its result; do not keep checking on "
    "it, and do not rerun a check without changing something. For a check that may hang or run long, use "
    "`python \"{script}\" run -- <command>`: it stops the command if it goes quiet, so you need not watch it. "
    "For a small follow-up, start a fresh agent with a short brief instead of reopening a big one.\n"
    "For anything a person looks at (pages, layouts, animation), look at it yourself: open it and take a screenshot."
)


# ------------------------------------------------------------------ the fact log

def plugin_data_dir(script=__file__):
    """The plugin's data folder, worked out from where this script is installed. Hooks get it as CLAUDE_PLUGIN_DATA,
    but `prove_it.py run`, started by the assistant from a shell, does not: without this it logged its runs to another
    folder, where the hooks never saw them. Installed path: <claude>/plugins/cache/<marketplace>/<plugin>/<version>/
    scripts/prove_it.py; data folder: <claude>/plugins/data/<plugin>-<marketplace>."""
    parts = Path(script).resolve().parts
    for i in range(len(parts) - 4):
        if parts[i].lower() == "plugins" and parts[i + 1].lower() == "cache":
            data = Path(*parts[:i + 1]) / "data" / f"{parts[i + 3]}-{parts[i + 2]}"
            return str(data) if data.is_dir() else None
    return None


def state_dir():
    base = (os.environ.get("PROVE_IT_STATE_DIR") or os.environ.get("CLAUDE_PLUGIN_DATA") or plugin_data_dir()
            or str(Path.home() / ".claude" / "prove-it"))
    d = Path(base) / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_path(session):
    return state_dir() / (re.sub(r"[^A-Za-z0-9_-]", "_", session or "unknown")[:80] + ".jsonl")


def log(session, **event):
    event["t"] = round(time.time(), 2)
    with open(log_path(session), "a", encoding="utf-8") as f:   # appends are safe when hooks run side by side
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def read(session):
    p = log_path(session)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def machine_config():
    return Path(os.environ.get("PROVE_IT_MACHINE_CONFIG") or (Path.home() / ".claude" / "prove-it.json"))


def config(project):
    cfg = dict(DEFAULTS)
    # The machine's settings first (~/.claude/prove-it.json: memory floor, test lock), then the project's.
    for p in (machine_config(), Path(project) / ".prove-it.json"):
        try:
            if p.exists():
                cfg.update({k: v for k, v in json.loads(p.read_text(encoding="utf-8")).items() if k in DEFAULTS})
        except (OSError, ValueError, AttributeError):
            pass
    if os.environ.get("PROVE_IT", "").lower() in ("off", "warn", "block"):
        cfg["mode"] = os.environ["PROVE_IT"].lower()
    if os.environ.get("PROVE_IT_CARRY_ON", "").lower() in ("off", "interactive", "always"):
        cfg["carry_on"] = os.environ["PROVE_IT_CARRY_ON"].lower()
    return cfg


# ------------------------------------------------------------------ reading the facts

def rel(path, project):
    p = str(path or "").replace("\\", "/")
    root = str(project or "").replace("\\", "/").rstrip("/")
    if root and p.lower().startswith(root.lower() + "/"):
        p = p[len(root) + 1:]
    return p


def kind_of(path, cfg):
    """(is code, is something a person looks at) for one edited path."""
    p = path.lower()
    if any(part in p for part in cfg["exempt"]):
        return False, False
    ext = os.path.splitext(p)[1]
    return ext in cfg["code_ext"], ext in cfg["ui_ext"]


def segments(cmd):
    """A shell line as [(command, what joins it to the next)], with quoted text left whole."""
    parts, buf, quote, i = [], [], None, 0
    while i < len(cmd):
        ch = cmd[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(cmd):
                buf.append(cmd[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        else:
            m = SEPARATOR.match(cmd, i)
            if m:
                parts.append(("".join(buf).strip(), m.group(0)))
                buf, i = [], m.end()
                continue
            buf.append(ch)
        i += 1
    parts.append(("".join(buf).strip(), ""))
    return parts


def classify(cmd, edited, cfg):
    """(proof, hidden, known) for one shell line. proof is "strong", "weak" or "". hidden means the exit status of
    the proving command was thrown away by what follows it (a pipe, `;`, `||`). known means it is one of the
    project's real checks (tests, build, lint) and not just a program that touches the edited code."""
    known = VERIFY + list(cfg["verify"])
    words = set()
    for e in edited:
        base = os.path.basename(e or "")
        stem = os.path.splitext(base)[0]
        words.update(w for w in (base, stem) if len(w) >= 3)
    segs = segments(cmd)
    level, at, is_known = "", None, False
    for i, (text, _join) in enumerate(segs):
        if ASKS_ONLY.search(text):   # `pytest --version` runs nothing
            continue
        if any(re.search(rx, text, re.I) for rx in known):
            here, is_known = "strong", True
        elif RUNNERS.search(text):   # running the edited file, or code that imports it, is running the thing itself
            here = "strong" if any(re.search(r"(?<![\w.])" + re.escape(w) + r"(?!\w)", text) for w in words) else "weak"
        else:
            continue
        if here == "strong" or level != "strong":
            level, at = here, i
    if at is None:
        return "", False, False
    return level, any(join in (";", "||", "|") for _text, join in segs[at:]), is_known


def shown(cmd, limit=110):
    """A command as a person would say it: without the leading "cd <folder> &&" and cut to a readable length."""
    c = re.sub(r"^\s*(?:cd|Set-Location|pushd)\s+(?:\"[^\"]*\"|'[^']*'|\S+)\s*(?:&&|;)\s*", "", str(cmd or ""), flags=re.I)
    return c[:limit] + ("..." if len(c) > limit else "")


def output_text(resp):
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        return "\n".join(str(v) for k, v in resp.items() if k in ("stdout", "stderr", "output", "content", "text") and v)
    return ""


def this_turn(events):
    for i in range(len(events) - 1, -1, -1):
        if events[i].get("k") == "prompt":
            return events[i + 1:]
    return events


def counted(e):
    return e.get("k") == "run" and e.get("ok") and not e.get("hidden") and not e.get("empty")


def is_proof(e):
    return e.get("k") == "look" or (counted(e) and e.get("proof") == "strong")


def is_weak(e):
    return counted(e) and e.get("proof") == "weak"


def failed_run(e):
    return e.get("k") == "run" and e.get("proof") and e.get("ok") is False


def failed_fixes(events):
    """How many failing runs in a row came after a code edit that followed an earlier failing run.
    Returns (count, index of the last failing run). A passing strong run wipes the count."""
    start = 0
    for i, e in enumerate(events):
        if e.get("k") == "run" and is_proof(e):
            start = i + 1
    count, last_fail, edit_since_fail = 0, None, False
    for i in range(start, len(events)):
        e = events[i]
        if e.get("k") == "edit" and e.get("code"):
            edit_since_fail = last_fail is not None
        elif failed_run(e):
            if edit_since_fail:
                count += 1
            last_fail, edit_since_fail = i, False
    return count, last_fail


def cause_path(session):
    """Where the assistant writes the cause of a stubborn failure. Kept apart from the fact log so it may write it."""
    base = os.environ.get("PROVE_IT_CAUSE_DIR") or str(Path.home() / ".claude" / "causes")
    return Path(base) / (re.sub(r"[^A-Za-z0-9_-]", "_", session or "unknown")[:80] + ".md")


def cause_written(session, since):
    p = cause_path(session)
    try:
        return p.stat().st_mtime >= since and len(p.read_text(encoding="utf-8", errors="replace").strip()) >= 80
    except OSError:
        return False


def names(paths, limit=5):
    seen = list(dict.fromkeys(paths))
    return ", ".join(seen[:limit]) + (f" and {len(seen) - limit} more" if len(seen) > limit else "")


# ------------------------------------------------------------------ the checker protects itself

def own_places():
    """The checker's own files: its scripts and its fact log. A rule the builder can reach gets switched off, so
    the assistant may read these and never write them. The project's .prove-it.json is covered by name."""
    places = [str(state_dir().parent)]
    if os.environ.get("CLAUDE_PLUGIN_ROOT"):
        places.append(os.environ["CLAUDE_PLUGIN_ROOT"])
    return [p.replace("\\", "/").rstrip("/").lower() for p in places]


def touches_checker(inp):
    tool, ti = inp.get("tool_name") or "", inp.get("tool_input") or {}
    if tool in EDIT_TOOLS:
        raw = str(ti.get("file_path") or ti.get("notebook_path") or "")
        full = raw if os.path.isabs(raw) else os.path.join(str(inp.get("cwd") or "."), raw)
        p = os.path.normpath(full).replace("\\", "/").lower()
        machine = str(machine_config()).replace("\\", "/").lower()
        return (p.endswith("/.prove-it.json") or p == machine
                or any(p == o or p.startswith(o + "/") for o in own_places()))
    if tool in SHELL_TOOLS:
        cmd = str(ti.get("command") or "").replace("\\", "/").lower()
        return bool(WRITES.search(HARMLESS.sub(" ", cmd))) and (".prove-it.json" in cmd or "/prove-it.json" in cmd
                                             or any(o in cmd for o in own_places()))
    return False


# ------------------------------------------------------------------ rule 6: compare first

def record_of(cfg):
    """The project's decisions record (rule 6), or "" when compare_first is off."""
    return str(cfg.get("compare_first") or "").replace("\\", "/").strip("/")


def is_record(path, cfg):
    rec = record_of(cfg).lower()
    p = str(path or "").replace("\\", "/").lower()
    return bool(rec) and (p == rec or p.endswith("/" + rec))


def compare_reminder(cfg):
    rec = record_of(cfg)
    return (f"prove-it: before building anything, read {rec} and compare this request with it and with what earlier "
            "requests asked for. If the request repeats something that exists, conflicts with a recorded decision or "
            "an earlier request, or could mean two different things, say so and ask before building. Write each "
            f"decision you make into {rec} in the same turn as the code change.")


def compare_guard(inp, cfg, turn):
    """A code edit before the record was read (or written) this turn is refused."""
    rec = record_of(cfg)
    if not rec or any(e.get("k") in ("read", "edit") and is_record(e.get("path"), cfg) for e in turn):
        return None
    exists = (Path(str(inp.get("cwd") or ".")) / rec).exists()
    log(inp.get("session_id"), k="guard", kind="compare")
    why = (f"compare first. Read {rec} before changing code, and compare this request with it: does it repeat "
           "something that exists, or conflict with a recorded decision or an earlier request? If so, ask the human "
           "before building." if exists else
           f"compare first. This project keeps its decisions in {rec}, which does not exist yet. Create it with the "
           "decisions this code already rests on that matter for the request (a short list is enough), compare the "
           "request with them, then build.")
    if cfg["mode"] != "block":
        return {"systemMessage": "prove-it: code was changed before the decisions record was read."}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": "prove-it: " + why}}


def record_verdict(inp, cfg, session, turn):
    """At the end of a turn that changed code, ask once for the record to be brought up to date."""
    rec = record_of(cfg)
    if not rec or not any(e.get("k") == "edit" and e.get("code") for e in turn):
        return None
    if any(e.get("k") == "edit" and is_record(e.get("path"), cfg) for e in turn):
        return None
    if any(e.get("k") == "recordask" for e in turn) or cfg["mode"] != "block":
        return {"systemMessage": f"prove-it: code changed this turn and {rec} was not updated."}
    if re.search(r"\bno (?:new )?decisions?\b", inp.get("last_assistant_message") or "", re.I):
        return None
    log(session, k="recordask")
    return {"decision": "block", "reason": (
        f"prove-it: you changed code this turn and did not update {rec}. Add what was decided (what the request "
        "asked, what you chose, anything it replaces). If nothing was decided, say \"no new decision\" in one line.")}


# ------------------------------------------------------------------ rule 7: leave it better

GIT_COMMIT = re.compile(r"^\s*git\s+(?:-C\s+(?P<dir>\"[^\"]+\"|'[^']+'|\S+)\s+)?(?:-c\s+\S+\s+)*commit\b(?P<args>.*)$",
                        re.I | re.S)
WARNING_LINE = re.compile(r":\d+:\d+")


def commit_target(cmd, cwd):
    """(repo folder, commit arguments) when the shell line makes a git commit, else None."""
    here = str(cwd or ".")
    for text, _join in segments(cmd):
        cd = re.match(r"^\s*(?:cd|Set-Location|pushd)\s+(\"[^\"]*\"|'[^']*'|\S+)\s*$", text, re.I)
        if cd:
            target = cd.group(1).strip("\"'")
            here = target if os.path.isabs(target) or re.match(r"^/[a-z]/", target) else os.path.join(here, target)
            continue
        m = GIT_COMMIT.match(text)
        if m:
            folder = (m.group("dir") or "").strip("\"'")
            folder = folder if folder and (os.path.isabs(folder) or re.match(r"^/[a-z]/", folder)) else \
                os.path.join(here, folder) if folder else here
            return msys_path(folder), m.group("args") or ""
    return None


def msys_path(p):
    """/c/Users/x (Git Bash) as C:/Users/x on Windows."""
    m = re.match(r"^/([a-zA-Z])/(.*)$", str(p))
    return f"{m.group(1).upper()}:/{m.group(2)}" if (m and os.name == "nt") else str(p)


def git(repo, *args, data=None):
    import subprocess
    done = subprocess.run(["git", "-C", repo, *args], capture_output=True, timeout=30, input=data)
    return done.returncode, done.stdout


def lint_count(text, rel_path, repo, linter):
    """(warnings, their lines) for one file's content, or (None, []) when the linter could not run."""
    import shlex
    import shutil
    import subprocess
    folder = Path(repo) / Path(rel_path).parent
    root = Path(repo)
    marker = linter.get("root")
    if marker:
        for d in [folder, *folder.parents]:
            if (d / marker).exists():
                root = d
                break
            if d == Path(repo):
                break
    name = os.path.relpath(Path(repo) / rel_path, root).replace("\\", "/")
    argv = [a.replace("{file}", name) for a in shlex.split(str(linter.get("cmd") or ""))]
    if not argv:
        return None, []
    argv[0] = shutil.which(argv[0]) or argv[0]
    try:
        done = subprocess.run(argv, cwd=str(root), input=text, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None, []
    if done.returncode not in (0, 1):
        return None, []
    pattern = re.compile(linter["count"]) if linter.get("count") else WARNING_LINE
    lines = [ln for ln in done.stdout.decode("utf-8", "replace").splitlines() if pattern.search(ln)]
    return len(lines), lines


def cleanup_guard(inp, cfg):
    need = int(cfg.get("cleanup_min") or 0)
    linters = cfg.get("linters") or []
    if not need or not linters or (inp.get("tool_name") or "") not in SHELL_TOOLS:
        return None
    cmd = str((inp.get("tool_input") or {}).get("command") or "")
    target = commit_target(cmd, inp.get("cwd"))
    if not target:
        return None
    repo, args = target
    session = inp.get("session_id")
    if re.search(r"no-cleanup:", args, re.I):
        log(session, k="guard", kind="nocleanup")
        return {"systemMessage": "prove-it: a commit skipped the clean-up rule; its message says why (no-cleanup:)."}
    every = re.search(r"(?:^|\s)(?:-a|--all|-\w*a\w*)(?=\s|$)", args) is not None
    code, out = git(repo, "diff", "HEAD" if every else "--cached", "--name-only", "--diff-filter=AM")
    if code != 0:
        return None
    before = after = 0
    left, started, counted = [], time.time(), 0
    for rel_path in out.decode("utf-8", "replace").splitlines()[:30]:
        linter = next((li for li in linters if os.path.splitext(rel_path)[1].lower() in
                       [x.lower() for x in li.get("ext", [])]), None)
        if not linter or time.time() - started > 90:
            continue
        if every:
            try:
                new = (Path(repo) / rel_path).read_bytes()
            except OSError:
                continue
        else:
            ok, new = git(repo, "show", f":{rel_path}")
            if ok != 0:
                continue
        ok, old = git(repo, "show", f"HEAD:{rel_path}")
        b = lint_count(old, rel_path, repo, linter)[0] if ok == 0 else 0
        a, lines = lint_count(new, rel_path, repo, linter)
        if a is None or b is None:
            continue
        before, after, counted = before + b, after + a, counted + 1
        left += [f"{rel_path}: {ln.strip()}" for ln in lines[:5]]
    if not counted:
        return None
    import math
    share = math.ceil(before * float(cfg.get("cleanup_share") or 0))
    required = min(before, max(need, min(int(cfg.get("cleanup_max") or need), share)))
    fixed = before - after
    log(session, k="cleanup", before=before, after=after, files=counted)
    if fixed >= required:
        return None
    gained = "added" if fixed < 0 else "fixed"
    why = (f"leave it better. The files in this commit had {before} linter warnings before and have {after} now "
           f"({gained} {abs(fixed)}); each commit must leave them with at least {required} fewer. Fix the simplest "
           "ones in these same files (no refactors beyond them, nothing that changes behaviour), run the tests, then "
           "commit again. If none can be fixed safely, put `no-cleanup: <why>` in the commit message; the human is "
           "told. Some that are left:\n" + "\n".join(left[:10]))
    log(session, k="guard", kind="cleanup")
    if cfg["mode"] != "block":
        return {"systemMessage": f"prove-it: a commit left its files with {after} warnings (was {before})."}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": "prove-it: " + why},
            "systemMessage": f"prove-it: a commit was sent back to fix at least {required} old warning(s) first."}


# ------------------------------------------------------------------ rule 5: tokens and the machine

def free_ram_gb():
    """Free (available) memory in GB, or None where the kit cannot tell."""
    try:
        if os.name == "nt":
            import ctypes

            class MemStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            st = MemStatus()
            st.dwLength = ctypes.sizeof(MemStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return st.ullAvailPhys / 1024 ** 3
            return None
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024 ** 2
    except (OSError, ValueError, AttributeError):
        return None
    return None


def transcript_usage(path, tail=0):
    """(model calls, tokens in the conversation at the last call, tokens read over all calls) from a transcript.
    With tail, only its last `tail` bytes are read: enough for the size at the last call."""
    calls, last, total, seen = 0, 0, 0, set()
    try:
        with open(path, "rb") as f:
            if tail:
                end = f.seek(0, 2)
                f.seek(max(end - tail, 0))
                if end > tail:
                    f.readline()   # skip the partial line
            for raw in f:
                line = raw.decode("utf-8", "replace")
                if '"usage"' not in line:
                    continue
                try:
                    msg = (json.loads(line).get("message") or {})
                except ValueError:
                    continue
                u = msg.get("usage") if isinstance(msg, dict) else None
                if not isinstance(u, dict) or msg.get("id") in seen:
                    continue
                seen.add(msg.get("id"))
                size = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens",
                                                        "cache_read_input_tokens"))
                calls, last, total = calls + 1, size, total + size
    except OSError:
        pass
    return calls, last, total


def repeats(events, cmd, agent):
    """How many times this exact command ran in a row for this agent, since its last code edit. Looking at output
    between two runs of a check does not break the row; running some other program does."""
    n = 0
    for e in reversed(events):
        if e.get("agent") != agent:
            continue
        if e.get("k") == "edit" and e.get("code"):
            break
        # A `prove_it.py run` line is logged twice: as "wrapper" by the hook (with the agent) and as "run" by the
        # wrapper itself (without it). Count the first only.
        if e.get("k") not in ("run", "wrapper") or e.get("via"):
            continue
        if e.get("cmd") == cmd:
            n += 1
        elif e.get("proof") or e.get("k") == "wrapper":
            break
    return n


def refuse(cfg, session, kind, why, notice):
    log(session, k="guard", kind=kind)
    if cfg["mode"] != "block":
        return {"systemMessage": "prove-it: " + notice}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": "prove-it: " + why},
            "systemMessage": "prove-it: " + notice}


def budget_guard(inp, cfg):
    tool, ti, session = inp.get("tool_name") or "", inp.get("tool_input") or {}, inp.get("session_id")
    if tool in SHELL_TOOLS:
        raw = str(ti.get("command") or "")
        cmd = unwrapped(raw)[:400]
        events = read(session)
        edited = [e.get("path", "") for e in events if e.get("k") == "edit" and e.get("code")]
        proof, _hidden, known = classify(cmd, edited, cfg)
        if cfg["test_lock"] and known and not WRAPPED.match(raw):
            return refuse(cfg, session, "lock", (
                "checks on this machine take turns, so they do not slow each other into timeouts. Run it as "
                f"`{wrap_hint(cmd)}` (it waits for its turn and stops the command if it hangs). Keep it plain: one "
                "command after `run --`, no pipes; for two checks, run them one after the other."),
                f"a check was sent to wait its turn: `{shown(cmd)}`.")
        n = repeats(events, cmd, inp.get("agent_id"))
        limit = cfg["rerun_max"] if proof else cfg["poll_max"]
        if limit and n >= limit:
            if proof:
                return refuse(cfg, session, "rerun", (
                    f"`{shown(cmd)}` has already run {n} times with no code change in between. Running it again "
                    "will most likely show the same thing. Read the output you have. If it is flaky, say so and "
                    "report it as flaky; if the machine is overloaded, say that. Change something before you run it "
                    "again, or report what you have."), f"refused a repeat run of `{shown(cmd)}` ({n} already).")
            return refuse(cfg, session, "poll", (
                f"you have run `{shown(cmd)}` {n} times in a row. Checking on something again and again costs a "
                "full re-read of this conversation each time. Wait for it in one call instead: run the slow command "
                f"itself through `python \"{SELF}\" run -- <command>` and wait for it to finish, or wait for its "
                "notice if it runs in the background."), f"refused a repeated check-in: `{shown(cmd)}`.")
        return None
    if tool in ("Agent", "Task") and cfg["min_free_ram_gb"]:
        free = free_ram_gb()
        if free is not None and free < float(cfg["min_free_ram_gb"]):
            return refuse(cfg, session, "ram", (
                f"only {free:.1f} GB of memory is free (this project's floor is {cfg['min_free_ram_gb']} GB). Another "
                "agent now would slow every test on the machine into timeouts. Wait for a running agent to finish, "
                "or do this step yourself."), f"held a new agent: {free:.1f} GB free.")
        return None
    if tool == "SendMessage" and cfg["reopen_max_tokens"]:
        to = str(ti.get("to") or "")
        workers = [e for e in read(session) if e.get("k") == "worker" and to and e.get("agent") == to]
        size = workers[-1].get("last", 0) if workers else 0
        if size > int(cfg["reopen_max_tokens"]):
            return refuse(cfg, session, "reopen", (
                f"that agent's conversation is already about {size // 1000}k tokens, and a follow-up makes it re-read "
                "all of it. Start a fresh agent with a short brief that holds only what this step needs. If the "
                "step truly needs that agent's memory, tell the human why."),
                f"sent a follow-up to a fresh agent instead of reopening a {size // 1000}k-token one.")
    return None


def on_subagent_stop(inp, cfg):
    calls, last, total = transcript_usage(inp.get("agent_transcript_path") or "")
    log(inp.get("session_id"), k="worker", agent=inp.get("agent_id"), type=inp.get("agent_type"), calls=calls,
        last=last, total=total)
    return None


def long_context(inp, cfg, session):
    """A notice for the human when this conversation has grown past the set size, once per further step of it."""
    limit = int(cfg["long_context_tokens"] or 0)
    if not limit or not inp.get("transcript_path"):
        return None
    _calls, last, _total = transcript_usage(inp["transcript_path"], tail=2_000_000)
    if last < limit:
        return None
    level = 1 + (last - limit) // max(limit // 2, 1)
    told = [e.get("level", 0) for e in read(session) if e.get("k") == "longctx"]
    if told and max(told) >= level:
        return None
    log(session, k="longctx", level=level, size=last)
    return (f"prove-it: this conversation is now about {last // 1000}k tokens, and every reply re-reads all of it. "
            "At a good stopping point, type /compact to shrink it, or /clear to start fresh on the next task.")


def lock_slots(value):
    """test_lock: false/0 = off, true = one check at a time, a number N = up to N checks at once."""
    if value is True:
        return 1
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


def run_command(argv):
    """`prove_it.py run [--] <command> [args]`: run a check once, stop it if it hangs, take turns if test_lock is on,
    and log its result to the session like any other run. Its exit code is the command's."""
    import shutil
    import subprocess
    import threading
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        print("usage: prove_it.py run -- <command> [args]")
        return 2
    project = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    cfg = config(project)
    quiet = float(cfg["hang_minutes"] or 0) * 60
    lock = None
    slots = lock_slots(cfg["test_lock"])
    if slots:
        told = False
        while lock is None:
            for n in range(slots):
                f = open(state_dir().parent / ("check.lock" if n == 0 else f"check.lock.{n}"), "a+b")
                try:
                    if os.name == "nt":
                        import msvcrt
                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    lock = f
                    break
                except OSError:
                    f.close()
            if lock is None:
                if not told:
                    busy = "another check is" if slots == 1 else f"{slots} checks are"
                    print(f"prove-it: {busy} running on this machine; waiting for a turn.", flush=True)
                    told = True
                time.sleep(2)
    exe = shutil.which(argv[0]) or argv[0]
    started = time.time()
    try:
        proc = subprocess.Popen([exe] + argv[1:], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=(os.name != "nt"))
    except OSError as e:
        print(f"prove-it: could not start {argv[0]}: {e}")
        return 127
    last_out, tail = [time.time()], []

    def pump():
        for raw in iter(proc.stdout.readline, b""):
            last_out[0] = time.time()
            line = raw.decode("utf-8", "replace")
            tail.append(line)
            del tail[:-400]
            sys.stdout.write(line)
            sys.stdout.flush()

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    hung = False
    while proc.poll() is None:
        time.sleep(0.5)
        if quiet and time.time() - last_out[0] > quiet:
            hung = True
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
            else:
                import signal
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
            proc.wait()
            break
    reader.join(timeout=5)
    code = 124 if hung else proc.returncode
    if hung:
        print(f"\nprove-it: no output for {cfg['hang_minutes']} minutes, so the command was stopped as hung "
              f"after {int(time.time() - started)} seconds (exit 124). The lines above are its last output.")
    session = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if session:
        log_run(session, cfg, " ".join(argv), code == 0, code, "".join(tail), via="run")
    if lock:
        lock.close()
    return code


# ------------------------------------------------------------------ the hooks

def on_session_start(inp, cfg):
    return {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                   "additionalContext": RULES.replace("{script}", SELF)}}


# Text the harness puts in a prompt that the human did not write: background-task results, messages from other
# sessions, reminders, command output. "Still broken" inside them is not the human reporting a bug.
MACHINE_BLOCK = re.compile(r"<(task-notification|cross-session-message|system-reminder|local-command-stdout|"
                           r"local-command-stderr|bash-stdout|bash-stderr)\b[^>]*>.*?(?:</\1>|\Z)", re.I | re.S)


def human_words(prompt):
    return MACHINE_BLOCK.sub(" ", prompt or "")


def on_prompt(inp, cfg):
    session = inp.get("session_id")
    still = bool(STILL_BROKEN.search(human_words(inp.get("prompt"))))
    log(session, k="prompt", still=still)
    recent = [e for e in read(session) if e.get("k") == "prompt"][-6:]
    n = sum(1 for e in recent if e.get("still"))
    notes = []
    if still and n >= 2:
        notes.append(
            f"prove-it: the human has now reported this as still broken {n} times. Whatever was run did not show what "
            "they see. Do not patch again. First reproduce it the way they hit it (run the app as they do, take a "
            "screenshot, read the real log), then say what the cause is, then fix that cause.")
    if record_of(cfg):
        notes.append(compare_reminder(cfg))
    if not notes:
        return None
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "\n\n".join(notes)}}


def on_pre_tool(inp, cfg):
    if touches_checker(inp):
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": "prove-it: that is the checker's own settings, scripts "
                                       "or log. Only the human changes those. If a rule is wrong for this project, tell "
                                       "the human which one and why."},
                "systemMessage": "prove-it: the assistant tried to change the checker's own files and was refused."}
    guarded = budget_guard(inp, cfg) or cleanup_guard(inp, cfg)
    if guarded:
        return guarded
    if (inp.get("tool_name") or "") not in EDIT_TOOLS:
        return None
    path = rel((inp.get("tool_input") or {}).get("file_path") or (inp.get("tool_input") or {}).get("notebook_path"),
               inp.get("cwd"))
    if not kind_of(path, cfg)[0]:
        return None
    session = inp.get("session_id")
    events = read(session)
    compared = compare_guard(inp, cfg, this_turn(events))
    if compared:
        return compared
    count, last_fail = failed_fixes(events)
    if count < cfg["stepback_after"] or last_fail is None:
        return None
    fail = events[last_fail]
    same = [e for e in events if e.get("k") == "stepback" and e.get("cmd") == fail.get("cmd")]
    strict = cfg["mode"] == "block" and len(same) + 1 >= cfg["cause_after"]
    cause = str(cause_path(session)).replace("\\", "/")
    demand = (f" This command has now needed a step back {len(same) + 1} times, so edits to code stay refused until you "
              f"write the cause to {cause} (what fails, the evidence you read, the cause, and the test that will prove "
              "the fix), or hand the problem to a fresh agent with that same write-up.")
    if any(e.get("k") == "stepback" for e in events[last_fail:]):   # already ordered since this failure
        last = [e for e in events[last_fail:] if e.get("k") == "stepback"][-1]
        if not last.get("strict") or cause_written(session, last.get("t", 0)):
            return None
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": "prove-it: still refused." + demand}}
    log(session, k="stepback", fixes=count, cmd=fail.get("cmd"), strict=strict)
    order = (f"prove-it: {count} fixes in a row have failed (`{shown(fail.get('cmd'))}` still exits "
             f"{fail.get('exit')}). Stop patching. Before any more edits: (1) read the whole failing output, not the "
             "last lines; (2) get the information you are missing: add logging, reproduce it in the smallest case, "
             "check what actually runs; (3) tell the human in two sentences what the cause is and how you know. "
             "Consider undoing the failed attempts first. Then make one change that fixes that cause."
             + (" This has gone on long enough that you should ask the human how to proceed."
                if count >= cfg["stepback_after"] + 2 else "")
             + (demand if strict else ""))
    if cfg["mode"] != "block":
        return {"systemMessage": f"prove-it: {count} failed fixes in a row. A step back is due."}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": order},
            "systemMessage": f"prove-it: {count} failed fixes in a row. The next edit was refused once so the "
                             "assistant steps back and finds the cause."}


def log_run(session, cfg, cmd, ok, exit_code, text, agent=None, background=False, via=None):
    edited = [e.get("path", "") for e in read(session) if e.get("k") == "edit" and e.get("code")]
    proof, hidden, known = classify(cmd, edited, cfg)
    empty = bool(EMPTY.search(text)) and not SOME_PASSED.search(text)
    if background:
        proof = ""           # its result is not known when the tool returns
    log(session, k="run", cmd=cmd[:400], ok=ok, exit=exit_code, proof=proof, hidden=hidden, empty=empty,
        known=bool(known and proof), agent=agent, **({"via": via} if via else {}))


def record_run(inp, cfg, ok):
    tool_input = inp.get("tool_input") or {}
    cmd = str(tool_input.get("command") or "")
    if WRAPPED.match(cmd):   # `prove_it.py run` logs the command it ran, with its real exit, when it finishes
        log(inp.get("session_id"), k="wrapper", cmd=unwrapped(cmd)[:400], agent=inp.get("agent_id"))
        return
    exit_code = 0
    if not ok:
        m = re.search(r"Exit code (\d+)", str(inp.get("error") or ""))
        exit_code = int(m.group(1)) if m else None
    text = output_text(inp.get("tool_response")) if ok else str(inp.get("error") or "")
    log_run(inp.get("session_id"), cfg, cmd, ok, exit_code, text, agent=inp.get("agent_id"),
            background=bool(tool_input.get("run_in_background")))


def on_post_tool(inp, cfg):
    tool = inp.get("tool_name") or ""
    if tool in SHELL_TOOLS:
        record_run(inp, cfg, ok=True)
    elif tool in EDIT_TOOLS:
        ti = inp.get("tool_input") or {}
        path = rel(ti.get("file_path") or ti.get("notebook_path"), inp.get("cwd"))
        code, ui = kind_of(path, cfg)
        log(inp.get("session_id"), k="edit", path=path, code=code, ui=ui, agent=inp.get("agent_id"))
    elif tool == "Read":
        path = rel((inp.get("tool_input") or {}).get("file_path"), inp.get("cwd"))
        if is_record(path, cfg):
            log(inp.get("session_id"), k="read", path=path, agent=inp.get("agent_id"))
    elif LOOK_TOOL.search(tool):
        log(inp.get("session_id"), k="look", tool=tool)
    return None


def on_post_fail(inp, cfg):
    if (inp.get("tool_name") or "") in SHELL_TOOLS and not inp.get("is_interrupt"):
        record_run(inp, cfg, ok=False)
    return None


def on_stop(inp, cfg):
    result = stop_verdict(inp, cfg)
    if not (result and result.get("decision") == "block"):   # proof first, then the record
        session = inp.get("session_id")
        asked = record_verdict(inp, cfg, session, this_turn(read(session)))
        if asked:
            notes = " ".join(m for m in ((result or {}).get("systemMessage"), asked.get("systemMessage")) if m)
            result = {k: v for k, v in asked.items() if k != "systemMessage"}
            if notes:
                result["systemMessage"] = notes
    note = long_context(inp, cfg, inp.get("session_id"))
    if not note:
        return result
    result = dict(result or {})
    result["systemMessage"] = " ".join(m for m in (result.get("systemMessage"), note) if m)
    return result


def stop_verdict(inp, cfg):
    session = inp.get("session_id")
    turn = this_turn(read(session))
    verdict = proof_verdict(inp, cfg, session, turn)
    if verdict and verdict.get("decision") == "block":   # proof comes first
        return verdict
    nudge = carry_on(inp, cfg, session, turn)
    if not nudge:
        return verdict
    if verdict and verdict.get("systemMessage"):
        nudge["systemMessage"] = " ".join(m for m in (verdict["systemMessage"], nudge.get("systemMessage")) if m)
    return nudge


def carry_on(inp, cfg, session, turn):
    """Rule 4. The turn ends on a list of next steps and asks the human nothing: send the assistant back to do them."""
    when = str(cfg["carry_on"]).lower()
    if when == "off" or (when == "interactive" and os.environ.get("CLAUDE_CODE_ENTRYPOINT", "cli") != "cli"):
        return None
    said = inp.get("last_assistant_message") or ""
    found = NEXT_STEPS.search(said)
    if not found or ASKS_HUMAN.search(said[found.start():]):
        return None
    items = [ln for ln in said[found.end():].splitlines() if re.match(r"\s*(?:[-*•]|\d+[.)])\s", ln)]
    if items and all(DONE_ITEM.search(ln) for ln in items):   # a list of steps already done is a report
        return None
    nudges = sum(1 for e in turn if e.get("k") == "carryon")
    if cfg["mode"] != "block" or nudges >= cfg["carry_on_max"]:
        return {"systemMessage": "prove-it: the assistant listed next steps and stopped without asking you anything"
                                 + (f", after {nudges} reminders." if nudges else ".")}
    log(session, k="carryon", n=nudges + 1)
    return {"decision": "block", "reason": (
        "prove-it: you ended your turn with next steps and asked the human nothing. If you can do those steps "
        "yourself, do them now, and prove each change as usual. If one needs the human (a decision, a login, money, "
        "an approval, anything public), stop there and ask them that plainly. If the work is truly finished, say so "
        "in one line." + (" This is the last reminder." if nudges + 1 >= cfg["carry_on_max"] else ""))}


def proof_verdict(inp, cfg, session, turn):
    """Rules 1 and 2 at the end of a turn: a block, a notice for the human, or nothing."""
    edits = [i for i, e in enumerate(turn) if e.get("k") == "edit" and e.get("code")]
    if not edits:
        return None
    after = turn[edits[-1] + 1:]
    files = names([turn[i]["path"] for i in edits])
    proofs = [e for e in after if is_proof(e)]
    ui_unseen = any(turn[i].get("ui") for i in edits) and not any(e.get("k") == "look" for e in after)
    said = inp.get("last_assistant_message") or ""
    # The project's own check is the judge. If its latest run since the last edit failed, a passing one-off
    # (`python -c "print(f(x))"`) made afterwards proves nothing about it.
    checks = [e for e in after if e.get("k") == "run" and e.get("known") and (e.get("ok") is False or counted(e))]
    red = checks[-1] if checks and checks[-1].get("ok") is False else None
    if red and (SAYS_FAILING.search(said) or ADMITS.search(said)):
        return {"systemMessage": f"prove-it: NOT PASSING. `{shown(red['cmd'])}` failed (exit {red.get('exit')}) after the "
                                 f"last edit, and the assistant says so. Changed: {files}."}
    if proofs and not red:
        if not cfg["receipts"]:
            return None
        p = proofs[-1]
        how = f"`{shown(p['cmd'])}` (exit 0)" if p.get("k") == "run" else f"a look with {p.get('tool')}"
        return {"systemMessage": f"prove-it: verified after the last edit by {how}. Changed: {files}."
                                 + (" Nobody looked at the page itself." if ui_unseen else "")}
    if not red and ADMITS.search(said):
        return {"systemMessage": f"prove-it: NOT VERIFIED. The assistant changed {files} and says it is not verified."}
    weak = [e for e in after if is_weak(e)]
    if weak and not red:
        return {"systemMessage": f"prove-it: after the last edit the assistant ran `{shown(weak[-1]['cmd'])}` (exit 0). "
                                 f"The kit cannot tell whether that exercises the change to {files}. If it is this "
                                 "project's real check, add it to .prove-it.json."}
    blocks = sum(1 for e in turn if e.get("k") == "block")
    if cfg["mode"] != "block" or blocks >= cfg["max_blocks"]:
        if red:
            return {"systemMessage": f"prove-it: FAILING CHECK NOT REPORTED. `{shown(red['cmd'])}` failed (exit "
                                     f"{red.get('exit')}) after the last edit to {files}, and the assistant ended its "
                                     "turn without saying so" + (f", after {blocks} reminders." if blocks else ".")}
        return {"systemMessage": f"prove-it: UNVERIFIED CHANGES. The assistant changed {files} and ended its turn "
                                 "without running it after the last edit"
                                 + (f", after {blocks} reminders." if blocks else ".")}
    why = []
    runs = [e for e in after if e.get("k") == "run" and e.get("proof")]
    failing = [e for e in runs if e.get("ok") is False]
    if failing:
        why.append(f"Your last run `{shown(failing[-1]['cmd'])}` failed (exit {failing[-1].get('exit')}): make it pass, "
                   "or report it as failing.")
    if any(e.get("hidden") for e in runs if e.get("ok")):
        why.append("A run you made does not count: what you chained after it hid its exit status.")
    if any(e.get("empty") for e in runs if e.get("ok")):
        why.append("A run you made does not count: it ran no tests.")
    log(session, k="block", n=blocks + 1)
    if red:
        reason = (f"prove-it: `{shown(red['cmd'])}` failed (exit {red.get('exit')}) on its last run since your last edit, "
                  f"so the change to {files} is not shown to work; another command passing does not change that. "
                  "Either make that check pass, or say plainly in your reply that it still fails and what you found.")
    else:
        reason = (f"prove-it: you changed code this turn ({files}) and nothing has run it since your last edit. "
                  f"{' '.join(why)} Before you finish, run the tests or run the changed code itself, and report what "
                  f"happened. {PLAIN} If it cannot be run here, reply with the words \"not verified\" and say what you "
                  "could not run and why.")
    reason += " This is the last reminder; the human will be told either way." if blocks + 1 >= cfg["max_blocks"] else ""
    return {"decision": "block", "reason": reason}


HANDLERS = {"SessionStart": on_session_start, "UserPromptSubmit": on_prompt, "PreToolUse": on_pre_tool,
            "PostToolUse": on_post_tool, "PostToolUseFailure": on_post_fail, "Stop": on_stop,
            "SubagentStop": on_subagent_stop}


# ------------------------------------------------------------------ the report

def report(session=None):
    d = state_dir()
    if not session:
        logs = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
        if not logs:
            print("prove-it: no sessions recorded yet")
            return
        session = logs[-1].stem
    ev = read(session)
    runs = [e for e in ev if e.get("k") == "run" and e.get("proof")]
    print(f"prove-it report for session {session}")
    print(f"  turns: {sum(1 for e in ev if e.get('k') == 'prompt')}   code edits: "
          f"{sum(1 for e in ev if e.get('k') == 'edit' and e.get('code'))}   runs: {len(runs)} "
          f"({sum(1 for e in runs if is_proof(e))} passed as proof, {sum(1 for e in runs if is_weak(e))} passed unrecognised, "
          f"{sum(1 for e in runs if e.get('ok') is False)} failed, "
          f"{sum(1 for e in runs if e.get('ok') and (e.get('hidden') or e.get('empty')))} did not count)")
    print(f"  stops blocked for missing proof: {sum(1 for e in ev if e.get('k') == 'block')}   "
          f"step-backs ordered: {sum(1 for e in ev if e.get('k') == 'stepback')}   "
          f"sent back to finish listed steps: {sum(1 for e in ev if e.get('k') == 'carryon')}   "
          f"'still broken' from the human: {sum(1 for e in ev if e.get('k') == 'prompt' and e.get('still'))}")
    guards = [e.get("kind") for e in ev if e.get("k") == "guard"]
    print(f"  token guards: {guards.count('rerun')} repeat runs refused, {guards.count('poll')} repeated check-ins "
          f"refused, {guards.count('reopen')} big agents not reopened, {guards.count('ram')} agents held for memory, "
          f"{guards.count('lock')} checks sent to take turns")
    workers = [e for e in ev if e.get("k") == "worker"]
    if workers:
        print(f"  subagent stops: {len(workers)}   model calls: {sum(e.get('calls', 0) for e in workers)}   "
              f"tokens read: {sum(e.get('total', 0) for e in workers) // 1000}k (each call re-reads its conversation)")
        for e in sorted(workers, key=lambda e: -e.get("total", 0))[:5]:
            print(f"    {e.get('type') or 'agent'} {str(e.get('agent'))[:12]}: {e.get('calls', 0)} calls, ended at "
                  f"{e.get('last', 0) // 1000}k tokens, read {e.get('total', 0) // 1000}k in all")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "report":
        report(sys.argv[2] if len(sys.argv) > 2 else None)
        return
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        sys.exit(run_command(sys.argv[2:]))
    try:
        inp = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace") or "{}")
        cfg = config(os.environ.get("CLAUDE_PROJECT_DIR") or inp.get("cwd") or ".")
        handler = HANDLERS.get(inp.get("hook_event_name"))
        if not handler or cfg["mode"] == "off":
            return
        result = handler(inp, cfg)
        if result:
            sys.stdout.write(json.dumps(result))
    except Exception as e:   # a broken checker must never stop the work: note it and let the session carry on
        try:
            with open(state_dir().parent / "errors.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(e).__name__}: {e}\n")
        except OSError:
            pass


if __name__ == "__main__":
    main()
