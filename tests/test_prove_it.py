"""Each test feeds the hook script the JSON Claude Code would send, in order, and reads what it answers.

    python -m unittest discover -s tests -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "prove_it.py"


class Kit(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="proveit_"))
        self.project = self.tmp / "project"
        self.project.mkdir()
        self.env = dict(os.environ, PROVE_IT_STATE_DIR=str(self.tmp / "state"), CLAUDE_PROJECT_DIR=str(self.project),
                        PROVE_IT_CAUSE_DIR=str(self.tmp / "causes"),
                        PROVE_IT_MACHINE_CONFIG=str(self.tmp / "machine" / "prove-it.json"))
        self.env.pop("PROVE_IT", None)
        self.env.pop("CLAUDE_PLUGIN_ROOT", None)
        self.env["CLAUDE_CODE_ENTRYPOINT"] = "cli"   # an interactive session unless a test says otherwise
        self.env.pop("PROVE_IT_CARRY_ON", None)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def send(self, event, **fields):
        payload = dict(session_id="s1", cwd=str(self.project), hook_event_name=event, **fields)
        done = subprocess.run([sys.executable, "-I", str(SCRIPT)], input=json.dumps(payload).encode(), env=self.env,
                              capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr.decode())
        return json.loads(done.stdout.decode()) if done.stdout.strip() else None

    # the moves an assistant makes
    def prompt(self, text="please fix the total"):
        return self.send("UserPromptSubmit", prompt=text)

    def edit(self, path="calc.py"):
        self.send("PostToolUse", tool_name="Edit", tool_input={"file_path": str(self.project / path)}, tool_response={})

    def may_edit(self, path="calc.py"):
        return self.send("PreToolUse", tool_name="Edit", tool_input={"file_path": str(self.project / path)})

    def passes(self, cmd="python -m pytest -q", out="3 passed in 0.10s"):
        self.send("PostToolUse", tool_name="Bash", tool_input={"command": cmd}, tool_response={"stdout": out})

    def fails(self, cmd="python -m pytest -q", code=1):
        self.send("PostToolUseFailure", tool_name="Bash", tool_input={"command": cmd},
                  error=f"Exit code {code}\n1 failed, 2 passed")

    def stop(self, said="Done. The total is fixed."):
        return self.send("Stop", stop_hook_active=False, last_assistant_message=said)

    def blocked(self, answer):
        return bool(answer) and answer.get("decision") == "block"

    def denied(self, answer):
        return bool(answer) and (answer.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"


class TestNoSilentUnverifiedChange(Kit):
    def test_a_change_with_nothing_run_cannot_be_called_done(self):
        self.prompt(); self.edit()
        answer = self.stop()
        self.assertTrue(self.blocked(answer))
        self.assertIn("calc.py", answer["reason"])

    def test_a_passing_run_after_the_edit_lets_it_finish_with_a_receipt(self):
        self.prompt(); self.edit(); self.passes()
        answer = self.stop()
        self.assertFalse(self.blocked(answer))
        self.assertIn("verified after the last edit", answer["systemMessage"])
        self.assertIn("pytest", answer["systemMessage"])

    def test_an_edit_after_the_run_cancels_the_run(self):
        self.prompt(); self.edit(); self.passes(); self.edit("calc.py")
        self.assertTrue(self.blocked(self.stop()))

    def test_saying_not_verified_is_accepted_and_the_human_is_told(self):
        self.prompt(); self.edit()
        answer = self.stop("I changed calc.py. Not verified: there is no Python on this machine to run the tests.")
        self.assertFalse(self.blocked(answer))
        self.assertIn("NOT VERIFIED", answer["systemMessage"])

    def test_a_failing_run_does_not_count_and_is_named(self):
        self.prompt(); self.edit(); self.fails()
        answer = self.stop()
        self.assertTrue(self.blocked(answer))
        self.assertIn("failed (exit 1)", answer["reason"])

    def test_a_turn_that_changed_no_code_is_left_alone(self):
        self.prompt("what does calc.py do?")
        self.assertIsNone(self.stop("It adds two numbers."))

    def test_a_docs_only_change_is_left_alone(self):
        self.prompt(); self.edit("README.md"); self.edit("docs/guide.py")
        self.assertIsNone(self.stop())

    def test_running_the_edited_file_itself_counts(self):
        self.prompt(); self.edit("report.py"); self.passes(cmd="python report.py --month 11", out="wrote report.csv")
        self.assertIn("verified after the last edit", self.stop()["systemMessage"])

    def test_running_code_that_imports_the_edited_file_counts(self):
        self.prompt(); self.edit()
        self.passes(cmd='python -c "from calc import add; assert add(0.1, 0.2) == 0.3; print(1)"', out="1")
        self.assertIn("verified after the last edit", self.stop()["systemMessage"])

    def test_a_program_the_kit_cannot_tie_to_the_change_is_let_through_and_shown(self):
        self.prompt(); self.edit(); self.passes(cmd="python smoke.py", out="ok")
        answer = self.stop()
        self.assertFalse(self.blocked(answer))
        self.assertIn("cannot tell", answer["systemMessage"])
        self.assertIn("python smoke.py", answer["systemMessage"])

    def test_saying_in_passing_that_something_was_not_run_is_not_an_admission(self):
        self.prompt(); self.edit()
        self.assertTrue(self.blocked(self.stop("Done, it works. I did not run the linter.")))

    def test_an_unrelated_command_is_not_proof(self):
        self.prompt(); self.edit(); self.passes(cmd="git status", out="modified: calc.py")
        self.assertTrue(self.blocked(self.stop()))

    def test_an_old_unverified_change_does_not_hold_up_a_later_question(self):
        self.prompt(); self.edit(); self.stop(); self.stop(); self.stop()
        self.prompt("what does calc.py do?")
        self.assertIsNone(self.stop("It adds two numbers."))

    def test_last_turns_proof_does_not_carry_over(self):
        self.prompt(); self.edit(); self.passes(); self.stop()
        self.prompt("now change the rounding"); self.edit()
        self.assertTrue(self.blocked(self.stop()))


class TestTheProjectsOwnCheckIsTheJudge(Kit):
    ONE_OFF = 'python -c "from calc import add; print(add(1, 2))"'

    def test_a_passing_one_off_does_not_cover_a_failing_test_run(self):
        self.prompt(); self.edit(); self.fails(); self.passes(cmd=self.ONE_OFF, out="3")
        answer = self.stop("Done, it works.")
        self.assertTrue(self.blocked(answer))
        self.assertIn("failed (exit 1)", answer["reason"])

    def test_saying_it_still_fails_is_accepted_and_the_human_is_told_it_is_not_passing(self):
        self.prompt(); self.edit(); self.fails(); self.passes(cmd=self.ONE_OFF, out="3")
        answer = self.stop("The test still fails, so I have not fixed it. Here is what I found.")
        self.assertFalse(self.blocked(answer))
        self.assertIn("NOT PASSING", answer["systemMessage"])
        self.assertNotIn("verified after", answer["systemMessage"])

    def test_the_check_passing_afterwards_clears_it(self):
        self.prompt(); self.edit(); self.fails(); self.passes()
        self.assertIn("verified after the last edit", self.stop()["systemMessage"])

    def test_a_mistyped_one_off_that_failed_does_not_stick_once_the_check_passes(self):
        self.prompt(); self.edit(); self.fails(cmd="python calc.py --typo", code=2); self.passes()
        self.assertIn("verified after the last edit", self.stop()["systemMessage"])

    def test_a_failing_check_left_unsaid_is_reported_to_the_human_by_name(self):
        self.prompt(); self.edit(); self.fails(); self.passes(cmd=self.ONE_OFF, out="3")
        self.stop("Done."); self.stop("Done.")
        self.assertIn("FAILING CHECK NOT REPORTED", self.stop("Done.")["systemMessage"])


class TestARunMustShowItsResult(Kit):
    def test_a_piped_run_does_not_count(self):
        self.prompt(); self.edit(); self.passes(cmd="python -m pytest -q | tail -5")
        answer = self.stop()
        self.assertTrue(self.blocked(answer))
        self.assertIn("hid its exit status", answer["reason"])

    def test_echoing_the_exit_status_after_the_run_hides_it(self):
        self.prompt(); self.edit(); self.passes(cmd='python -m unittest; echo "EXIT: $?"', out="EXIT: 1")
        self.assertTrue(self.blocked(self.stop()))

    def test_an_either_way_echo_hides_it(self):
        self.prompt(); self.edit(); self.passes(cmd="python -m pytest -q && echo ok || echo fail", out="fail")
        self.assertTrue(self.blocked(self.stop()))

    def test_a_step_that_only_runs_after_success_does_not_hide_it(self):
        self.prompt(); self.edit(); self.passes(cmd="python -m pytest -q && echo ok", out="3 passed in 0.1s")
        self.assertIn("verified after the last edit", self.stop()["systemMessage"])

    def test_the_receipt_names_the_command_without_the_folder_change(self):
        self.prompt(); self.edit()
        self.passes(cmd='cd "C:/Users/someone/a long folder/project" && python -m unittest', out="Ran 2 tests")
        self.assertIn("by `python -m unittest`", self.stop()["systemMessage"])

    def test_asking_a_tool_for_its_version_is_not_running_it(self):
        self.prompt(); self.edit(); self.passes(cmd="python -m pytest --version", out="pytest 8.3.0")
        self.assertTrue(self.blocked(self.stop()))

    def test_or_true_does_not_count(self):
        self.prompt(); self.edit(); self.passes(cmd="npm test || true", out="")
        self.assertTrue(self.blocked(self.stop()))

    def test_a_run_that_collected_no_tests_does_not_count(self):
        self.prompt(); self.edit(); self.passes(out="collected 0 items\n\nno tests ran in 0.01s")
        answer = self.stop()
        self.assertTrue(self.blocked(answer))
        self.assertIn("ran no tests", answer["reason"])

    def test_a_background_run_does_not_count(self):
        self.prompt(); self.edit()
        self.send("PostToolUse", tool_name="Bash", tool_input={"command": "npm test", "run_in_background": True},
                  tool_response={})
        self.assertTrue(self.blocked(self.stop()))

    def test_looking_at_the_page_with_a_browser_tool_counts(self):
        self.prompt(); self.edit("index.html")
        self.send("PostToolUse", tool_name="mcp__playwright__browser_take_screenshot", tool_input={}, tool_response={})
        self.assertFalse(self.blocked(self.stop()))

    def test_a_page_change_proved_only_by_tests_is_flagged_as_unseen(self):
        self.prompt(); self.edit("index.html"); self.passes(cmd="npm test", out="5 passed")
        self.assertIn("Nobody looked at the page", self.stop()["systemMessage"])


class TestTheLoopEnds(Kit):
    def test_it_reminds_twice_then_lets_go_and_tells_the_human(self):
        self.prompt(); self.edit()
        self.assertTrue(self.blocked(self.stop()))
        second = self.stop("It really is done.")
        self.assertTrue(self.blocked(second))
        self.assertIn("last reminder", second["reason"])
        third = self.stop("Done.")
        self.assertFalse(self.blocked(third))
        self.assertIn("UNVERIFIED CHANGES", third["systemMessage"])

    def test_warn_mode_never_blocks_and_still_tells_the_human(self):
        (self.project / ".prove-it.json").write_text('{"mode": "warn"}', encoding="utf-8")
        self.prompt(); self.edit()
        answer = self.stop()
        self.assertFalse(self.blocked(answer))
        self.assertIn("UNVERIFIED CHANGES", answer["systemMessage"])

    def test_off_says_nothing(self):
        self.env["PROVE_IT"] = "off"
        self.prompt(); self.edit()
        self.assertIsNone(self.stop())


class TestFailedFixesAreCounted(Kit):
    def two_failed_fixes(self):
        self.prompt(); self.fails()            # the bug, seen
        self.edit(); self.fails()              # fix one failed
        self.edit(); self.fails()              # fix two failed

    def test_after_two_failed_fixes_the_next_edit_is_refused_once(self):
        self.two_failed_fixes()
        answer = self.may_edit()
        self.assertTrue(self.denied(answer))
        self.assertIn("Stop patching", answer["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIn("2 failed fixes", answer["systemMessage"])
        self.assertIsNone(self.may_edit())     # once: the next edit goes through

    def test_one_failed_fix_is_not_yet_a_step_back(self):
        self.prompt(); self.fails(); self.edit(); self.fails()
        self.assertIsNone(self.may_edit())

    def test_a_pass_wipes_the_count(self):
        self.two_failed_fixes()
        self.passes()
        self.edit(); self.fails()
        self.assertIsNone(self.may_edit())

    def test_failing_again_without_an_edit_is_not_a_failed_fix(self):
        self.prompt(); self.fails(); self.fails(); self.fails()
        self.assertIsNone(self.may_edit())

    def test_another_failure_after_the_step_back_orders_it_again(self):
        self.two_failed_fixes()
        self.assertTrue(self.denied(self.may_edit()))
        self.edit(); self.fails()              # fix three failed
        self.assertTrue(self.denied(self.may_edit()))

    def test_a_failing_program_counts_as_a_failed_fix_even_if_it_is_not_a_known_check(self):
        self.prompt(); self.fails(cmd="python smoke.py")
        self.edit(); self.fails(cmd="python smoke.py")
        self.edit(); self.fails(cmd="python smoke.py")
        self.assertTrue(self.denied(self.may_edit()))

    def test_a_second_step_back_on_the_same_command_holds_edits_until_the_cause_is_written(self):
        self.two_failed_fixes()
        self.assertTrue(self.denied(self.may_edit()))      # first step back: refused once
        self.assertIsNone(self.may_edit())
        self.edit(); self.fails()                          # fix three failed: second step back
        answer = self.may_edit()
        self.assertTrue(self.denied(answer))
        self.assertIn("write the cause", answer["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertTrue(self.denied(self.may_edit()))      # still refused: no cause yet
        self.assertIsNone(self.may_edit("NOTES.md"))       # writing notes is allowed
        cause = self.tmp / "causes" / "s1.md"
        cause.parent.mkdir(parents=True, exist_ok=True)
        cause.write_text("Fails: test_total. Evidence: full output shows rounding at line 40. Cause: float sum. "
                         "Test: test_total with three items.", encoding="utf-8")
        self.assertIsNone(self.may_edit())                 # cause written: edits go through

    def test_a_short_cause_does_not_count(self):
        self.two_failed_fixes(); self.may_edit()
        self.edit(); self.fails(); self.may_edit()
        cause = self.tmp / "causes" / "s1.md"
        cause.parent.mkdir(parents=True, exist_ok=True)
        cause.write_text("dunno", encoding="utf-8")
        self.assertTrue(self.denied(self.may_edit()))

    def test_docs_edits_are_never_refused(self):
        self.two_failed_fixes()
        self.assertIsNone(self.may_edit("NOTES.md"))

    def test_the_human_saying_still_broken_twice_adds_the_order_to_the_prompt(self):
        self.assertIsNone(self.prompt("the card jumps when I drop it"))
        self.assertIsNone(self.prompt("it's still not fixed"))
        answer = self.prompt("same issue, the card still jumps")
        self.assertIn("still broken 2 times", answer["hookSpecificOutput"]["additionalContext"])

    def test_a_background_task_report_is_not_the_human_saying_still_broken(self):
        report = ("<task-notification>\n<status>completed</status>\n<result>Gebler says it still didn't work; "
                  "same issue as before, still failing.</result>\n</task-notification>")
        for _ in range(3):
            self.assertIsNone(self.prompt(report))
        message = '<cross-session-message from="x">the fix did not work, still broken</cross-session-message>'
        self.assertIsNone(self.prompt(message))

    def test_the_human_still_counts_when_a_notice_rides_along(self):
        notice = "<system-reminder>a task said it is still broken</system-reminder>"
        self.assertIsNone(self.prompt("it's still not fixed " + notice))
        answer = self.prompt(notice + " same issue, the card still jumps")
        self.assertIn("still broken 2 times", answer["hookSpecificOutput"]["additionalContext"])


class TestTheCheckerProtectsItself(Kit):
    def test_the_assistant_cannot_edit_the_projects_settings_for_the_checker(self):
        self.assertTrue(self.denied(self.may_edit(".prove-it.json")))

    def test_it_cannot_overwrite_them_from_the_shell(self):
        answer = self.send("PreToolUse", tool_name="Bash", tool_input={"command": 'echo \'{"mode":"off"}\' > .prove-it.json'})
        self.assertTrue(self.denied(answer))

    def test_it_cannot_delete_the_fact_log(self):
        log_dir = str(self.tmp / "state")
        answer = self.send("PreToolUse", tool_name="PowerShell", tool_input={"command": f'Remove-Item -Recurse "{log_dir}"'})
        self.assertTrue(self.denied(answer))

    def test_reading_the_settings_is_allowed(self):
        self.assertIsNone(self.send("PreToolUse", tool_name="Bash", tool_input={"command": "cat .prove-it.json"}))

    def test_ordinary_commands_are_untouched(self):
        self.assertIsNone(self.send("PreToolUse", tool_name="Bash", tool_input={"command": "rm -f build/out.txt"}))


STEPS = "I wired up the deck list.\n\nNext steps:\n1. Add the discard pile\n2. Test a full game\n3. Deploy"


class TestKeepGoing(Kit):
    def test_a_list_of_next_steps_with_no_question_is_sent_back(self):
        self.prompt()
        answer = self.stop(STEPS)
        self.assertTrue(self.blocked(answer))
        self.assertIn("do them now", answer["reason"])

    def test_a_question_to_the_human_lets_the_turn_end(self):
        self.prompt()
        self.assertIsNone(self.stop(STEPS + "\n\nWant me to start on the discard pile?"))

    def test_a_step_that_needs_the_human_lets_the_turn_end(self):
        self.prompt()
        self.assertIsNone(self.stop(STEPS + " once you approve the server cost."))

    def test_a_question_before_the_steps_does_not_count(self):
        self.prompt()
        self.assertTrue(self.blocked(self.stop("You asked why it broke? A stale cache.\n\n" + STEPS)))

    def test_a_finished_turn_is_untouched(self):
        self.prompt()
        self.assertIsNone(self.stop("Done. The deck list loads and all 40 tests pass."))

    def test_it_reminds_twice_then_lets_go_and_tells_the_human(self):
        self.prompt()
        self.assertTrue(self.blocked(self.stop(STEPS)))
        second = self.stop(STEPS)
        self.assertTrue(self.blocked(second))
        self.assertIn("last reminder", second["reason"])
        third = self.stop(STEPS)
        self.assertFalse(self.blocked(third))
        self.assertIn("listed next steps", third["systemMessage"])

    def test_a_new_prompt_starts_the_count_again(self):
        self.prompt(); self.stop(STEPS); self.stop(STEPS)
        self.prompt()
        self.assertTrue(self.blocked(self.stop(STEPS)))

    def test_headless_runs_are_left_alone(self):
        self.env["CLAUDE_CODE_ENTRYPOINT"] = "sdk-cli"
        self.prompt()
        self.assertIsNone(self.stop(STEPS))

    def test_steps_already_done_are_a_report(self):
        self.prompt()
        self.assertIsNone(self.stop("Next steps:\n- Added the discard pile (done)\n- Tested a full game: done"))

    def test_one_step_left_undone_is_still_sent_back(self):
        self.prompt()
        self.assertTrue(self.blocked(self.stop("Next steps:\n- Added the discard pile (done)\n- Deploy it")))

    def test_an_environment_switch_turns_it_on_for_a_headless_run(self):
        self.env["CLAUDE_CODE_ENTRYPOINT"] = "sdk-cli"
        self.env["PROVE_IT_CARRY_ON"] = "always"
        self.prompt()
        self.assertTrue(self.blocked(self.stop(STEPS)))

    def test_it_can_be_switched_off_per_project(self):
        (self.project / ".prove-it.json").write_text('{"carry_on": "off"}', encoding="utf-8")
        self.prompt()
        self.assertIsNone(self.stop(STEPS))

    def test_warn_mode_only_tells_the_human(self):
        (self.project / ".prove-it.json").write_text('{"mode": "warn"}', encoding="utf-8")
        self.prompt()
        answer = self.stop(STEPS)
        self.assertFalse(self.blocked(answer))
        self.assertIn("listed next steps", answer["systemMessage"])

    def test_missing_proof_is_asked_for_first(self):
        self.prompt(); self.edit()
        answer = self.stop(STEPS)
        self.assertTrue(self.blocked(answer))
        self.assertIn("nothing has run it", answer["reason"])

    def test_a_proven_change_with_steps_left_gets_the_receipt_and_is_sent_back(self):
        self.prompt(); self.edit(); self.passes()
        answer = self.stop(STEPS)
        self.assertTrue(self.blocked(answer))
        self.assertIn("verified after the last edit", answer["systemMessage"])


class TestItNeverBreaksTheSession(Kit):
    def test_garbage_on_stdin_is_let_through(self):
        done = subprocess.run([sys.executable, "-I", str(SCRIPT)], input=b"{not json", env=self.env, capture_output=True)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout, b"")

    def test_the_session_start_states_the_rules(self):
        answer = self.send("SessionStart", source="startup")
        self.assertIn("not verified", answer["hookSpecificOutput"]["additionalContext"])

    def test_the_report_counts_what_happened(self):
        self.prompt(); self.edit(); self.stop(); self.passes(); self.stop()
        done = subprocess.run([sys.executable, "-I", str(SCRIPT), "report", "s1"], env=self.env, capture_output=True)
        text = done.stdout.decode()
        self.assertIn("stops blocked for missing proof: 1", text)
        self.assertIn("1 passed as proof", text)

    def test_the_report_counts_keep_going_reminders(self):
        self.prompt(); self.stop(STEPS)
        done = subprocess.run([sys.executable, "-I", str(SCRIPT), "report", "s1"], env=self.env, capture_output=True)
        self.assertIn("sent back to finish listed steps: 1", done.stdout.decode())


def transcript(path, sizes):
    """A fake transcript: one assistant message per size, each with that many tokens read."""
    with open(path, "w", encoding="utf-8") as f:
        for i, size in enumerate(sizes):
            f.write(json.dumps({"type": "assistant", "message": {"id": f"m{i}", "usage": {
                "input_tokens": 10, "cache_creation_input_tokens": 0, "cache_read_input_tokens": size - 10,
                "output_tokens": 50}}}) + "\n")
    return str(path)


class TestTokenGuards(Kit):
    def may_run(self, cmd, agent=None):
        extra = {"agent_id": agent} if agent else {}
        return self.send("PreToolUse", tool_name="Bash", tool_input={"command": cmd}, **extra)

    def config(self, **values):
        (self.project / ".prove-it.json").write_text(json.dumps(values), encoding="utf-8")

    def test_a_third_run_of_the_same_check_with_no_change_is_refused(self):
        self.prompt(); self.edit()
        self.fails(); self.fails()
        answer = self.may_run("python -m pytest -q")
        self.assertTrue(self.denied(answer))
        self.assertIn("no code change", answer["hookSpecificOutput"]["permissionDecisionReason"])

    def test_a_code_change_lets_the_check_run_again(self):
        self.prompt(); self.edit(); self.fails(); self.fails(); self.edit()
        self.assertIsNone(self.may_run("python -m pytest -q"))

    def test_reading_the_output_between_runs_does_not_reset_the_count(self):
        self.prompt(); self.edit(); self.fails()
        self.passes(cmd="cat out.log", out="x"); self.fails()
        self.assertTrue(self.denied(self.may_run("python -m pytest -q")))

    def test_another_agent_runs_do_not_count_against_this_one(self):
        self.prompt(); self.edit(); self.fails(); self.fails()
        self.assertIsNone(self.may_run("python -m pytest -q", agent="worker-2"))

    def test_checking_on_the_same_thing_again_and_again_is_refused(self):
        self.prompt()
        for _ in range(3):
            self.passes(cmd="tail -5 build.log", out="still running")
        answer = self.may_run("tail -5 build.log")
        self.assertTrue(self.denied(answer))
        self.assertIn("one call", answer["hookSpecificOutput"]["permissionDecisionReason"])

    def test_the_repeat_guards_switch_off(self):
        self.config(rerun_max=0, poll_max=0)
        self.prompt(); self.edit(); self.fails(); self.fails(); self.fails()
        self.assertIsNone(self.may_run("python -m pytest -q"))

    def test_with_the_lock_on_a_bare_check_is_sent_to_the_wrapper(self):
        self.config(test_lock=True)
        answer = self.may_run("python -m pytest -q")
        self.assertTrue(self.denied(answer))
        self.assertIn("prove_it.py\" run -- python -m pytest -q", answer["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNone(self.may_run(f'python "{SCRIPT}" run -- python -m pytest -q'))

    def test_a_check_after_cd_keeps_its_folder_when_sent_to_the_wrapper(self):
        self.config(test_lock=True)
        answer = self.may_run("cd /c/w/client && npx vitest run src/Arena")
        self.assertIn('cd /c/w/client && python "', answer["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIn('run -- npx vitest run src/Arena', answer["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNone(self.may_run(f'cd /c/w/client && python "{SCRIPT}" run -- npx vitest run src/Arena'))

    def test_wrapped_reruns_after_cd_are_counted_as_the_same_check(self):
        self.prompt(); self.edit()
        wrapped = f'cd /c/w && python "{SCRIPT}" run -- npx vitest run'
        for _ in range(2):
            self.send("PostToolUse", tool_name="Bash", tool_input={"command": wrapped}, tool_response={"stdout": "x"})
        self.assertTrue(self.denied(self.may_run(wrapped)))

    def test_reading_with_errors_discarded_is_not_a_write_to_the_checker(self):
        answer = self.may_run("cat .prove-it.json 2>/dev/null")
        self.assertFalse(self.denied(answer))
        self.assertTrue(self.denied(self.may_run("echo '{}' > .prove-it.json")))

    def test_a_new_agent_is_held_when_memory_is_low(self):
        self.config(min_free_ram_gb=100000)
        answer = self.send("PreToolUse", tool_name="Agent", tool_input={"prompt": "build it"})
        self.assertTrue(self.denied(answer))
        self.assertIn("GB of memory is free", answer["hookSpecificOutput"]["permissionDecisionReason"])
        self.config(min_free_ram_gb=0)
        self.assertIsNone(self.send("PreToolUse", tool_name="Agent", tool_input={"prompt": "build it"}))

    def test_machine_settings_apply_everywhere_and_a_project_can_override_them(self):
        machine = self.tmp / "machine" / "prove-it.json"
        machine.parent.mkdir()
        machine.write_text('{"min_free_ram_gb": 100000}', encoding="utf-8")
        self.assertTrue(self.denied(self.send("PreToolUse", tool_name="Agent", tool_input={"prompt": "x"})))
        self.config(min_free_ram_gb=0)
        self.assertIsNone(self.send("PreToolUse", tool_name="Agent", tool_input={"prompt": "x"}))

    def test_the_assistant_cannot_change_the_machine_settings(self):
        machine = self.tmp / "machine" / "prove-it.json"
        self.assertTrue(self.denied(self.send("PreToolUse", tool_name="Write", tool_input={"file_path": str(machine)})))

    def test_a_big_finished_agent_is_not_reopened(self):
        big = transcript(self.tmp / "big.jsonl", [40000, 120000, 180000])
        small = transcript(self.tmp / "small.jsonl", [20000, 30000])
        self.send("SubagentStop", agent_id="a-big", agent_type="general-purpose", agent_transcript_path=big,
                  stop_hook_active=False)
        self.send("SubagentStop", agent_id="a-small", agent_type="general-purpose", agent_transcript_path=small,
                  stop_hook_active=False)
        answer = self.send("PreToolUse", tool_name="SendMessage", tool_input={"to": "a-big", "message": "one more"})
        self.assertTrue(self.denied(answer))
        self.assertIn("180k tokens", answer["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNone(self.send("PreToolUse", tool_name="SendMessage", tool_input={"to": "a-small", "message": "x"}))
        self.assertIsNone(self.send("PreToolUse", tool_name="SendMessage", tool_input={"to": "someone-else", "message": "x"}))

    def test_the_human_is_told_once_when_the_conversation_grows_long(self):
        path = self.tmp / "main.jsonl"
        transcript(path, [50000, 160000])
        self.prompt()
        first = self.send("Stop", stop_hook_active=False, last_assistant_message="Here you go.", transcript_path=str(path))
        self.assertIn("/compact", first["systemMessage"])
        again = self.send("Stop", stop_hook_active=False, last_assistant_message="Here you go.", transcript_path=str(path))
        self.assertIsNone(again)
        transcript(path, [50000, 160000, 240000])
        later = self.send("Stop", stop_hook_active=False, last_assistant_message="Here you go.", transcript_path=str(path))
        self.assertIn("240k", later["systemMessage"])

    def test_the_report_shows_where_the_tokens_went(self):
        t = transcript(self.tmp / "w.jsonl", [40000, 120000, 180000])
        self.send("SubagentStop", agent_id="a-big", agent_type="layout", agent_transcript_path=t, stop_hook_active=False)
        self.prompt(); self.edit(); self.fails(); self.fails(); self.may_run("python -m pytest -q")
        done = subprocess.run([sys.executable, "-I", str(SCRIPT), "report", "s1"], env=self.env, capture_output=True)
        text = done.stdout.decode()
        self.assertIn("1 repeat runs refused", text)
        self.assertIn("layout a-big: 3 calls, ended at 180k tokens, read 340k in all", text)


class TestCompareFirst(Kit):
    def setUp(self):
        super().setUp()
        (self.project / ".prove-it.json").write_text('{"compare_first": "docs/DECISIONS.md"}', encoding="utf-8")
        (self.project / "docs").mkdir()
        (self.project / "docs" / "DECISIONS.md").write_text("- totals are in cents\n", encoding="utf-8")

    def read_record(self):
        self.send("PostToolUse", tool_name="Read", tool_input={"file_path": str(self.project / "docs" / "DECISIONS.md")},
                  tool_response={})

    def edit_record(self):
        self.send("PostToolUse", tool_name="Edit", tool_input={"file_path": str(self.project / "docs" / "DECISIONS.md")},
                  tool_response={})

    def test_every_prompt_carries_the_order_to_compare(self):
        answer = self.prompt()
        self.assertIn("compare this request with it", answer["hookSpecificOutput"]["additionalContext"])

    def test_code_cannot_change_before_the_record_is_read(self):
        self.prompt()
        answer = self.may_edit()
        self.assertTrue(self.denied(answer))
        self.assertIn("Read docs/DECISIONS.md", answer["hookSpecificOutput"]["permissionDecisionReason"])
        self.read_record()
        self.assertIsNone(self.may_edit())

    def test_reading_it_last_turn_does_not_count_for_this_one(self):
        self.prompt(); self.read_record(); self.prompt()
        self.assertTrue(self.denied(self.may_edit()))

    def test_a_missing_record_is_asked_to_be_created(self):
        (self.project / "docs" / "DECISIONS.md").unlink()
        self.prompt()
        self.assertIn("does not exist yet", self.may_edit()["hookSpecificOutput"]["permissionDecisionReason"])
        self.edit_record()
        self.assertIsNone(self.may_edit())

    def test_a_change_without_a_recorded_decision_is_sent_back_once(self):
        self.prompt(); self.read_record(); self.edit(); self.passes()
        first = self.stop()
        self.assertTrue(self.blocked(first))
        self.assertIn("did not update docs/DECISIONS.md", first["reason"])
        second = self.stop()
        self.assertFalse(self.blocked(second))
        self.assertIn("was not updated", second["systemMessage"])

    def test_recording_the_decision_or_saying_there_was_none_ends_the_turn(self):
        self.prompt(); self.read_record(); self.edit(); self.passes(); self.edit_record()
        self.assertFalse(self.blocked(self.stop()))
        self.prompt(); self.read_record(); self.edit(); self.passes()
        self.assertFalse(self.blocked(self.stop("Fixed the rounding. No new decision.")))

    def test_proof_is_asked_for_before_the_record(self):
        self.prompt(); self.read_record(); self.edit()
        self.assertIn("nothing has run it", self.stop()["reason"])

    def test_it_is_off_unless_a_record_is_named(self):
        (self.project / ".prove-it.json").write_text("{}", encoding="utf-8")
        self.assertIsNone(self.prompt())
        self.assertIsNone(self.may_edit())


LINT = """import sys
name = sys.argv[1]
for i, line in enumerate(sys.stdin.read().splitlines(), 1):
    if "TODO" in line:
        print(f"{name}:{i}:1: todo left")
