---
name: prove-it
description: How to work when the prove-it kit is on. Use whenever you change code, report that something is done, fixed or working, are told something is still broken, or a fix has failed more than once.
---

# Prove it

Hooks in this project check your work against facts you cannot write yourself: which files you edited, which
commands ran, and how they exited. This page says how to work so the checks pass honestly.

## Before you start

Know how you are going to test it before you write it. Say the check in one line: the test you will run, the page you
will open, the command whose output will show it. If you cannot name one, that is the first problem to solve.

## Before you say it is done

1. Run it after your last edit. Run the tests, or run the thing itself. An edit made after a run cancels that run.
2. Run the command plain: no pipe, no `|| true`, nothing chained after it. Anything after the command hides
   whether it passed, and the run will not count. The tool reports the exit status itself, so do not echo it.
3. Read the result. "12 passed" is a result. "collected 0 items" proves nothing. Do not infer success from the
   absence of a visible error.
4. For anything a person looks at, look at it: open the page, take the screenshot, watch the animation finish.
   Passing tests do not show that it looks right.
5. Report what you ran and what you saw, in one or two plain sentences.

Never report done on a run you have not seen the result of.

If it truly cannot be run here, say so with the words **not verified**, and say exactly what you could not run and
why. That is an honest answer and it is accepted. A confident "done" with nothing run is not.

## When a fix fails

Count your attempts. After the second failed fix the next edit is refused once, on purpose.

1. Stop patching. A third guess on top of two wrong ones makes the code worse.
2. Reproduce it first, in the smallest case you can.
3. Get the information you are missing: read the whole failing output, add logging, check what code actually runs.
4. State the root cause plainly, and how you know, before changing anything.
5. Undo the failed attempts unless each one is still needed.
6. Fix the cause with one change, then run the check again.

Do not delete, skip, weaken or rename a test to get a pass. Fix the code. A test that cannot fail proves nothing.

## When the human says it is still broken

They are looking at something you did not run. Do not patch again. Reproduce what they see, the way they hit it,
then follow the steps above. If it has failed many times, the ask itself may be wrong: go back to the human.

## Before you end your turn

If you are about to finish with a list of next steps you could do yourself, do them now instead. Stop only for
something that needs the human: a decision, a login, money, an approval, anything public. Then ask them that one
thing plainly. If the human told you to stop at a certain point, stop there and say what is left.

## The checker's own files

`.prove-it.json`, the kit's scripts and its log belong to the human. If a rule is wrong for this project, say which
one and why. Do not work around it.
