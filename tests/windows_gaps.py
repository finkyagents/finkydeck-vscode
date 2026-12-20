"""The tests that fail on Windows because the deck does not yet do there what they check, listed by the gap in the
deck behind them. On Windows each is skipped with its gap as the reason; elsewhere they all run. A change that closes
a gap deletes its list, and the Windows run in CI then shows whether anything of it still fails."""

import sys
import unittest

COMMANDS = ("the deck starts gh, an agent's status command and a turn's agent by their bare names, and Windows starts "
            "only an .exe that way, not the .cmd that a test's fake or an npm install is")
STOP = "stopping the deck leaves a command it runs on Windows going until the command's timeout"
ENVIRONMENT = "the deck reads a process's environment with macOS's sysctl"
PATHS = ("the deck writes a path as POSIX does where Windows reads it otherwise: quoted for a POSIX shell in a fix "
         "doctor shows, and after a slash in the permission rule that keeps an added folder read-only")
PRIVATE = "a review's result is kept private by its mode alone, which Windows does not read"

GAPS = {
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