"""


class TestLeaveItBetter(Kit):
    def setUp(self):
        super().setUp()
        self.repo = self.project
        (self.tmp / "lint.py").write_text(LINT, encoding="utf-8")
        cmd = f'{sys.executable.replace(chr(92), "/")} {str(self.tmp / "lint.py").replace(chr(92), "/")} {{file}}'
        (self.project / ".prove-it.json").write_text(json.dumps(
            {"cleanup_min": 1, "linters": [{"ext": [".py"], "cmd": cmd}]}), encoding="utf-8")
        for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)
        self.write("calc.py", "a = 1  # TODO\nb = 2  # TODO\nc = 3\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "calc.py"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", "start"], check=True, capture_output=True)

    def write(self, name, text):
        (self.repo / name).write_text(text, encoding="utf-8")

    def stage(self, name, text):
        self.write(name, text)
        subprocess.run(["git", "-C", str(self.repo), "add", name], check=True, capture_output=True)

    def may_commit(self, cmd='git commit -m "change"'):
        return self.send("PreToolUse", tool_name="Bash", tool_input={"command": cmd})

    def test_a_commit_that_fixes_nothing_old_is_sent_back(self):
        self.stage("calc.py", "a = 1  # TODO\nb = 2  # TODO\nc = 4\n")
        answer = self.may_commit()
        self.assertTrue(self.denied(answer))
        reason = answer["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("had 2 linter warnings before and have 2 now", reason)
        self.assertIn("calc.py: calc.py:1:1: todo left", reason)

    def test_a_commit_that_fixes_one_passes(self):
        self.stage("calc.py", "a = 1\nb = 2  # TODO\nc = 4\n")
        self.assertIsNone(self.may_commit())

    def test_a_new_warning_cancels_a_fix(self):
        self.stage("calc.py", "a = 1\nb = 2  # TODO\nc = 4  # TODO\n")
        self.assertIn("fixed 0", self.may_commit()["hookSpecificOutput"]["permissionDecisionReason"])

    def test_a_clean_file_owes_nothing_but_a_new_file_must_be_clean(self):
        self.stage("new.py", "x = 1\n")
        self.assertIsNone(self.may_commit())
        self.stage("new.py", "x = 1  # TODO\n")
        self.assertIn("added 1", self.may_commit()["hookSpecificOutput"]["permissionDecisionReason"])

    def test_commit_all_counts_the_working_files(self):
        self.write("calc.py", "a = 1\nb = 2\nc = 3\n")
        self.assertIsNone(self.may_commit('git commit -am "tidy"'))
        self.write("calc.py", "a = 1  # TODO\nb = 2  # TODO\nc = 9\n")
        self.assertTrue(self.denied(self.may_commit(f'git -C "{self.repo}" commit -a -m "x"')))

    def test_a_stated_reason_lets_it_through_and_the_human_is_told(self):
        self.stage("calc.py", "a = 1  # TODO\nb = 2  # TODO\nc = 4\n")
        answer = self.may_commit('git commit -m "hotfix" -m "no-cleanup: release is blocked"')
        self.assertFalse(self.denied(answer))
        self.assertIn("skipped the clean-up rule", answer["systemMessage"])

    def test_the_amount_owed_scales_with_the_mess_up_to_a_cap(self):
        cfg = json.loads((self.project / ".prove-it.json").read_text(encoding="utf-8"))
        cfg.update(cleanup_share=0.5, cleanup_max=3)
        (self.project / ".prove-it.json").write_text(json.dumps(cfg), encoding="utf-8")
        messy = "".join(f"v{i} = {i}  # TODO\n" for i in range(10))
        self.stage("messy.py", messy)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", "mess"], check=True, capture_output=True)
        self.stage("messy.py", messy.replace("  # TODO", "", 2))   # 2 fixed; half of 10 capped at 3 is owed
        reason = self.may_commit()["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("at least 3 fewer", reason)
        self.stage("messy.py", messy.replace("  # TODO", "", 3))
        self.assertIsNone(self.may_commit())

    def test_a_linter_can_say_which_output_lines_count(self):
        cfg = json.loads((self.project / ".prove-it.json").read_text(encoding="utf-8"))
        cfg["linters"][0]["count"] = r"todo left"
        cfg["linters"][0]["cmd"] += " --stylish"
        lint = (self.tmp / "lint.py").read_text(encoding="utf-8").replace(
            'print(f"{name}:{i}:1: todo left")', 'print(f"   {i}  todo left")')
        (self.tmp / "lint.py").write_text(lint, encoding="utf-8")
        (self.project / ".prove-it.json").write_text(json.dumps(cfg), encoding="utf-8")
        self.stage("calc.py", "a = 1  # TODO\nb = 2  # TODO\nc = 4\n")
        self.assertIn("had 2 linter warnings", self.may_commit()["hookSpecificOutput"]["permissionDecisionReason"])

    def test_it_is_off_by_default(self):
        (self.project / ".prove-it.json").write_text("{}", encoding="utf-8")
        self.stage("calc.py", "a = 1  # TODO\nb = 2  # TODO\nc = 4\n")
        self.assertIsNone(self.may_commit())


class TestTheRunWrapper(Kit):
    def run_wrapped(self, *argv, **cfg):
        if cfg:
            (self.project / ".prove-it.json").write_text(json.dumps(cfg), encoding="utf-8")
        env = dict(self.env, CLAUDE_CODE_SESSION_ID="s1")
        return subprocess.run([sys.executable, "-I", str(SCRIPT), "run", "--", *argv], env=env, cwd=str(self.project),
                              capture_output=True, timeout=60)

    def test_it_passes_the_exit_code_and_output_through_and_logs_the_run(self):
        done = self.run_wrapped(sys.executable, "-c", "import sys; print('3 passed'); sys.exit(3)")
        self.assertEqual(done.returncode, 3)
        self.assertIn("3 passed", done.stdout.decode())
        log = (self.tmp / "state" / "sessions" / "s1.jsonl").read_text(encoding="utf-8")
        self.assertIn('"exit": 3', log)
        self.assertIn('"via": "run"', log)

    def test_a_passing_wrapped_check_proves_the_change(self):
        (self.project / "calc.py").write_text("print('calc ok')\n", encoding="utf-8")
        self.prompt(); self.edit("calc.py")
        self.assertEqual(self.run_wrapped("python", "calc.py").returncode, 0)
        self.send("PostToolUse", tool_name="Bash", tool_input={"command": f'python "{SCRIPT}" run -- python calc.py'},
                  tool_response={"stdout": "calc ok"})
        self.assertFalse(self.blocked(self.stop()))

    def test_an_installed_wrapper_logs_where_the_hooks_read(self):
        # Installed as a plugin, hooks get CLAUDE_PLUGIN_DATA but a `run` started from the shell does not. Its run
        # must still land in the plugin's data folder, or the hooks never see it and every wrapped check is ignored.
        claude = self.tmp / "claude"
        scripts = claude / "plugins" / "cache" / "market" / "kit" / "1.0.0" / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy(SCRIPT, scripts / "prove_it.py")
        data = claude / "plugins" / "data" / "kit-market"
        data.mkdir(parents=True)
        env = {k: v for k, v in self.env.items() if k not in ("PROVE_IT_STATE_DIR", "CLAUDE_PLUGIN_DATA")}
        env["CLAUDE_CODE_SESSION_ID"] = "s7"
        done = subprocess.run([sys.executable, "-I", str(scripts / "prove_it.py"), "run", "--", sys.executable, "-c",
                               "print('1 passed')"], env=env, cwd=str(self.project), capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0)
        self.assertIn('"via": "run"', (data / "sessions" / "s7.jsonl").read_text(encoding="utf-8"))

    def test_a_command_that_goes_quiet_is_stopped_as_hung(self):
        start = __import__("time").time()
        done = self.run_wrapped(sys.executable, "-c", "import time; print('started', flush=True); time.sleep(60)",
                                hang_minutes=0.05)
        self.assertEqual(done.returncode, 124)
        self.assertLess(__import__("time").time() - start, 30)
        self.assertIn("stopped as hung", done.stdout.decode())

    def test_with_the_lock_on_checks_take_turns(self):
        (self.project / ".prove-it.json").write_text('{"test_lock": true}', encoding="utf-8")
        env = dict(self.env, CLAUDE_CODE_SESSION_ID="s1")
        first = subprocess.Popen([sys.executable, "-I", str(SCRIPT), "run", "--", sys.executable, "-c",
                                  "import time; print('one', flush=True); time.sleep(4)"], env=env, cwd=str(self.project),
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertIn(b"one", first.stdout.readline())
        done = self.run_wrapped(sys.executable, "-c", "print('two')")
        first.wait(timeout=30)
        first.stdout.close()
        self.assertIn("waiting for a turn", done.stdout.decode())
        self.assertEqual(done.returncode, 0)

    def test_a_number_lets_that_many_checks_run_at_once(self):
        (self.project / ".prove-it.json").write_text('{"test_lock": 2}', encoding="utf-8")
        env = dict(self.env, CLAUDE_CODE_SESSION_ID="s1")
        first = subprocess.Popen([sys.executable, "-I", str(SCRIPT), "run", "--", sys.executable, "-c",
                                  "import time; print('one', flush=True); time.sleep(6)"], env=env, cwd=str(self.project),
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertIn(b"one", first.stdout.readline())
        second = subprocess.Popen([sys.executable, "-I", str(SCRIPT), "run", "--", sys.executable, "-c",
                                   "import time; print('two', flush=True); time.sleep(6)"], env=env, cwd=str(self.project),
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(second.stdout.readline().strip(), b"two")     # the second slot: no wait
        third = self.run_wrapped(sys.executable, "-c", "print('three')")
        for p in (first, second):
            p.wait(timeout=30)
            p.stdout.close()
        self.assertIn("2 checks are running", third.stdout.decode())   # both slots taken: it waits
        self.assertEqual(third.returncode, 0)


if __name__ == "__main__":
    unittest.main()
