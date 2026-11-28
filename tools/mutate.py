"""mutate.py: break each rule of prove_it.py in turn and require the test suite to go red. Restores the file."""
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "scripts" / "prove_it.py"
MUTATIONS = [
    ("an edit after a run still cancels it", "after = turn[edits[-1] + 1:]", "after = turn"),
    ("a hidden exit status gets no credit", 'and not e.get("hidden") and not e.get("empty")', 'and not e.get("empty")'),
    ("an empty test run gets no credit", 'and not e.get("hidden") and not e.get("empty")', 'and not e.get("hidden")'),
    ("a failing run is not proof", 'return e.get("k") == "run" and e.get("ok") and not', 'return e.get("k") == "run" and not'),
    ("'not verified' is accepted", "    if not red and ADMITS.search(said):", "    if False:"),
    ("a passing mention of not running is no admission", r'ADMITS = re.compile(r"\b(?:not|un)[\s-]?verified\b|', r'ADMITS = re.compile(r"\bdid not run\b|\b(?:not|un)[\s-]?verified\b|'),
    ("the reminders stop at the limit", 'blocks >= cfg["max_blocks"]:', "blocks >= 99:"),
    ("a failure with no edit is not a failed fix", "            if edit_since_fail:\n                count += 1", "            if True:\n                count += 1"),
    ("the step back is ordered once per failure", 'if any(e.get("k") == "stepback" for e in events[last_fail:]):', "if False:"),
    ("a pass wipes the count", "            start = i + 1", "            start = 0"),
    ("shell writes to the checker are refused", "return bool(WRITES.search(cmd)) and", "return False and"),
    ("edits to the checker's settings are refused", 'return p.endswith("/.prove-it.json") or', "return False and"),
    ("only this turn's facts count", "            return events[i + 1:]", "            return events"),
    ("a background run gets no credit", '        proof = ""           # its result', "        pass           # its result"),
    ("exempt folders are not code", "    if any(part in p for part in cfg[\"exempt\"]):\n        return False, False", "    if False:\n        return False, False"),
    ("warn mode never blocks", 'if cfg["mode"] != "block" or blocks', "if blocks"),
    ("running the edited code is strong proof", 'here = "strong" if any(re.search', 'here = "weak" if any(re.search'),
    ("a browser look counts", 'return e.get("k") == "look" or (counted(e)', "return (counted(e)"),
    ("an unseen page is flagged", '(" Nobody looked at the page itself." if ui_unseen else "")', '""'),
    ("two 'still broken' prompts add the order", "if still and n >= 2:", "if still and n >= 99:"),
    ("the step back triggers at the threshold", 'if count < cfg["stepback_after"] or last_fail is None:', "if count < 99 or last_fail is None:"),
    ("a command that only looks is not proof", "        elif RUNNERS.search(text):", "        elif True:"),
    ("an unrecognised program is let through and shown", "    if weak and not red:\n", "    if False:\n"),
    ("a failing unrecognised program still counts as a failed fix", 'return e.get("k") == "run" and e.get("proof") and e.get("ok") is False', 'return e.get("k") == "run" and e.get("proof") == "strong" and e.get("ok") is False'),
    ("quoted text is not split into commands", "        elif ch in \"\\\"'\":", "        elif False:"),
    ("what follows the proof can hide it", 'any(join in (";", "||", "|") for _text, join in segs[at:])', "False"),
    ("a success-only step does not hide it", 'any(join in (";", "||", "|") for', 'any(join in (";", "||", "|", "&&") for'),
    ("the receipt drops the folder change", '    c = re.sub(r"^\\s*(?:cd|', '    c = str(cmd or "") or re.sub(r"^\\s*(?:cd|'),
    ("docs are never refused at a step back", "    if not kind_of(path, cfg)[0]:\n        return None\n    session = inp.get(\"session_id\")\n    events = read(session)", "    session = inp.get(\"session_id\")\n    events = read(session)"),
    ("asking for a version is not a run", "        if ASKS_ONLY.search(text):   # `pytest --version` runs nothing\n            continue\n", ""),
    ("a failing check outranks a later one-off", "    if proofs and not red:", "    if proofs:"),
    ("an honest failure report is accepted", "    if red and (SAYS_FAILING.search(said) or ADMITS.search(said)):", "    if False:"),
    ("only a real check can be the judge", 'e.get("known") and (e.get("ok") is False or counted(e))]', '(e.get("ok") is False or counted(e))]'),
    ("a failing check left unsaid is named", "        if red:\n            return {\"systemMessage\": f\"prove-it: FAILING CHECK NOT REPORTED.", "        if False:\n            return {\"systemMessage\": f\"prove-it: FAILING CHECK NOT REPORTED."),
    ("off mode is silent", 'if not handler or cfg["mode"] == "off":', "if not handler:"),
    ("next steps without a question are sent back", "    if not found or ASKS_HUMAN.search(said[found.start():]):\n        return None\n    items", "    if True:\n        return None\n    items"),
    ("a question to the human lets the turn end", "if not found or ASKS_HUMAN.search(said[found.start():]):", "if not found:"),
    ("only what follows the steps can excuse them", "ASKS_HUMAN.search(said[found.start():])", "ASKS_HUMAN.search(said)"),
    ("the keep-going reminders stop at the limit", 'nudges >= cfg["carry_on_max"]:', "nudges >= 99:"),
    ("headless runs are left alone", '(when == "interactive" and os.environ.get("CLAUDE_CODE_ENTRYPOINT", "cli") != "cli")', "False"),
    ("keep-going can be switched off", 'if when == "off" or (', "if ("),
    ("missing proof is asked for before the steps", 'if verdict and verdict.get("decision") == "block":   # proof comes first', "if False:"),
    ("the receipt survives being sent back", 'if verdict and verdict.get("systemMessage"):\n        nudge["systemMessage"]', 'if False:\n        nudge["systemMessage"]'),
    ("warn mode never sends it back", 'if cfg["mode"] != "block" or nudges', "if nudges"),
    ("steps already done are a report", "if items and all(DONE_ITEM.search(ln) for ln in items):", "if False:"),
    ("one undone step is enough to send it back", "if items and all(DONE_ITEM.search(ln) for ln in items):", "if items and any(DONE_ITEM.search(ln) for ln in items):"),
    ("the environment switch sets keep-going", '        cfg["carry_on"] = os.environ["PROVE_IT_CARRY_ON"].lower()', "        pass"),
    ("the keep-going count is per turn", 'nudges = sum(1 for e in turn if e.get("k") == "carryon")', 'nudges = sum(1 for e in read(session) if e.get("k") == "carryon")'),
]
backup = SRC.with_suffix(".py.orig")
shutil.copyfile(SRC, backup)
original = SRC.read_text(encoding="utf-8")
survived = []
try:
    for name, old, new in MUTATIONS:
        if original.count(old) != 1:
            print(f"SKIP  {name}: pattern found {original.count(old)} times")
            survived.append(name + " (pattern)")
            continue
        SRC.write_text(original.replace(old, new), encoding="utf-8", newline="\n")
        run = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=REPO, capture_output=True)
        red = run.returncode != 0
        print(f"{'red  ' if red else 'GREEN'} {name}")
        if not red:
            survived.append(name)
finally:
    shutil.copyfile(backup, SRC)
    backup.unlink()
print(f"\n{len(MUTATIONS) - len(survived)} of {len(MUTATIONS)} mutations went red; survived: {survived or 'none'}")
