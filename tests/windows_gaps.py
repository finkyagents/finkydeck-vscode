"""The tests that fail on Windows because the deck does not yet do there what they check, listed by the gap in the
deck behind them. On Windows each is skipped with its gap as the reason; elsewhere they all run. A change that closes
a gap deletes its list, and the Windows run in CI then shows whether anything of it still fails."""

import sys
import unittest

FOLDERS = ("Windows opens no folder as a descriptor, and the deck reaches a task's worktree and prunes its saved "
           "boards through one")
TURNS = ("a turn's start renames its record while the waiter holds it open, and passes the waiter its lock with "
         "pass_fds: Windows allows neither")
COMMANDS = ("the deck starts gh and an agent's status command by their bare names, and Windows starts only an .exe "
            "that way, not the .cmd that a test's fake or an npm install is")
STOP = "stopping the deck leaves a command it runs on Windows going until the command's timeout"
ENVIRONMENT = "the deck reads a process's environment with macOS's sysctl"
PRIVATE = "a review's result is kept private by its mode alone, which Windows does not read"

GAPS = {
    FOLDERS: """
        test_board.BoardTest.test_a_board_that_left_the_list_loses_its_saved_copy
        test_board.BoardTest.test_a_link_put_in_place_of_the_boards_folder_while_pruning_prunes_only_the_folder_opened
        test_board.BoardTest.test_a_list_begun_before_the_owner_left_does_not_let_a_read_under_way_keep_the_board
        test_board.BoardTest.test_a_read_under_way_when_its_owner_leaves_keeps_nothing
        test_board.BoardTest.test_a_saved_board_opened_as_its_owner_leaves_is_not_cached
        test_board.BoardTest.test_a_watched_board_whose_owner_leaves_the_configuration_is_forgotten_unread
        test_board.BoardTest.test_an_owner_that_leaves_while_the_loop_waits_its_turn_to_read_is_not_read
        test_board.BoardTest.test_only_saved_board_copies_are_pruned
        test_board.BoardTest.test_status_follows_queue_accept_and_merge_and_a_failure_never_blocks_the_task
        test_cli.TasksCommandTest.test_list_prints_id_state_and_title_per_task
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
        test_issue_board.IssueBoardTest.test_a_board_whose_project_is_gone_loses_its_saved_copy
        test_issue_board.IssueBoardTest.test_queue_accept_and_merge_move_the_card
        test_personal_board.BoardTest.test_the_board_joins_the_issues_boards_only_while_signed_in
        test_personal_board.BoardTest.test_the_wider_sign_in_shows_what_was_blank
        test_preflight.PreflightTest.test_an_unreadable_trust_record_passes_the_check_and_a_refused_start_names_the_folder
        test_preflight.PreflightTest.test_an_untrusted_add_dirs_folder_and_a_missing_label_each_give_one_failed_check_naming_its_fix
        test_preflight.PreflightTest.test_on_windows_a_test_command_set_after_its_task_started_holds_the_task_rather_than_running_it
        test_preflight.PreflightTest.test_the_loop_reads_labels_for_the_pass_and_a_start_under_the_lock_reads_none
        test_preflight.PreflightTest.test_with_an_untrusted_add_dirs_folder_and_a_missing_label_fixed_doctor_passes_and_the_task_starts
        test_reviewers.ClaudeTest.test_a_diff_too_long_for_the_prompt_holds_the_task
        test_reviewers.ClaudeTest.test_a_review_waits_while_claude_usage_is_exhausted
        test_reviewers.ClaudeTest.test_a_task_from_an_issue_is_reviewed_with_the_issue_and_its_comments
        test_reviewers.CopilotTest.test_a_diff_that_is_not_utf8_is_reviewed
        test_reviewers.CopilotTest.test_a_diff_too_long_for_the_prompt_holds_the_task
        test_reviewers.CopilotTest.test_a_task_whose_review_fails_its_repair_is_held
        test_reviewers.CopilotTest.test_the_diff_comes_from_the_recorded_repository_with_no_helper_run
        test_reviewers.ReviewersTest.test_a_review_waits_while_its_reviewer_holds_it
        test_reviewers.ReviewersTest.test_a_reviewer_on_the_worker_s_agent_with_no_model_reviews_on_the_worker_s
        test_reviewers.ReviewersTest.test_a_revision_on_another_agent_does_not_pass_its_reviewer_the_first_worker_s_model
        test_reviewers.ReviewersTest.test_a_same_agent_reviewer_runs_on_the_model_the_worker_s_session_ran
        test_reviewers.ReviewersTest.test_a_same_agent_reviewer_takes_the_model_the_deck_gave_the_worker_over_its_transcript
        test_reviewers.ReviewersTest.test_a_stand_in_reviewer_drives_a_revision_round
        test_tasks.TasksTest.test_a_bot_token_github_refused_is_dropped_so_the_next_accept_mints_another
        test_tasks.TasksTest.test_a_command_file_in_the_worktree_or_claudes_own_folder_is_a_skill_the_stage_runs
        test_tasks.TasksTest.test_a_copy_a_wake_could_not_stop_is_stopped_before_retry_or_reject
        test_tasks.TasksTest.test_a_dev_brief_asks_for_a_report_that_reads_as_a_visual_pull_request
        test_tasks.TasksTest.test_a_failed_lint_run_hands_the_task_over_before_the_tests_and_the_review
        test_tasks.TasksTest.test_a_failed_resolve_leaves_a_worktree_on_another_branch_as_it_is
        test_tasks.TasksTest.test_a_failed_resolve_whose_worktree_cannot_be_reset_still_goes_back_to_its_pull_request
        test_tasks.TasksTest.test_a_finished_task_never_asks_for_the_answer_its_session_waited_on
        test_tasks.TasksTest.test_a_fix_checks_brief_stays_small_enough_to_launch_whatever_its_logs_hold
        test_tasks.TasksTest.test_a_fix_checks_round_is_linted_before_its_tests
        test_tasks.TasksTest.test_a_fix_checks_round_queued_without_its_logs_downloads_them_when_it_starts
        test_tasks.TasksTest.test_a_fix_checks_round_whose_push_fails_stays_ready_for_another_accept
        test_tasks.TasksTest.test_a_fix_checks_session_that_changes_nothing_leaves_the_pull_request_open
        test_tasks.TasksTest.test_a_full_codex_window_holds_new_reviews_until_it_resets
        test_tasks.TasksTest.test_a_managed_skill_shadows_a_worktree_skill_so_the_deck_delivers_a_copy
        test_tasks.TasksTest.test_a_merge_of_a_pull_request_github_finds_conflicting_offers_resolve
        test_tasks.TasksTest.test_a_new_round_stops_the_old_session_and_still_hears_what_you_told_it
        test_tasks.TasksTest.test_a_pair_passes_only_on_the_commit_its_reviewer_judged
        test_tasks.TasksTest.test_a_passing_lint_run_in_a_project_with_no_tests_starts_the_review
        test_tasks.TasksTest.test_a_passing_lint_run_on_the_rounds_commit_starts_the_tests
        test_tasks.TasksTest.test_a_project_a_task_still_needs_stays_and_a_vanished_one_never_stops_the_pass
        test_tasks.TasksTest.test_a_project_with_no_lint_command_goes_from_the_session_to_the_tests
        test_tasks.TasksTest.test_a_project_with_no_reviewer_agent_skips_the_review
        test_tasks.TasksTest.test_a_public_accept_checks_what_it_knows_and_what_it_pushes
        test_tasks.TasksTest.test_a_public_accept_refuses_a_local_base_and_renames_a_titled_branch
        test_tasks.TasksTest.test_a_public_project_pushes_nothing_private
        test_tasks.TasksTest.test_a_push_url_whose_path_holds_spaces_is_one_url
        test_tasks.TasksTest.test_a_queued_tickets_command_gets_the_skill_it_types_after_the_project_names_another
        test_tasks.TasksTest.test_a_queued_tickets_command_keeps_its_stage_when_the_skill_is_renamed
        test_tasks.TasksTest.test_a_rate_limited_session_is_told_to_continue_once_the_limit_resets
        test_tasks.TasksTest.test_a_reading_with_only_a_weekly_window_wakes_a_rate_limited_session
        test_tasks.TasksTest.test_a_rejected_rate_limited_task_lets_the_limits_loop_go_idle
        test_tasks.TasksTest.test_a_report_that_cannot_be_collected_lets_the_next_retry_run_a_new_session
        test_tasks.TasksTest.test_a_research_task_with_no_skill_runs_its_built_in_brief_to_ready
        test_tasks.TasksTest.test_a_resolve_does_not_hand_a_retry_an_earlier_rounds_codex_note
        test_tasks.TasksTest.test_a_resolve_round_is_linted_against_the_base_it_merged
        test_tasks.TasksTest.test_a_resolve_session_that_failed_goes_back_to_its_pull_request
        test_tasks.TasksTest.test_a_resolve_session_that_stopped_goes_back_to_its_pull_request
        test_tasks.TasksTest.test_a_resolve_that_did_not_merge_the_base_goes_back_to_its_pull_request
        test_tasks.TasksTest.test_a_resolve_that_leaves_conflicts_goes_back_to_its_pull_request
        test_tasks.TasksTest.test_a_resolved_merge_github_will_not_take_goes_back_to_its_pull_request_for_you_to_resolve
        test_tasks.TasksTest.test_a_review_cut_short_by_a_restart_runs_again
        test_tasks.TasksTest.test_a_review_result_that_cannot_be_read_holds_the_task_naming_no_agent
        test_tasks.TasksTest.test_a_reviewer_the_deck_does_not_run_yet_leaves_codex_on_its_own_defaults
        test_tasks.TasksTest.test_a_revision_round_only_closes_findings_and_codex_only_checks_them
        test_tasks.TasksTest.test_a_revision_round_started_in_the_same_second_as_the_first_gets_a_session_name_of_its_own
        test_tasks.TasksTest.test_a_revision_that_only_declines_in_its_report_is_still_checked_against_the_findings
        test_tasks.TasksTest.test_a_round_whose_earlier_review_is_gone_or_whose_base_moved_is_reviewed_whole
        test_tasks.TasksTest.test_a_run_issue_gives_the_session_its_text_without_gh_on_the_path
        test_tasks.TasksTest.test_a_session_gone_from_the_list_does_not_hold_the_new_round
        test_tasks.TasksTest.test_a_session_listed_as_stopped_does_not_hold_the_new_round
        test_tasks.TasksTest.test_a_session_past_the_stage_limit_after_its_report_goes_on_to_tests
        test_tasks.TasksTest.test_a_session_past_the_stage_limit_without_a_report_is_stopped_and_held
        test_tasks.TasksTest.test_a_session_that_will_not_stop_holds_the_round_and_retry_reads_the_review_again
        test_tasks.TasksTest.test_a_session_waiting_on_you_holds_no_slot
        test_tasks.TasksTest.test_a_skill_outside_the_repository_runs_a_dev_stage_and_nothing_of_it_reaches_the_worktree
        test_tasks.TasksTest.test_a_skill_that_managed_settings_or_the_main_checkout_give_shadows_the_copy_the_deck_delivers
        test_tasks.TasksTest.test_a_skill_whose_files_are_relative_links_arrives_whole
        test_tasks.TasksTest.test_a_skill_with_a_cyclic_link_arrives_without_it
        test_tasks.TasksTest.test_a_skills_path_that_is_no_folder_holds_the_task
        test_tasks.TasksTest.test_a_spec_queued_by_hand_names_its_section_and_phase
        test_tasks.TasksTest.test_a_stages_skill_comes_from_the_skills_path_then_the_worktree_then_claudes_own_then_the_deck_brief
        test_tasks.TasksTest.test_a_task_starts_from_its_base_as_github_has_it_fetched_with_the_token
        test_tasks.TasksTest.test_a_turn_you_started_and_that_finished_between_passes_is_picked_up
        test_tasks.TasksTest.test_a_waiting_session_shows_what_it_asked
        test_tasks.TasksTest.test_a_workflow_change_is_looked_for_where_the_remote_pushes
        test_tasks.TasksTest.test_a_workflow_change_waits_for_the_owner_on_a_remote_git_reaches_as_you_set_it_up
        test_tasks.TasksTest.test_a_worktree_skill_the_deck_copies_leaves_out_links_that_lead_out_of_it
        test_tasks.TasksTest.test_a_worktree_skill_whose_folder_leads_out_of_the_worktree_is_not_copied
        test_tasks.TasksTest.test_a_worktree_skill_whose_skill_file_leads_out_of_the_worktree_holds_the_task
        test_tasks.TasksTest.test_accept_holds_a_workflow_change_for_the_owner_to_push_and_opens_the_pull_request_after
        test_tasks.TasksTest.test_accept_moves_no_local_branch_a_fetch_refspec_names
        test_tasks.TasksTest.test_accept_moves_the_copy_the_remotes_fetch_refspec_names
        test_tasks.TasksTest.test_accept_never_takes_over_a_fork_or_a_different_commit
        test_tasks.TasksTest.test_accept_opens_a_new_pull_request_as_the_projects_bot_and_pushes_nothing_without_its_token
        test_tasks.TasksTest.test_accept_opens_the_pull_request_when_the_projects_copy_of_the_pushed_branch_cannot_move
        test_tasks.TasksTest.test_accept_pushes_nothing_once_the_app_kept_a_token_for_has_lost_the_repository
        test_tasks.TasksTest.test_accept_pushes_nothing_to_a_remote_with_more_than_one_push_url
        test_tasks.TasksTest.test_accept_pushes_nowhere_but_the_repository_it_opens_the_pull_request_in
        test_tasks.TasksTest.test_accept_pushes_to_an_address_not_on_github_only_when_the_deck_first_read_it_for_that_remote
        test_tasks.TasksTest.test_accept_pushes_to_github_over_https_with_a_token_git_keeps_nowhere
        test_tasks.TasksTest.test_accept_pushes_with_every_remotes_fetch_refspecs_refusing_each_ref
        test_tasks.TasksTest.test_accept_refuses_a_push_url_git_would_read_as_the_name_of_a_remote_file
        test_tasks.TasksTest.test_accept_refuses_a_push_url_git_would_send_on_to_another_address
        test_tasks.TasksTest.test_accept_refuses_a_remote_defined_in_a_file_under_git
        test_tasks.TasksTest.test_accept_refuses_a_remote_whose_name_git_c_would_split
        test_tasks.TasksTest.test_accept_takes_over_a_pull_request_the_session_opened
        test_tasks.TasksTest.test_an_automatic_fix_checks_round_is_saved_with_its_count_in_one_write
        test_tasks.TasksTest.test_an_open_pull_request_is_read_each_minute_while_its_checks_run_and_each_five_once_they_pass
        test_tasks.TasksTest.test_briefs_name_the_owner_and_the_deck_without_a_pronoun
        test_tasks.TasksTest.test_changes_list_untracked_files_and_keep_gits_bytes
        test_tasks.TasksTest.test_checks_that_turn_failing_start_fix_checks_once_and_the_cap_stops_the_next_head
        test_tasks.TasksTest.test_codex_revise_reruns_then_hands_over_at_the_round_limit
        test_tasks.TasksTest.test_collecting_a_report_on_retry_waits_for_a_free_slot
        test_tasks.TasksTest.test_command_runs_as_written_then_you_answer_in_the_session
        test_tasks.TasksTest.test_each_round_records_its_net_lines_by_kind
        test_tasks.TasksTest.test_each_stage_starts_on_the_model_and_effort_its_project_names
        test_tasks.TasksTest.test_failing_tests_after_a_revision_keep_the_reports_findings_section
        test_tasks.TasksTest.test_failing_tests_go_back_to_claude_and_skip_codex
        test_tasks.TasksTest.test_failing_tests_in_a_round_that_wrote_no_report_hand_on_the_findings_the_next_check_uses
        test_tasks.TasksTest.test_fix_checks_briefs_the_failed_checks_and_lands_on_the_same_pull_request
        test_tasks.TasksTest.test_fix_checks_does_not_hand_a_retry_an_earlier_rounds_codex_note
        test_tasks.TasksTest.test_fix_checks_does_not_return_to_a_head_it_already_tried
        test_tasks.TasksTest.test_fix_checks_refuses_without_a_failing_check_or_an_open_pull_request
        test_tasks.TasksTest.test_fix_checks_starts_once_for_a_head_however_many_rounds_are_left
        test_tasks.TasksTest.test_fix_checks_starts_when_the_skills_path_is_gone
        test_tasks.TasksTest.test_fix_checks_that_cannot_start_leaves_the_pull_request_open_and_says_why
        test_tasks.TasksTest.test_fix_checks_waits_on_github_for_its_logs_no_longer_than_its_limit
        test_tasks.TasksTest.test_fix_checks_waits_while_github_reports_a_head_the_branch_here_is_not_on
        test_tasks.TasksTest.test_held_reviews_take_a_free_slot_again_one_at_a_time
        test_tasks.TasksTest.test_merge_falls_back_to_a_plain_merge_where_auto_merge_is_not_allowed_but_never_past_the_branch_rules
        test_tasks.TasksTest.test_merge_finishes_a_pull_request_with_nothing_pending_at_once
        test_tasks.TasksTest.test_merge_finishes_at_once_a_pull_request_whose_failing_check_is_not_required
        test_tasks.TasksTest.test_merge_merges_one_whose_last_required_check_passed_after_it_was_read
        test_tasks.TasksTest.test_merge_moves_the_tickets_it_unblocked_to_ready
        test_tasks.TasksTest.test_merge_queues_a_pull_request_where_the_base_has_a_merge_queue
        test_tasks.TasksTest.test_merge_waits_for_the_required_checks_and_the_poll_finishes_it
        test_tasks.TasksTest.test_no_fix_checks_rounds_leaves_a_failing_pull_request_open_with_the_button
        test_tasks.TasksTest.test_prepare_runs_before_the_tests_and_shares_their_cache
        test_tasks.TasksTest.test_project_workflows_hand_each_case_to_the_projects_skill
        test_tasks.TasksTest.test_resolve_and_its_accept_refuse_a_pull_request_that_closed
        test_tasks.TasksTest.test_resolve_briefs_the_commit_it_fetched_even_when_the_ref_moves_on
        test_tasks.TasksTest.test_resolve_merges_the_base_and_lands_on_the_same_pull_request
        test_tasks.TasksTest.test_resolve_merges_the_base_the_pull_request_has_now
        test_tasks.TasksTest.test_resolve_starts_when_the_skills_path_is_gone
        test_tasks.TasksTest.test_retry_clears_what_the_stopped_session_was_waiting_on
        test_tasks.TasksTest.test_retry_collects_a_held_session_that_had_written_its_report
        test_tasks.TasksTest.test_retry_does_not_collect_while_the_session_still_works_in_the_worktree
        test_tasks.TasksTest.test_retry_of_a_report_that_changed_nothing_keeps_the_task_held_with_why
        test_tasks.TasksTest.test_reviews_wait_for_the_first_codex_reading
        test_tasks.TasksTest.test_revise_on_critical_brings_warnings_to_you_instead_of_starting_a_round
        test_tasks.TasksTest.test_send_back_hands_over_a_failed_test_run_and_needs_words_when_nothing_came_with_the_work
        test_tasks.TasksTest.test_send_back_holds_if_the_worktree_disappears_in_the_queue
        test_tasks.TasksTest.test_send_back_of_a_failed_revision_hands_on_the_findings_and_the_reports_answers
        test_tasks.TasksTest.test_send_back_returns_after_one_round_even_with_automatic_rounds_left
        test_tasks.TasksTest.test_send_back_runs_one_more_round_past_the_limit_with_the_findings_and_your_words
        test_tasks.TasksTest.test_session_cannot_plant_a_report_link_or_a_git_directory
        test_tasks.TasksTest.test_sessions_get_every_projects_pass_env_and_reviews_their_own
        test_tasks.TasksTest.test_sessions_get_the_projects_add_dirs_and_its_settings_from_the_deck_home
        test_tasks.TasksTest.test_slots_pause_and_quota_hold_limit_what_starts
        test_tasks.TasksTest.test_task_runs_from_queue_to_merge
        test_tasks.TasksTest.test_the_owners_push_of_a_workflow_change_is_never_looked_for_beyond_the_address_checked
        test_tasks.TasksTest.test_the_poll_drops_the_wait_once_github_turns_auto_merge_off
        test_tasks.TasksTest.test_the_pr_check_clears_conflicts_github_no_longer_reports
        test_tasks.TasksTest.test_the_projects_own_git_config_never_steers_a_command_that_carries_the_token
        test_tasks.TasksTest.test_the_resolve_brief_quotes_what_the_owner_said_before
        test_tasks.TasksTest.test_the_task_page_names_an_automatic_round_after_its_session_is_collected
        test_tasks.TasksTest.test_the_task_page_names_an_automatic_round_that_changed_nothing
        test_tasks.TasksTest.test_the_token_goes_only_to_the_repository_the_deck_opens_pull_requests_in
        test_tasks.TasksTest.test_time_waiting_on_you_does_not_count_against_the_stage_limit
        test_tasks.TasksTest.test_waiting_missing_and_unchanged_sessions
        test_web.AgentTest.test_a_failed_test_run_waits_for_claude_before_its_revision_round
        test_web.AgentTest.test_a_first_review_and_its_retry_wait_for_a_signed_out_reviewer
        test_web.AgentTest.test_a_merge_that_waits_for_the_required_checks_says_so_on_the_card_and_the_page
        test_web.AgentTest.test_a_queued_task_is_held_naming_a_signed_out_claude_and_runs_once_it_signs_in
        test_web.AgentTest.test_a_queued_task_is_held_naming_the_missing_claude_and_runs_once_it_is_there
        test_web.AgentTest.test_a_review_by_a_signed_out_codex_is_held_naming_its_sign_in
        test_web.AgentTest.test_a_review_that_asks_for_changes_waits_for_claude_before_its_revision_round
        test_web.AgentTest.test_a_review_with_no_codex_is_held_naming_it_and_retry_runs_it
        test_web.AgentTest.test_a_role_naming_an_agent_the_deck_cannot_run_yet_names_it_in_the_hold
        test_web.AgentTest.test_a_task_whose_project_left_the_config_is_held_and_the_others_move_on
        test_web.AgentTest.test_a_working_session_is_left_alone_while_claude_is_missing
        test_web.BoardCallTest.test_a_decision_runs_from_its_card_once_its_project_has_the_skill_and_shows_the_brief
        test_web.BoardCallTest.test_spec_from_a_finished_research_epic_once_per_phase_then_its_tickets
        test_web.LoopTest.test_the_loop_reads_a_first_starts_labels_before_it_takes_the_task_lock
        test_web.SignInTest.test_an_api_call_without_the_bearer_token_is_refused_and_does_nothing
        test_web.TaskCallTest.test_a_tasks_findings_are_named_for_the_review_that_wrote_them
        test_web.TaskCallTest.test_a_tasks_page_its_changes_and_files_and_nothing_outside_its_worktree
        test_web.TaskCallTest.test_new_tasks_tickets_and_pause_and_nothing_starts_while_the_deck_stops
        test_web.TaskCallTest.test_state_shows_the_tasks_the_runner_the_projects_this_deck_and_other_sessions
        test_workers.WorkerTest.test_a_failed_session_holds_and_reject_stops_through_the_worker
        test_workers.WorkerTest.test_a_task_runs_through_the_loop_on_another_worker
        test_workers.WorkerTest.test_a_worker_is_not_asked_for_questions_or_woken_without_the_capability
        test_workers.WorkerTest.test_the_task_view_and_log_go_through_the_task_s_worker
    """,
    TURNS: """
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
