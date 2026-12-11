# Prove It

A small kit for Claude Code. It stops an AI assistant from calling work done when nothing has run, and it stops
the patch-on-patch spiral when a fix keeps failing. By Jared Cover, [Coding Covered](https://codingcovered.com).

It decides from facts the assistant cannot write itself: which files it edited, which commands ran, and how they
exited.

## The four rules

1. **No silent unverified change.** If the assistant changed code this turn, it must run the tests or the changed
   code after its last edit. Otherwise it cannot end its turn. An edit after a run cancels that run.
2. **Or say so.** If it cannot be run here, the assistant says "not verified" and why. That is accepted, and you
   are told.
3. **Failed fixes are counted.** After two failed fixes in a row, the next edit is refused once and the assistant
   is ordered to stop patching and find the cause. If the same check needs a second step back, code edits stay
   refused until the assistant writes down the cause: what fails, the evidence, the cause and the test that will
   prove the fix. If you say "still broken" twice, the same order goes in with your message.
4. **Keep going.** If the assistant ends its turn with a list of next steps and asks you nothing, it is sent back
   to do them. If a step needs you (a decision, a login, money, an approval), it asks you that instead. A list of
   steps already done is a report and is left alone. Interactive sessions only; `claude -p` runs are left alone.

You see a one-line notice at the end of each turn that changed code:

| Notice | Meaning |
|---|---|
| `verified after the last edit by <command> (exit 0)` | A known check, or the changed code itself, ran and passed |
| `after the last edit the assistant ran <command>` | Something ran and passed; the kit cannot tell if it covers the change |
| `NOT VERIFIED` | The assistant says it did not verify the change |
| `NOT PASSING` | The project's check failed after the last edit, and the assistant says so |
| `FAILING CHECK NOT REPORTED` | The check failed and the assistant ended its turn without saying so |
| `UNVERIFIED CHANGES` | It ended its turn without running anything, after two reminders |
| `listed next steps and stopped without asking you anything` | Rule 4: it was sent back twice and still stopped on a list |
| `N failed fixes in a row` | The step back was ordered |

## Install

In Claude Code:

    /plugin marketplace add JHCover/prove-it
    /plugin install prove-it@prove-it

Or try it for one session without installing, from a clone of this repo:

    claude --plugin-dir path/to/prove-it

It needs `python` on the PATH (3.9 or later) and nothing else. To see what the last session proved:
`python path/to/prove-it/scripts/prove_it.py report`. For a copy installed through `/plugin`, its records are in
the plugin's data folder, so point the report there first: set `PROVE_IT_STATE_DIR` to
`~/.claude/plugins/data/prove-it-prove-it`.

Once installed it also runs in headless sessions (`claude -p`). To switch it off for one run, set the environment
variable `PROVE_IT=off`.

## Settings per project

Put a `.prove-it.json` in the project root. Every key is optional.

```json
{
  "mode": "block",
  "max_blocks": 2,
  "stepback_after": 2,
  "carry_on": "interactive",
  "carry_on_max": 2,
  "verify": ["\\bmake smoke\\b", "\\bscripts/check\\.ps1\\b"],
  "exempt": ["docs/", "fixtures/"]
}
```

- `mode`: `block`, `warn` (notices only, never blocks) or `off`. The environment variable `PROVE_IT` overrides it.
- `carry_on`: when rule 4 applies: `interactive` (the default), `always` (headless runs too) or `off`. The
  environment variable `PROVE_IT_CARRY_ON` overrides it for one run.
- `verify`: extra patterns for commands that are this project's real checks.
- The assistant cannot edit this file, the kit's scripts or its log. That is deliberate.

## What it does not do yet

- It does not see edits made through shell commands (`sed`, a script that writes files).
- A passing test proves the test passed, not that the test covers the change. When the project's check fails, no
  other passing command counts; when no check was run at all, running the changed code is accepted.
- It asks for a look at pages and layouts and tells you when nobody looked. It does not block on that yet.
- It reminds twice per turn, then lets the turn end and tells you. It is friction and a record, not a cage.
- Built and tried on Windows. On macOS or Linux change `python` to `python3` in `hooks/hooks.json`.

## Checking the kit itself

    python -m unittest discover -s tests     65 tests: each feeds the hooks what Claude Code would send
    python tools/mutate.py                   breaks each rule in turn; every break must turn a test red

Tried live on 2026-11-25 with real Claude Code sessions (see `DESIGN.md`), and compared with plain Claude Code
and Superpowers over 208 runs (see `bench/results/`). On those small tasks no setup was clearly better; the
results, and the faults the runs found in the kit, are written up there as they came out.

## Rights

Copyright 2026 Coding Covered. All rights reserved.
