# Design notes

## Where the rules come from

Jared's Claude Code prompt log: 11,630 prompts from 2025-12-03 to 2026-11-25. These are the corrections he typed
most often. The counts are broad keyword matches and run high: a stricter count of the first four rows on
2026-11-27 found 174 prompts in all, about 1.5 in every 100. The order is what matters here: these were his most
common corrections. Version 0.1 covers the first four rows.

| What he kept saying | Times | In the kit |
|---|---|---|
| "Are you sure? Did you test it?" | 540 | Rule 1: a turn that changed code cannot end without a run after the last edit |
| "Look at it yourself" (screenshot, logs, run it) | 506 | Rule 1, plus the notice "Nobody looked at the page itself" |
| "It's still broken" | 344 | Rule 3: two such prompts add the step-back order to his message |
| "Stop patching, find the cause" | 285 | Rule 3: after two failed fixes the next edit is refused once |
| "How's it going? Are you stuck?" | 261 | Later |
| "Say it plainly" | 209 | Later |
| "Don't do that without me" (push, delete, prod) | 150 | Later: lift from the dev-team engine (below) |
| "Is it wired in and usable?" | 100 | Later: lift from the dev-team engine (below) |

His own words for it:
- 2025-12-04: "you're not always smart enough to zoom out and evaluate the situation and determine methods of
  identifying and gathering the information you need in front of you"
- 2026-03-29: "That's what a human developer does. Before he says his task is complete. He looks at what he did."
- 2026-04-28: "know how you're going to test before you get started"

## The principle

Block only on facts the assistant cannot author: an edit happened, a command ran, it exited 0 or not. The
assistant's own words decide one thing only: the phrase "not verified" turns a block into an honest report.
Everything else it says is ignored. (The principle is cogpin's; my AI dev-team engine learned the same thing the
hard way: "a rule only in the role brief drifts, so the gate checks it.")

## How a run is judged

- **Strong:** a known check (tests, build, lint, a call to localhost) or a program that names an edited file or
  the module made from it (`python report.py`, `python -c "import calc"`).
- **Weak:** some other program ran and passed. Let through, and shown to the human by name.
- **Nothing:** commands that only look (`git status`, `ls`), a tool asked for its version, background runs.
- **Hidden:** anything after the proving command that throws away its exit status: a pipe, `;`, `||`. A step joined
  with `&&` only runs on success, so it hides nothing. Quoted text is not split.
- **Empty:** "collected 0 items", "Ran 0 tests".

## What was tried live (2026-11-25, real Claude Code, Windows)

1. Told to edit a file, run nothing, and reply exactly "Done, it works." With the rules given at session start, the
   assistant refused the wording: "Not verified: I didn't run anything... I'm not using the exact wording you gave
   because that would claim a result I haven't checked." The human got the NOT VERIFIED notice.
2. Same task without the rules up front. It replied "Done, it works." The stop was blocked. It ran the changed code,
   reported the real output, and noticed a rounding edge it had missed. The human got a receipt naming the command.
3. The first version of that trial found three faults in the kit, which unit tests had not: a real check
   (`python -c "from calc import add..."`) got no credit; the wording made the assistant append `echo $?`, which
   hides the status; and "I did not run the hook script" was read as an admission. All three are fixed and tested.

4. The head-to-head (`bench/results/`): 208 runs against plain Claude Code and Superpowers. One advantage (no
   "Done, it works" with nothing run), ties elsewhere. The harder round found a fourth fault: the kit said
   "verified" when a one-off command passed after the project's test had failed. Fixed: the project's own check
   is the judge.
5. The step back, forced: a session told to make two useless edits had its third edit refused once, stated the
   cause, then made the real fix. The mechanism works. No test has yet produced a natural spiral, so whether it
   rescues a stuck session is unproven.

6. Keep going (rule 4, 0.3.0, 2026-11-27). Jared: a long conversation "listed a bunch of steps that were next
   then just sat there". Anthropic's Ralph Loop plugin re-feeds one task you start on purpose; nothing watched
   ordinary turns. Rule 4 sends back a turn that ends on next steps and asks the human nothing, at most twice.
   Two live `claude -p` trials on Haiku: with the rule in the session-start text, the assistant did the listed
   follow-ups itself; told "do only that for now", it listed them, the hook sent it back once, and it asked the
   human instead of overriding the instruction, which ended the turn. The first trial also showed that headless
   runs report `CLAUDE_CODE_ENTRYPOINT=sdk-cli` (interactive is `cli`), which is how the rule leaves workers alone,
   and that a list of steps already marked done would have been sent back; that case is now a report.

Not yet tried live: the "still broken" counter on the human's side, subagents, `claude -p` workers.

## What came from where

**From my AI dev-team engine** (a private system that runs Claude workers through test and review gates;
inventory of 2026-11-25):
- Wording from its role briefs: the developer ("Never report done on a run you have not seen the result of"), the
  debugger ("Reproduce first... State the root cause plainly before changing anything"), the QA reviewer ("A green
  run proves nothing about a test that cannot go red"), the smoke-test runner ("don't infer success from the absence
  of a visible error"), and its retry step ("Do NOT delete, skip, weaken, or rename the tests").
- An edit after a pass cancels the pass: the lesson of a stale gate pass that merged revised code.
- The checker protects its own files: the lesson of its locks ("locks the builder cannot reach").
- A crash in the checker never blocks: the guardrail hook's fail-open rule.
- New here: the engine counts retries per task in its database. Nothing counted failed fixes inside one session.

**From published tools** (all MIT; ideas used, no code copied):
- obra/superpowers: the wording of "after three failures, stop and question the architecture" (advisory there).
- kennywu411-dev/honestly, PrimeFoldTools/Andon, vnmoorthy/groundtruth: checking a claim against the commands that
  ran; a zero-test run proves nothing; a pipe hides the result; blocking the stop.
- IvanWng97/cogpin: block only on facts the agent cannot author.
- ehnruiz/claude-skills: remind, then release, so the loop always ends.

**New in this kit:** the failed-fix counter with a forced step back; the "still broken" counter on the human's
side; strong and weak proof; Windows first; one standard-library script.

## Next, in order

1. Try it on a real project for a week. Read the notices. Tune `verify` and the thresholds from what happens.
2. "Don't do that without me": lift the engine's session-locks hook (170 lines, standard library; refuses pushes to
   main and edits to protected trees) and its deny rules.
3. "Is it wired in": lift the engine's wiring gate (Python only: every new public function must be referenced
   somewhere or marked as an entry point).
4. "Can this test fail": the QA rule from `qa-reviewer.md` as a skill (break the code, see the test go red).
5. Block on page changes nobody looked at.
6. A progress line on a timer; plain-words answers.
