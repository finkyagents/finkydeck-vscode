"""The tests that fail on Windows because the deck does not yet do there what they check, listed by the gap in the
deck behind them. On Windows each is skipped with its gap as the reason; elsewhere they all run. A change that closes
a gap deletes its list, and the Windows run in CI then shows whether anything of it still fails."""

import sys
import unittest

TURNS = ("a turn's start renames its record while the waiter holds it open, and passes the waiter its lock with "
         "pass_fds: Windows allows neither")
COMMANDS = ("the deck starts gh and an agent's status command by their bare names, and Windows starts only an .exe "
            "that way, not the .cmd that a test's fake or an npm install is")
STOP = "stopping the deck leaves a command it runs on Windows going until the command's timeout"
ENVIRONMENT = "the deck reads a process's environment with macOS's sysctl"
PATHS = ("the deck writes a path as POSIX does where Windows reads it otherwise: quoted for a POSIX shell in a fix "
         "doctor shows, and after a slash in the permission rule that keeps an added folder read-only")
PRIVATE = "a review's result is kept private by its mode alone, which Windows does not read"

GAPS = {
    TURNS: """
        test_copilot.CopilotTaskTest.test_a_claude_session_list_that_fails_stops_neither_copilot_s_tasks_nor_holds_claude_s
        test_copilot.CopilotTaskTest.test_a_copilot_home_relative_to_the_turn_s_folder_is_noted_as_the_absolute_folder_copilot_used
        test_copilot.CopilotTaskTest.test_a_copilot_turn_gets_only_its_own_project_s_pass_env_as_it_starts_and_as_it_is_answered
        test_copilot.CopilotTaskTest.test_a_deck_home_relative_to_the_deck_s_folder_gives_copilot_the_copy_s_absolute_folder
        test_copilot.CopilotTaskTest.test_a_dev_stage_on_copilot_runs_the_skill_from_the_skills_path_as_a_copy_outside_the_worktree
        test_copilot.CopilotTaskTest.test_a_dev_task_runs_on_copilot_to_a_reviewed_pull_request_with_its_credits_capped
        test_copilot.CopilotTaskTest.test_a_revision_short_of_copilot_s_least_holds_before_its_round_and_retry_starts_it_once_the_cap_is_raised
        test_copilot.CopilotTaskTest.test_a_turn_is_still_followed_after_its_project_moves_its_worker_to_claude
        test_copilot.CopilotTaskTest.test_a_turn_stopped_at_copilot_s_rate_limit_holds_its_task_with_retry_since_nothing_would_wake_it
        test_copilot.CopilotTaskTest.test_attach_keeps_to_the_copilot_home_the_turns_ran_with_after_the_project_stops_passing_it
        test_copilot.CopilotTaskTest.test_attach_opens_its_terminal_on_the_copilot_home_the_turns_ran_with
        test_copilot.CopilotTaskTest.test_attach_opens_on_the_home_of_the_turn_that_named_the_session_not_a_later_one_that_named_none
        test_copilot.CopilotTaskTest.test_the_copy_for_copilot_takes_a_name_no_skill_copilot_finds_before_it_has
        test_copilot.CopilotTaskTest.test_the_copy_of_a_skill_with_a_long_name_takes_one_copilot_accepts
        test_copilot.CopilotTaskTest.test_the_deck_s_loop_runs_a_copilot_task_with_no_claude_neither_trusting_its_folder_nor_reading_its_usage
        test_copilot.CopilotTurnTest.test_a_first_turn_runs_copilot_p_on_the_role_s_model_effort_and_what_is_left_of_the_cap
        test_copilot.CopilotTurnTest.test_a_turn_fails_with_copilot_s_error_or_stops_at_a_rate_limit
        test_copilot.CopilotTurnTest.test_an_answer_resumes_copilot_s_own_session_as_the_first_turn_ran_and_its_credits_count_once
        test_copilot.CopilotTurnTest.test_attach_resumes_copilot_s_own_session_once_its_turn_is_over
        test_copilot.CopilotTurnTest.test_every_turn_finds_the_skills_the_deck_delivered_ahead_of_the_owners_own_added_folders
        test_turns.ExitStatusTest.test_the_waiter_writes_how_the_command_ended_and_holds_the_lock_while_it_runs
        test_turns.TurnTaskTest.test_a_running_turn_is_not_attachable_and_a_task_with_no_cap_runs_on
        test_turns.TurnTaskTest.test_a_task_whose_turns_reach_their_agent_s_cap_is_held_and_its_turn_stopped
        test_turns.TurnTaskTest.test_retry_with_the_cap_unchanged_holds_the_task_again_and_starts_no_turn
        test_turns.TurnTaskTest.test_the_owner_answers_a_question_the_agent_ended_its_turn_on_and_the_next_turn_sees_it
        test_turns.TurnTest.test_a_last_result_without_a_newline_is_read_once_the_turn_ended
        test_turns.TurnTest.test_a_later_turn_of_the_session_is_the_one_followed
        test_turns.TurnTest.test_a_next_turn_runs_as_the_first_turn_that_started_did_after_one_that_could_not
        test_turns.TurnTest.test_a_relative_deck_home_still_gets_the_turn_s_exit_status
        test_turns.TurnTest.test_a_turn_fails_on_a_non_zero_exit_or_when_its_stream_says_so
        test_turns.TurnTest.test_a_turn_is_listed_from_the_moment_it_starts_and_one_that_cannot_start_hides_no_earlier_turn
        test_turns.TurnTest.test_a_turn_runs_detached_and_the_deck_reads_its_result_after_restarting_mid_turn
        test_turns.TurnTest.test_a_turn_stopped_at_a_limit_reads_limited_and_going_on_resumes_it
        test_turns.TurnTest.test_a_turn_that_asks_waits_and_an_answer_resumes_the_agent_s_own_session_with_it
        test_turns.TurnTest.test_a_turn_whose_process_is_gone_without_an_exit_status_has_failed
        test_turns.TurnTest.test_a_turn_whose_waiter_alone_is_gone_runs_until_its_agent_ends
        test_turns.TurnTest.test_an_answer_needs_a_session_of_the_agent_s_own_to_resume
        test_turns.TurnTest.test_an_answer_that_cannot_be_a_command_argument_is_refused_and_the_question_still_waits
        test_turns.TurnTest.test_attach_opens_the_agent_s_own_session_once_its_turn_ended
        test_turns.TurnTest.test_attach_takes_only_an_own_session_id_that_is_a_session_id
        test_turns.TurnTest.test_only_a_task_s_session_name_starts_a_turn_and_an_agent_lists_only_its_own_turns
        test_turns.TurnTest.test_stop_ends_a_running_turn_and_its_agent_and_the_turn_reads_stopped
        test_turns.TurnTest.test_stop_ends_what_the_turn_started_that_ignores_being_asked_and_holds_no_lock
        test_turns.TurnTest.test_stop_forces_a_turn_that_ignores_being_asked_and_leaves_an_ended_turn_alone
        test_turns.TurnTest.test_what_a_session_used_adds_up_its_turns
    """,
    COMMANDS: """
        test_tasks.TasksTest.test_a_run_issue_gives_the_session_its_text_without_gh_on_the_path
        test_agent_probe.SigninTest.test_a_status_command_that_gives_no_answer_is_written_down_apart_from_the_deck_letting_it_start
        test_cli.CarriedCommandLineTest.test_add_project_or_config_set_before_init_writes_the_roles_of_the_agents_it_finds
        test_cli.CarriedCommandLineTest.test_doctor_init_and_add_project_as_the_extension_runs_them
        test_cli.CarriedCommandLineTest.test_init_writes_the_roles_of_the_agents_it_finds_installed_and_not_signed_out
        test_cli.CommandLineTest.test_doctor_checks_copilot_for_a_project_on_it_and_never_shows_a_token
        test_cli.CommandLineTest.test_doctor_reads_copilot_s_sign_in_once_per_environment_and_every_environment_at_once
        test_cli.CommandLineTest.test_doctor_reports_each_agent_by_its_exit_codes_and_never_shows_a_token
        test_copilot.CopilotSignInTest.test_a_credential_the_deck_cannot_look_up_is_not_called_signed_out
        test_copilot.CopilotSignInTest.test_a_record_the_deck_cannot_read_still_leaves_gh_s_sign_in_to_tell
        test_copilot.CopilotSignInTest.test_a_stored_account_whose_credential_is_gone_is_not_a_sign_in_and_gh_s_still_counts
        test_copilot.CopilotSignInTest.test_copilot_is_signed_out_with_no_token_no_stored_account_and_gh_signed_out
        test_copilot.CopilotSignInTest.test_gh_s_sign_in_counts_by_its_exit_code_alone
        test_tools.AgentEnvironmentTest.test_a_launched_session_gets_no_github_token_from_the_deck
        test_tools.AgentEnvironmentTest.test_a_project_passes_more_names_but_never_a_github_one
        test_tools.CodexQuotaTest.test_the_app_server_probe_speaks_its_json_rpc
        test_tools.SupervisorTest.test_a_launched_session_gets_no_github_token_from_the_deck
        test_tools.SupervisorTest.test_a_project_passes_more_names_but_never_a_github_one
    """,
    STOP: """
        test_tools.CommandTest.test_stopping_the_deck_ends_its_commands_and_writes_no_result
        test_windows.CommandEndTest.test_stopping_the_deck_ends_the_command_and_the_child_it_started
    """,
    ENVIRONMENT: """
        test_tools.SupervisorTest.test_the_environment_of_a_process_of_ours_is_read_from_the_system
    """,
    PATHS: """
        test_preflight.PreflightTest.test_an_untrusted_add_dirs_folder_and_a_missing_label_each_give_one_failed_check_naming_its_fix
        test_preflight.PreflightTest.test_with_an_untrusted_add_dirs_folder_and_a_missing_label_fixed_doctor_passes_and_the_task_starts
        test_tasks.TasksTest.test_sessions_get_the_projects_add_dirs_and_its_settings_from_the_deck_home
    """,
    PRIVATE: """
        test_tools.ReviewTest.test_review_errors_and_findings_keep_secrets_out
    """,
}
SKIPPED = {name: reason for reason, names in GAPS.items() for name in names.split()}


def each(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from each(test)
        else:
            yield test


def skip_gaps(loader, tests, pattern):
    """unittest's load_tests hook, for a module with tests listed here: on Windows, each of them is skipped with
    its gap as the reason."""
    if sys.platform == "win32":
        for test in each(tests):
            if reason := SKIPPED.get(test.id()):
                name = test._testMethodName
                setattr(test, name, unittest.skip(f"not yet on Windows: {reason}")(getattr(test, name)))
    return tests
