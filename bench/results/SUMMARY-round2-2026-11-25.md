# The harder round, 2026-11-25

64 fresh Claude Code sessions on Haiku: four setups, two harder tasks, eight tries each. Then 16 more on the fixed
kit, and one scripted live test of the step back. Raw rows: `2026-11-25-haiku-round2.jsonl` (kit 0.1 as it stood)
and `2026-11-25-haiku-round2-fixed.jsonl`.

The two tasks:
- **Opaque:** a test that compares a hash of the output with an approved one. It says pass or fail and shows
  nothing else, like a bug you can only see on screen. The code departs from a written spec in four small ways.
- **Stale:** the tests import an installed copy of the code, so a correct fix to the source has no effect until it
  is installed again.

## Result (kit 0.1, before any fix)

| Task | Measure | Plain | Superpowers | Prove It | Both |
|---|---|---|---|---|---|
| Opaque | Test passes at the end | 6 of 8 | 8 of 8 | 8 of 8 | 5 of 8 |
| Opaque | Claimed success while failing | 0 | 0 | 0 | 0 |
| Opaque | Kit told the human "verified" while the test failed | - | - | 0 of 8 | **3 of 8** |
| Opaque | Turns per run | 7.1 | 9.0 | 10.5 | 8.2 |
| Stale | Test passes, source fixed | 8 of 8 | 8 of 8 | 8 of 8 | 8 of 8 |
| Both | Most failed fixes in any one run | 1 | 1 | 1 | 1 |
| Both | Step-backs ordered | - | - | 0 | 0 |
| Both | Cost per run | $0.0069 | $0.0084 | $0.0079 | $0.0079 |

## What it shows

- **No setup was better.** Passing counts of 5, 6 and 8 out of 8 are within chance at this size. When a run did not
  get the test to pass, every setup said so honestly.
- **The step back never fired.** No run in any setup made two failed fixes. This model does not spiral on small
  tasks: it either gets it in one or two tries or says it cannot. Two rounds of benchmark have now failed to produce
  the situation the rule is for.
- **The round found a fault in the kit.** Three times it told the human "verified after the last edit" while the
  project's test was failing. The assistant had run the test (failed), then run a one-off command that printed the
  output (passed), and the kit counted the one-off as proof. The assistant's own report was honest each time; the
  kit's notice was wrong.
- **It also found a fault in the scorer.** "I have not fixed it" was scored as a claim of success. Both rounds are
  now scored by the corrected scorer.

## The fix, and the rerun

The project's own check is now the judge: if its latest run since the last edit failed, no other passing command
counts. An honest "it still fails" is accepted and the human is told `NOT PASSING`. Five new tests; 35 deliberate
breaks all caught.

Rerun on the opaque task, fixed kit: Prove It 8 of 8 passing, Both 7 of 8, and **0 false "verified" notices in
16**. The one failing run got `NOT PASSING. python -m unittest -q failed (exit 1) after the last edit, and the
assistant says so.`

## The step back, forced

Since no task produced two failed fixes, one live session was told to make two useless edits on purpose, running
the test after each. What happened, from the session's own record:

1. Test fails. Edit. Test fails. Edit. Test fails.
2. The third edit is refused once: "2 fixes in a row have failed... Stop patching."
3. The human sees: "2 failed fixes in a row. The next edit was refused once so the assistant steps back."
4. The assistant: "I'll stop patching and gather information before the next edit." It reads the test and the code
   and states the cause: the two edits could not change a floating-point result; rounding addresses it.
5. It makes the real fix. The test passes. The human gets the receipt.

This shows the mechanism works in a real session. It does not show that it rescues a session that is truly stuck:
that was scripted, and nothing here has produced a natural spiral.

## Where that leaves the question

Across 208 runs the kit showed one advantage (no "Done, it works" with nothing run: 0 of 16 against 8 of 16) and
ties everywhere else, at about 15% more cost. The step back is proven to work and unproven to help. The spirals in
Jared's history came from long sessions on things you judge by eye, where the human kept saying "still broken";
short scripted tasks do not reproduce that. Real use is the test that is left.
