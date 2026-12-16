# Prove It

A small kit for Claude Code. It stops an AI assistant from calling work done when nothing has run, and it stops
the patch-on-patch spiral when a fix keeps failing. By Jared Cover, [Coding Covered](https://codingcovered.com).

It decides from facts the assistant cannot write itself: which files it edited, which commands ran, and how they
exited.

## The seven rules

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
5. **Spend tokens on work, not on waiting.** Every reply re-reads the whole conversation, so waiting, rerunning
   and reopening big conversations cost as much as real work. Each guard below has a setting and can be switched
   off:
   - The same check run a third time with no code change in between is refused. Reading its output in between
     does not reset the count.
   - Running the same look-only command (a log tail, a status check) a fourth time in a row is refused.
   - `python <kit>/scripts/prove_it.py run -- <command>` runs a slow check in one call and stops it if it prints
     nothing for 10 minutes, so a hang is still caught without anyone checking on it.
   - With `test_lock` on, checks must go through that command and take turns across every session on the machine:
     `true` runs one at a time, a number such as `3` runs up to that many at once, so parallel agents do not slow each other's tests into timeouts.
   - With `min_free_ram_gb` set, a new subagent is held while free memory is below it.
   - A follow-up sent to a finished subagent whose conversation passed 100k tokens is refused, so a fresh, small
     agent is started for it.
   - You are told when the main conversation passes 150k tokens, with a reminder to `/compact` or `/clear`.
   - Each subagent's model calls and tokens are logged, so `report` shows where the tokens went.
6. **Compare first** (on when you name a decisions file). Before changing code, the assistant must read the
   project's decisions file and compare your request with it and with what you asked earlier. If the request
   repeats something, conflicts with a recorded decision, or could mean two things, it asks you first. When a
   turn changed code, it is sent back once to write down what was decided, or to say "no new decision". In a test
   on a large codebase, this step stopped the assistant from building over a written rule (0 of 9 runs, against 4
   of 9 without it).
7. **Leave it better** (on when you set `cleanup_min` and name a linter). A commit is refused unless the files it
   touches end up with fewer linter warnings than they had: 20% of the old ones by default, at least
   `cleanup_min`, at most 25 per commit. New warnings cancel fixes, so new code has to be clean too. The files you
   work in most get cleaned first, with no big-bang refactor. If nothing can be fixed safely, the assistant writes
   `no-cleanup: <why>` in the commit message, and you are told.

   ```json
   {
     "cleanup_min": 1, "cleanup_share": 0.2, "cleanup_max": 25,
     "linters": [{"ext": [".ts", ".tsx"], "root": "package.json",
                  "cmd": "npx eslint --format unix --stdin --stdin-filename {file}"}]
   }
   ```

   The file's content goes to the linter on stdin; every output line holding `:line:col` counts as one warning.
   `root` is a file that marks the folder the linter runs from. Write paths in `cmd` with forward slashes. If the
   linter prints another format (ESLint 9's default, for one), set `"count"` to a pattern for the lines that count,
   for example `"^\\s+\\d+:\\d+\\s+(?:error|warning)\\b"` to count errors and warnings.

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
  "exempt": ["docs/", "fixtures/"],
  "rerun_max": 2,
  "poll_max": 3,
  "hang_minutes": 10,
  "test_lock": false,
  "min_free_ram_gb": 0,
  "reopen_max_tokens": 100000,
  "long_context_tokens": 150000,
  "compare_first": "docs/DECISIONS.md"
}
```

- `mode`: `block`, `warn` (notices only, never blocks) or `off`. The environment variable `PROVE_IT` overrides it.
- `carry_on`: when rule 4 applies: `interactive` (the default), `always` (headless runs too) or `off`. The
  environment variable `PROVE_IT_CARRY_ON` overrides it for one run.
- `verify`: extra patterns for commands that are this project's real checks.
- Rule 5: `rerun_max` and `poll_max` are how many repeats are allowed; `hang_minutes` is how long a command run
  through `prove_it.py run` may stay quiet; `test_lock` makes checks take turns (`true` = one at a time, a number = up to that many at once); `min_free_ram_gb` holds new
  subagents below that much free memory; `reopen_max_tokens` and `long_context_tokens` are conversation sizes.
  `0` (or `false`) switches a guard off. `test_lock` and `min_free_ram_gb` are off by default because the right
  values depend on your machine.
- Settings for the whole machine go in `~/.claude/prove-it.json`, with the same keys. A project's `.prove-it.json`
  overrides them.
- `compare_first`: the path of the project's decisions file, relative to the project root. Empty (the default)
  switches rule 6 off.
- To keep long command output out of the conversation, Claude Code has its own setting: `"bashOutputMaxChars"` in
  your `settings.json` (for example `8000`). Longer output is saved to a file and Claude gets a preview.
- The assistant cannot edit this file, the kit's scripts or its log. That is deliberate.

## What it does not do yet

- It does not see edits made through shell commands (`sed`, a script that writes files).
- A passing test proves the test passed, not that the test covers the change. When the project's check fails, no
  other passing command counts; when no check was run at all, running the changed code is accepted.
- It asks for a look at pages and layouts and tells you when nobody looked. It does not block on that yet.
- It reminds twice per turn, then lets the turn end and tells you. It is friction and a record, not a cage.
- Built and tried on Windows. On macOS or Linux change `python` to `python3` in `hooks/hooks.json`.

## Checking the kit itself

    python -m unittest discover -s tests     105 tests: each feeds the hooks what Claude Code would send
    python tools/mutate.py                   breaks each rule in turn; every break must turn a test red

Tried live on 2026-11-25 with real Claude Code sessions (see `DESIGN.md`), and compared with plain Claude Code
and Superpowers over 208 runs (see `bench/results/`). On those small tasks no setup was clearly better; the
results, and the faults the runs found in the kit, are written up there as they came out.

## Rights

Copyright 2026 Coding Covered. All rights reserved.
