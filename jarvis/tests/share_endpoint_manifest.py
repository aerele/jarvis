"""Explicit classification of every Jarvis whitelisted callable.

The names below are static: a newly imported endpoint fails completeness until
reviewed here. Non-chat classification never skips the generic value sweep.
Chat invokers use real owner fixture identifiers, including nested payloads.
"""

ENDPOINTS = {}


def _unrelated(module, reason, names):
	for name in names.split():
		ENDPOINTS[f"{module}.{name}"] = {"scope": "not_chat_scoped", "reason": reason}


_unrelated(
	"jarvis.payment_calendar.api_v2",
	"Company/report/ledger finance scope and actor-owned snapshots/preferences; shared chat identifiers grant no authority.",
	"""
    export_list
    get_calendar
    get_context
    get_export_status
    get_list
    get_overview
    get_preferences
    list_companies
    set_preferences
    """,
)


_unrelated(
	"jarvis.holiday_touch.api",
	"Holiday occasion lookup, scene-showing record and the admin-only support view; no transcript identifier, so shared chat identifiers grant no authority.",
	"""
    explain
    get_today
    record_shown
    """,
)


_unrelated(
	"jarvis.account",
	"Workspace billing, subscription and LLM connection metadata; no transcript lookup.",
	"""
    cancel_plan_at_period_end
    cancel_scheduled_downgrade
    check_billing_payment_status
    download_invoice
    get_account
    get_billing_payment_state
    get_billing_profile
    get_invoices
    get_llm_apply_operation
    get_llm_usage
    get_subscription_status
    is_onboarded
    is_ready_for_chat
    preview_downgrade
    preview_upgrade
    reauthorize_autopay
    resume_plan
    start_downgrade
    start_upgrade
    stop_autopay_to_pay
    update_billing_details
    """,
)

_unrelated(
	"jarvis.activity_report",
	"Admin-only (require_jarvis_admin) User activity read model: per-person counts and event metadata from the activity tables; no transcript lookup, so shared chat identifiers grant no authority.",
	"""
    get_user_activity
    """,
)

_unrelated(
	"jarvis.api",
	"Agent credential administration; tool dispatch is separately classified as chat-scoped.",
	"""
    rotate_agent_token
    """,
)

_unrelated(
	"jarvis.api",
	"Nonce-authenticated pairing challenge and plugin-signed session-vouch endpoints answering this site's own instance identity; no transcript lookup.",
	"""
    pairing_challenge
    vouch_session
    """,
)

_unrelated(
	"jarvis.api",
	"Plugin-signed web check of a user agent's own session key (may it search or read now, or the page reader could not read a page); it writes only that agent's audit row, never a conversation.",
	"""
    web_check
    """,
)


_unrelated(
	"jarvis.api",
	"Plugin-signed channel identity calls: the signed session key must be the sender's own Telegram key (a group message: the runtime's group key; an ask: the turn's own group key); they write only that key's session row, link row, card, button, group or ask row, or (a file sent in) that person's own private File and its audit row, never a conversation.",
	"""
    channel_session
    channel_link_claim
    channel_decide
    channel_press
    channel_command
    channel_group
    channel_ask
    channel_allow
    channel_file_in
    """,
)


_unrelated(
	"jarvis.agents.api_channels",
	"The caller's own Telegram link code and unlink for an agent they may use, and the owner's removal of a registered Telegram group (may_edit); shared chat identifiers grant no authority.",
	"""
    start_channel_link
    unlink_channel
    remove_channel_group
    """,
)

_unrelated(
	"jarvis.password_guard",
	"Frappe's System Manager Password reader with the computer's two secrets refused; keyed by doctype, name and field, no conversation lookup.",
	"""
    get_password
    """,
)


_unrelated(
	"jarvis.agents.api_computer",
	"The caller's own computer with an agent they may use, keyed by agent and session user (never an argument); no conversation lookup.",
	"""
    get_computer
    take_control
    hand_back
    close_computer
    watch
    get_preview
    list_computer_activity
    list_site_logins
    save_site_login
    delete_site_login
    allow_site_login
    ask_before_sign_in
    confirm_site_login
    signed_in_by_hand
    confirm_pay
    list_saved_files
    delete_saved_file
    """,
)

_unrelated(
	"jarvis.agents.api_agents",
	"The caller's own user agents (Jarvis User Agent cards, access rows, pick lists): owner or may_use checks on agent names, never a conversation lookup; shared chat identifiers grant no authority.",
	"""
    list_agents
    get_agent
    create_agent
    update_agent
    delete_agent
    set_access
    list_models
    list_connector_actions_for_pick
    list_skills_for_pick
    get_agent_limits
    search_share_targets
    list_my_apps
    list_teammates
    connect_card
    add_agent_app
    go_live
    mark_test
    mark_chat_answer
    correct_chat_answer
    rename_agent_card
    """,
)

_unrelated(
	"jarvis.agents.api_controls",
	"The site's Pause all agents switch (System Manager to change) and one agent's Activity list (owner, Jarvis admin, or a shared person's own rows), keyed by agent name and session user; no conversation lookup, so shared chat identifiers grant no authority.",
	"""
    get_agents_pause
    set_agents_pause
    list_agent_activity
    """,
)

_unrelated(
	"jarvis.agents.site_templates.api",
	"Site templates the caller owns or that are shared with them (TPL-2): keyed by template name and session user, owner-only for changes (a Jarvis admin may take one down), the same not-found words for anyone else; no conversation lookup, so shared chat identifiers grant no authority.",
	"""
    list_templates
    get_template
    set_template_access
    delete_template
    rename_template
    remove_template
    restore_shipped_template
    export_template
    """,
)

_unrelated(
	"jarvis.agents.stacks.api",
	"Stacks the caller owns or that are shared with them, and the stacks one agent uses (M-126 pins): keyed by agent name, stack name and session user, owner-only for changes; no conversation lookup, so shared chat identifiers grant no authority.",
	"""
    list_agent_stacks
    add_agent_stack
    change_agent_stack
    remove_agent_stack
    list_stacks
    get_stack
    save_stack
    check_stack
    set_stack_access
    publish_stack
    list_stack_versions
    get_stack_version
    delete_stack
    copy_aerele_stack
    """,
)

_unrelated(
	"jarvis.agents.suggestions",
	"The session user's own Not now on one agent's suggestion (BASE-14), keyed by agent name and session user (never an argument), for an agent they may use; no conversation lookup.",
	"""
    not_now
    """,
)

_unrelated(
	"jarvis.agents.trigger_webhook",
	"A routine's web call start (SLC-T3): the owner's own routine secret (keyed by routine name and session user), and the guest receiver that authenticates by the routine's secret header; no conversation lookup, so shared chat identifiers grant no authority.",
	"""
    make_webhook_secret
    receive
    """,
)

_unrelated(
	"jarvis.agents.api_web",
	"The caller's own web searches and page reads with an agent they may use, keyed by agent name and session user (never an argument); no conversation lookup.",
	"""
    list_web_activity
    """,
)

_unrelated(
	"jarvis.agents.api_settings",
	"The settings of one agent, owner only (access.may_edit), keyed by the agent name; no conversation lookup.",
	"""
    get_agent_settings
    set_agent_settings
    """,
)

_unrelated(
	"jarvis.agents.api_memory",
	"The session user's own memory row of one agent, keyed by agent and user (never an argument); no conversation lookup.",
	"""
    get_my_memory
    set_my_memory
    clear_my_memory
    """,
)

_unrelated(
	"jarvis.agents.creation.api",
	"The caller's own agent setup (owner-only setup and agent names), their own ERP read and their own draft agent's practice; no conversation lookup.",
	"""
    start
    start_edit
    save_edit
    abandon
    get
    read_you
    propose_parts
    save_day
    set_parts
    set_flow
    set_step
    search_approvers
    match
    choose_agent
    choose_template
    template_questions
    answer
    run_gate
    create
    set_plan
    connect_app
    practice_start
    practice
    practice_mark
    practice_turn_off
    """,
)

_unrelated(
	"jarvis.agents.api_run_view",
	"The caller's own runs of one agent, keyed by agent and run names and the run person; no conversation lookup.",
	"""
    list_run_view
    get_run_view
    """,
)


_unrelated(
	"jarvis.agents.api_routine_suggest",
	"The caller's own agent's routine ideas (agent owner only, keyed by agent name); no conversation lookup.",
	"""
    get_routine_suggestions
    dismiss_routine_suggestions
    start_routine_suggestion
    describe_own_routine
    get_repeat_offer
    start_repeat_offer
    decline_repeat_offer
    """,
)


_unrelated(
	"jarvis.agents.api_routines",
	"The caller's own routines and their runs (routine owner or run person only), keyed by routine and run names; no conversation lookup.",
	"""
    list_routines
    get_routine
    copy_routine
    set_routine_enabled
    set_routine_apps_by_itself_off
    delete_routine
    run_routine_now
    try_routine
    mark_try
    get_try_detail
    list_runs
    list_agent_runs
    get_run
    retry_run
    stop_run
    submit_run_drafts
    list_steps
    get_routine_start
    set_routine_start
    get_start_fields
    get_start_apps
    check_routine_watch
    make_routine_secret
    """,
)

_unrelated(
	"jarvis.agents.api_routine_editor",
	"The caller's own routine on its page (routine owner only), or an open proposal of the caller (check_open), keyed by routine and agent names; no conversation lookup.",
	"""
    create_routine
    get_routine_editor
    save_routine_steps
    get_step_lists
    get_record_fields
    search_reports
    get_report_settings
    get_report_columns
    """,
)

_unrelated(
	"jarvis.agents.api_routine_editor",
	"A new routine the agent proposed, read and saved on its page: the pending card row is used only when its owner and run user are the session user, never in a shared chat, and the agent is re-checked with may_use; shared chat identifiers grant no authority.",
	"""
    get_routine_proposal
    get_proposal_record_fields
    save_routine_proposal
    """,
)

_unrelated(
	"jarvis.api",
	"Plugin-signed write-ledger status: the signed session bearer alone selects the conversation, and the call id is looked up only inside it; chat identifiers grant no authority.",
	"""
    tool_call_status
    """,
)

_unrelated(
	"jarvis.chat.site_pin",
	"System Manager action re-checking this site's registration with admin; no conversation data.",
	"""
    reverify
    """,
)

_unrelated(
	"jarvis.api",
	"Neutral signed Deposit recovery: only an authenticated session bearer selects its active run; the raw body is exactly {}, and chat identifiers grant no authority.",
	"""
    terminalize_unusable_payroll_deposit_private_source
    """,
)

_unrelated(
	"jarvis.api_errors",
	"Receives caller-supplied client telemetry; does not resolve conversation identifiers.",
	"""
    report_client_errors
    """,
)

_unrelated(
	"jarvis.branding",
	"Admin-gated workspace branding fields, independent of conversations.",
	"""
    get_branding
    update_branding
    """,
)

_unrelated(
	"jarvis.chat.actions_api",
	"Doctype form metadata and its fetch_from rule values are permission-gated and contain no stored conversation.",
	"""
    get_doctype_form_meta
    rule_values
    """,
)

_unrelated(
	"jarvis.chat.admission",
	"Operator-gated pump configuration/cutover, not authority derived from a shared identifier.",
	"""
    pump_cutover_execute
    pump_cutover_preflight
    pump_set_transport_mode
    """,
)

_unrelated(
	"jarvis.chat.agent_models",
	"Tenant-wide model selection for installed agents, admin-gated for changes.",
	"""
    get_agent_model
    get_eligible_models
    reset_agent_model
    set_agent_model
    """,
)

_unrelated(
	"jarvis.chat.agents_api",
	"Agent catalogue, installations, findings and agent runs have their own owner/admin boundaries.",
	"""
    apply_agents
    demote_installation
    get_agent
    get_agent_admin_overview
    get_agents_caps
    get_agents_sync_status
    get_ap_review_defaults
    get_ar_review_defaults
    get_bank_recon_review_defaults
    get_cycle_count_review_defaults
    get_installations
    install_agent
    list_agent_activity_page
    list_agents
    list_agents_page
    list_findings
    list_run_steps
    list_runs
    list_runs_page
    promote_installation
    raise_activation_ceiling
    run_agent_now
    search_users
    set_agent_access
    set_agent_roles
    set_config
    set_enabled
    set_finding_state
    set_listing_status
    set_operator_visibility
    set_run_as_user
    set_schedule
    stop_agent_run
    take_finding_to_chat
    uninstall_agent
    """,
)

_unrelated(
	"jarvis.chat.reorder_review",
	"Sealed Reorder suggestions require the named reviewer and current native source permissions; conversation shares grant no review or write authority.",
	"""
    list_reviews
    get_review
    decide
    """,
)

_unrelated(
	"jarvis.chat.ticket_triage",
	"Sealed Ticket Triage proposals require the named reviewer and current ticket permissions; conversation shares grant no review or write authority.",
	"""
    list_ticket_triage_proposals
    get_ticket_triage_proposal
    reject_ticket_triage_proposal
    confirm_ticket_triage_proposal
    """,
)

_unrelated(
	"jarvis.chat.new_chat_warmup",
	"Warms the caller's own empty chat (Warmup.owned refuses any other); never a shared conversation.",
	"""
    start
    status
    """,
)

_unrelated(
	"jarvis.chat.api",
	"Workspace catalogue/search/prewarm or doctype metadata, not a conversation-directed operation.",
	"""
    get_chat_ui_settings
    get_doctype_fields
    get_model_catalog_ui
    list_tool_menu
    list_tools
    search_workspace
    warm_session
    """,
)

_unrelated(
	"jarvis.chat.app_learning_api",
	"Manage-gated custom-app learning configuration and jobs, independent of chat grants.",
	"""
    cancel_app_learning_run
    get_app_learning_overview
    list_app_learning_runs_page
    list_custom_apps
    schedule_app_learning
    """,
)

_unrelated(
	"jarvis.chat.connectors_api",
	"Connector ownership/admin gates and current-user OAuth state, not chat sharing.",
	"""
    add_connector
    connect_oauth
    delete_connector
    disconnect_oauth
    list_connectors
    mcp_oauth_callback
    oauth_signin_status
    probe_connector_auth
    set_allowed_actions
    set_oauth_client_credentials
    test_connector
    update_connector
    use_fleet_signin
    """,
)

_unrelated(
	"jarvis.chat.custom_skills_api",
	"Custom skill owner/reviewer/sharing model is separate from conversation grants.",
	"""
    apply_custom_skills
    create_custom_skill
    decide_skill_promotion
    delete_custom_skill
    delete_custom_skills_bulk
    dismiss_skill_notices
    file_box_doctypes
    get_custom_skill
    get_custom_skills_sync_status
    get_skill_shares
    list_custom_skills
    list_custom_skills_page
    list_shareable_users
    list_skill_promotion_requests
    my_skill_promotion
    preflight_skill_promotion
    promotable_target_roles
    request_skill_promotion
    share_custom_skill
    update_custom_skill
    """,
)

_unrelated(
	"jarvis.chat.dashboards_api",
	"Dashboard ownership and publication records are separate; conversation-specific reads are classified separately.",
	"""
    delete_dashboard
    get_dashboard
    get_dashboards_caps
    list_dashboards_page
    preview_dashboard_source
    resolve_filter_defaults
    run_dashboard_source
    save_dashboard
    """,
)

_unrelated(
	"jarvis.chat.dev_seed",
	"Developer/admin seed operation; no recipient authority follows from a conversation id.",
	"""
    seed_feature_pages
    seed_varied_approvals
    """,
)

_unrelated(
	"jarvis.chat.device",
	"Current-user device/push registration, not transcript access.",
	"""
    rotate_chat_device
    """,
)

_unrelated(
	"jarvis.chat.feedback",
	"Current-user pulse feedback has no conversation lookup.",
	"""
    pulse_context
    submit_pulse_feedback
    """,
)

_unrelated(
	"jarvis.chat.user_agents_api",
	"The caller's own user agents (owner-only rows); a conversation opened here is a new chat owned by the caller, never a lookup of a supplied conversation.",
	"""
    create_user_agent
    delete_user_agent
    get_user_agent
    list_pickable_tools
    list_user_agents
    reset_user_agent_chat
    retry_user_agent_sync
    run_user_agent_now
    set_user_agent_enabled
    set_user_agent_schedule
    start_user_agent_chat
    update_user_agent
    """,
)

_unrelated(
	"jarvis.chat.filebox",
	"Skill capability check, not a conversation read or mutation.",
	"""
    check_skill
    """,
)

_unrelated(
	"jarvis.chat.filebox",
	"Document Intake rows are owner-or-manager scoped Jarvis Trigger Activity records; no conversation identifier lookup.",
	"""
    get_intake_detail
    list_intake_page
    retry_intake
    """,
)

_unrelated(
	"jarvis.chat.greeting",
	"Current-user greeting/workspace readiness; no conversation identifier lookup.",
	"""
    dismiss_greeting
    hide_greeting
    maybe_greet
    """,
)

_unrelated(
	"jarvis.chat.learned_api",
	"Learned-item reviewer/configuration boundaries are independent of chat ownership.",
	"""
    acknowledge_learned_pattern
    apply_candidate_to_skills
    apply_insight_skill_update
    apply_learned_skills
    approve_learned_pattern
    batch_approve
    decide_promotion
    draft_insight_skill_update
    flag_learned_default
    get_learned_apply_status
    get_learned_pattern
    get_learning_settings
    get_learning_status
    get_review_access
    go_to_chat_context
    list_autofill_patterns
    list_candidate_history
    list_learned_patterns_page
    list_learning_runs
    list_promotion_requests_page
    list_skill_candidates
    pending_learned_count
    polish_learned_draft
    reject_candidate
    reject_learned_pattern
    restore_rejected_pattern
    run_pattern_analysis_now
    set_learning_settings
    set_pattern_autofill
    snooze_learned_pattern
    trigger_followup_question
    unapprove_learned_pattern
    """,
)

_unrelated(
	"jarvis.chat.learned_skills_api",
	"Learned-skill catalogue and reviewer controls, not shared conversation authority.",
	"""
    get_learned_skills_sync_status
    """,
)

_unrelated(
	"jarvis.chat.list_filters",
	"Caller-owned saved list filters, not conversation records.",
	"""
    get_list_filter_schema
    list_filters_capabilities
    """,
)

_unrelated(
	"jarvis.chat.macros_admin_api",
	"Admin-only macro governance; a plain recipient acquires no admin authority.",
	"""
    admin_delete
    admin_get_macro
    admin_handover
    admin_handover_targets
    admin_hold
    admin_list_macros
    admin_macro_owners
    admin_release
    """,
)

_unrelated(
	"jarvis.chat.macros_api",
	"Caller-owned macro definitions/history; direct linked-run reads/stops are classified separately.",
	"""
    create_macro
    delete_macro
    delete_macros_bulk
    dismiss_macro_notices
    get_macro
    get_new_macro_arming
    list_macro_runs
    list_macros
    list_macros_page
    macro_run_stats
    run_macro
    summarize_macro
    update_macro
    """,
)

_unrelated(
	"jarvis.chat.pending_actions._ops",
	"Explicit operator-gated pending-action recovery; share membership grants no operator role.",
	"""
    operator_fail
    operator_settle
    """,
)

_unrelated(
	"jarvis.chat.personalise_api",
	"Caller-owned notes/questions and admin question rules; separate ownership model.",
	"""
    answer_question
    delete_note
    delete_question
    delete_question_rule
    generate_chat_questions_now
    get_note
    get_personalisation_settings
    get_question
    get_skills_area_caps
    ignore_question
    list_notes_page
    list_question_rules
    list_questions_page
    list_role_options
    save_note
    save_question_rule
    set_personalisation_settings
    """,
)

_unrelated(
	"jarvis.chat.proactive",
	"Creates a message for the current user from caller-supplied text, not a foreign-chat lookup.",
	"""
    demo_proactive
    """,
)

_unrelated(
	"jarvis.chat.skills_admin_api",
	"Admin-only skill governance, independent of chat grants.",
	"""
    admin_delete
    admin_get_skill
    admin_handover
    admin_handover_targets
    admin_hold
    admin_list_skills
    admin_release
    admin_skill_owners
    """,
)

_unrelated(
	"jarvis.chat.triggers_api",
	"Organisation trigger manage/read boundaries, not chat ownership.",
	"""
    activity_stats
    create_trigger
    delete_trigger
    delete_triggers_bulk
    get_activity_detail
    get_intake_field_options
    get_trigger
    get_triggers_caps
    list_activity_page
    list_intake_folders
    list_triggers_page
    search_intake_doctypes
    set_trigger_enabled
    test_trigger_condition
    update_trigger
    """,
)

_unrelated(
	"jarvis.chat.user_settings_api",
	"Caller preferences and admin usage controls, separate from conversation access.",
	"""
    admin_list_user_usage
    admin_set_user_limit
    admin_set_user_model_limit
    admin_sync_usage
    get_capability_catalog
    get_my_settings
    get_prompt_suggestions
    log_capability_pick
    set_sidebar_order
    set_user_theme
    update_my_settings
    """,
)

_unrelated(
	"jarvis.chat.voice",
	"Transcribes the caller-supplied audio upload; no conversation lookup.",
	"""
    transcribe_audio
    """,
)

_unrelated(
	"jarvis.chat.voice_notes_api",
	"Caller-owned voice note records; the conversation-linked save is classified separately.",
	"""
    delete_voice_note
    get_business_status
    list_my_voice_notes_page
    process_voice_notes_now
    update_voice_note
    """,
)

_unrelated(
	"jarvis.chat.wiki",
	"Wiki scope/role write matrix is independent of chat sharing; conversation nudge classified separately.",
	"""
    add_wiki_link
    archive_wiki_page
    create_wiki_page
    delete_wiki_page
    get_wiki_caps
    get_wiki_graph
    get_wiki_graph_history
    get_wiki_page
    list_wiki_pages_page
    my_wiki_promotion
    remove_wiki_link
    request_wiki_promotion
    restore_wiki_page
    run_wiki_lint_now
    save_wiki_page
    set_knowledge_language
    sync_wiki_mirror_now
    """,
)

_unrelated(
	"jarvis.chat.wiki_graph",
	"Admin-only wiki mirror sync, not transcript read access.",
	"""
    sync_now
    """,
)

_unrelated(
	"jarvis.diagnostics",
	"Operator/admin infrastructure diagnostics, not recipient conversation access.",
	"""
    chat_recovery_stats
    force_resync
    import_announce_stats
    ping_admin
    ping_agent
    reset_agent_pairing
    sync_connection_now
    """,
)

_unrelated(
	"jarvis.llm_key_probe",
	"Admin-gated caller-supplied LLM credential probe, not conversation data.",
	"""
    test_llm_api_key
    """,
)

_unrelated(
	"jarvis.maintenance_notice",
	"Workspace maintenance metadata fetched independently of conversations.",
	"""
    check
    """,
)

_unrelated(
	"jarvis.mobile.auth",
	"Current-user device credentials, not foreign-chat authority.",
	"""
    get_mobile_token
    get_pairing_qr
    get_pwa_qr
    list_mobile_devices
    revoke_all_mobile_devices
    revoke_mobile_device
    """,
)

_unrelated(
	"jarvis.mobile.push",
	"Current-user browser push subscription and the site's public VAPID key; no transcript identifier, so shared chat identifiers grant no authority.",
	"""
    get_push_config
    subscribe
    unsubscribe
    """,
)

_unrelated(
	"jarvis.connection_heal",
	"Data-free sync ping: queues this site's own connection pull; identifiers do not grant conversation access.",
	"""
    nudge
    """,
)

_unrelated(
	"jarvis.network_check",
	"Signed network-check challenge callback; identifiers do not grant conversation access.",
	"""
    answer
    """,
)

_unrelated(
	"jarvis.oauth.api",
	"Admin/current-user OAuth capture and connection state, independent of transcript grants.",
	"""
    begin_claude_cli_login
    begin_paste_signin
    begin_pool_account_signin
    cancel_claude_cli_login
    cancel_pending_capture
    complete_claude_cli_login
    complete_paste_signin
    complete_pool_account_signin
    disconnect
    get_direct_subscription_status
    list_pending_captures
    poll_pool_account_signin
    """,
)

_unrelated(
	"jarvis.onboarding",
	"Workspace onboarding/account/LLM administration; no transcript resolution.",
	"""
    capture_onboarding_lead
    check_account_reconnect
    check_signup_payment_state
    check_signup_payment_status
    disconnect_llm
    finish_payment
    get_account_defaults
    get_company_onboarding_defaults
    get_llm_config
    get_llm_sync_status
    get_onboarding_state
    get_preset_catalog
    get_terms_url
    gstin_autofill
    gstin_autofill_available
    initiate_signup_payment
    list_payment_providers
    list_plans
    reconnect_available
    redeem_reconnect_code
    renew
    request_workspace_reset
    reset_onboarding
    resync_llm
    save_llm_creds
    save_llm_pool
    start_account_reconnect
    start_signup
    sync_connection
    update_billing
    workspace_reset_state
    """,
)

_unrelated(
	"jarvis.pdf_templates",
	"Template administration and owner-gated generated-document re-render, separate from conversation shares.",
	"""
    delete_pdf_template
    get_default_pdf_template
    get_pdf_template
    list_pdf_templates
    pdf_template_options
    preview_pdf_template
    rerender_document
    save_pdf_template
    set_default_pdf_template
    """,
)

_unrelated(
	"jarvis.preflight",
	"Workspace readiness checks; no transcript lookup.",
	"""
    run_chat_preflight
    """,
)

_unrelated(
	"jarvis.private_network",
	"Operator network setup and workspace connectivity, not chat content.",
	"""
    check_admin_connection
    connection_test_status
    network_status
    private_setup_targets
    reserve_host
    save_public_address
    start_connection_test
    """,
)

_unrelated(
	"jarvis.release_notice",
	"Workspace release metadata, independent of conversations.",
	"""
    check
    notes
    """,
)

_unrelated(
	"jarvis.subscription_health",
	"Workspace subscription notices; no transcript read.",
	"""
    get_subscription_notice
    """,
)

_unrelated(
	"jarvis.support.api",
	"Identity-scoped support ticket proxy; supplied ids are ticket inputs, never Jarvis conversation lookups.",
	"""
    awaiting_count
    close_ticket
    create_ticket
    get_thread
    list_tickets
    reply
    """,
)

_unrelated(
	"jarvis.support.media",
	"Identity-scoped Helpdesk attachment proxy; local chat attachments are not read here.",
	"""
    download
    upload
    """,
)

_unrelated(
	"jarvis.tools._export.jobs",
	"Background export lookup and cancel by export id; owner-only (System Manager reads), no conversation lookup.",
	"""
    cancel
    get_jobs
    """,
)

_unrelated(
	"jarvis.whatsapp.api",
	"WhatsApp settings, templates and document sends; System Manager or Jarvis Admin only, keyed by phone number, template or document, no conversation lookup.",
	"""
    connect
    create_template
    delete_template
    disconnect
    get_status
    prepare_send
    refresh_templates
    retry_setup
    send_document
    send_test
    set_default_country_code
    set_template_mapping
    """,
)

# Explicit, signature-bound invokers for conversation-directed paths.
ENDPOINTS.update(
	{
		"jarvis.api.call_tool": {"arguments": {"tool": "get_doc"}, "scope": "chat_scoped"},
		"jarvis.chat.actions_api.apply_action": {
			"arguments": {
				"action": {
					"conversation": "$conversation",
					"doctype": "Jarvis Conversation",
					"name": "$conversation",
					"values": {"title": "recipient edit"},
					"verb": "update",
				}
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.approve_and_run": {
			"arguments": {"conversation": "$conversation", "token": "$token"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.confirm_rows": {
			"arguments": {"conversation": "$conversation", "rows": [0], "token": "$token"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.confirm_tool": {
			"arguments": {"conversation": "$conversation", "token": "$token"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.dismiss_draft": {
			"arguments": {"conversation": "$conversation", "message": "$message"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.dismiss_tool": {
			"arguments": {"conversation": "$conversation", "token": "$token"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.draft_computed": {
			"arguments": {
				"action": {
					"columns": {},
					"conversation": "$conversation",
					"doctype": "Jarvis Conversation",
					"name": "$conversation",
					"values": {"title": "recipient edit"},
				}
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.finish_rows": {
			"arguments": {"conversation": "$conversation", "token": "$token"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.list_pending_confirmations": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.load_doc": {
			"arguments": {"doctype": "Jarvis Conversation", "name": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.mark_rows": {
			"arguments": {"conversation": "$conversation", "rows": [0], "token": "$token"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.propose_next_action": {
			"arguments": {
				"action": "save",
				"conversation": "$conversation",
				"doctype": "Jarvis Conversation",
				"kind": "update",
				"name": "$conversation",
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.rows_preview": {
			"arguments": {"conversation": "$conversation", "rows": [0], "token": "$token"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.rows_state": {
			"arguments": {"conversation": "$conversation", "token": "$token"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.start_rows": {
			"arguments": {"conversation": "$conversation", "rows": [0], "token": "$token"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.stop_rows": {
			"arguments": {"conversation": "$conversation", "token": "$token"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.actions_api.save_draft_card": {
			"arguments": {
				"conversation": "$conversation",
				"token": "$token",
				"values": {"title": "recipient edit"},
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.admission.active_turn_for_conversation": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.admission.cancel_queued_turn": {"arguments": {"run_id": "$run"}, "scope": "chat_scoped"},
		"jarvis.chat.admission.queue_position": {"arguments": {"run_id": "$run"}, "scope": "chat_scoped"},
		"jarvis.chat.api.archive_conversation": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.clear_chat_history": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.api.compact_conversation": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.create_conversation": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.api.create_or_focus_empty": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.api.get_canvas": {
			"arguments": {"message": "$message", "name": "artifact"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.get_conversation": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		# Report error ticket draft: the owner's own failed reply only (message permission hook).
		"jarvis.support.api.error_report_details": {
			"arguments": {"conversation": "$conversation", "message": "$message"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.get_conversation_context": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.get_tool_activity": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.get_tool_detail": {"arguments": {"message": "$message"}, "scope": "chat_scoped"},
		"jarvis.chat.api.get_usage": {"arguments": {"conversation": "$conversation"}, "scope": "chat_scoped"},
		"jarvis.chat.api.list_conversations": {"arguments": {"refresh": True}, "scope": "chat_scoped"},
		"jarvis.chat.api.preview_file": {"arguments": {"file_url": "$file_url"}, "scope": "chat_scoped"},
		"jarvis.chat.api.rename_conversation": {
			"arguments": {"conversation": "$conversation", "title": "recipient edit"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.retry_message": {"arguments": {"message": "$message"}, "scope": "chat_scoped"},
		"jarvis.chat.api.search_conversations": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.api.send_message": {
			"arguments": {"conversation": "$conversation", "message": "$message"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.set_conversation_model": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.set_conversation_thinking": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.set_star": {
			"arguments": {"conversation": "$conversation", "starred": 1},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.steer_message": {
			"arguments": {"conversation": "$conversation", "text": "recipient steer"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.api.stop_run": {
			"arguments": {"conversation": "$conversation", "run_id": "$run"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.apply_sheet": {"arguments": {"name": "$approval"}, "scope": "chat_scoped"},
		# Cycle-count plans are sealed Agent Review records. A chat share does not
		# grant their reviewer / direct-DocShare visibility or permission to create
		# a physical-count fact, so probe them with a real foreign approval id.
		"jarvis.chat.cycle_count_entry.list_count_plans": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.cycle_count_entry.get_count_plan": {
			"arguments": {"request": "$approval", "entry_key": "cycle-count-share"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.cycle_count_entry.record_counts": {
			"arguments": {
				"request": "$approval",
				"counted_at": "2026-10-01 10:00:00",
				"entries": [{"item_code": "share-probe-item", "counted_qty": "1"}],
				"entry_key": "cycle-count-share",
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.cycle_count_entry.correct_counts": {
			"arguments": {
				"request": "$approval",
				"replaces": "$approval",
				"counted_at": "2026-10-01 10:00:00",
				"entries": [{"item_code": "share-probe-item", "counted_qty": "1"}],
				"entry_key": "cycle-count-share-correct",
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.approve_wiki_write": {
			"arguments": {"name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.continue_approval_chat": {
			"arguments": {"name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.decide": {
			"arguments": {"approve": 1, "decision": "approve", "name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.decide_held_action": {
			"arguments": {"action": "skip", "name": "$pending_action"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.discard_sheet": {
			"arguments": {"name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.dismiss_approval": {
			"arguments": {"name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.edit_and_create_held": {
			"arguments": {"name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.get_approval": {
			"arguments": {"name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.get_pending_action": {
			"arguments": {"name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.get_sheet_candidates": {
			"arguments": {"name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.tag_reviewer": {
			"arguments": {"name": "$approval", "user": "$recipient"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.untag_reviewer": {
			"arguments": {"name": "$approval", "user": "$recipient"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.list_approvals": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.approvals_api.list_approval_reviewers": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.approvals_api.list_approvals_page": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.approvals_api.list_pending_actions_lane": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.approvals_api.list_wiki_write_proposals": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.approvals_api.pending_badge": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.approvals_api.pending_count": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.approvals_api.reject_wiki_write": {
			"arguments": {"name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.restore_approval": {
			"arguments": {"name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.approvals_api.retry_wiki_write": {
			"arguments": {"name": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.dashboards_api.dashboard_for_conversation": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.dashboards_api.list_dashboard_conversations": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.docmeta_api.add_comment": {
			"arguments": {
				"content": "recipient edit",
				"doctype": "Jarvis Conversation",
				"name": "$conversation",
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.docmeta_api.delete_attachment": {
			"arguments": {"doctype": "Jarvis Conversation", "file": "$file", "name": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.docmeta_api.delete_comment": {
			"arguments": {"comment": "$comment"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.docmeta_api.get_docmeta": {
			"arguments": {"doctype": "Jarvis Conversation", "name": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.docmeta_api.toggle_assignment": {
			"arguments": {"doctype": "Jarvis Conversation", "name": "$conversation", "user": "$recipient"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.docmeta_api.toggle_like": {
			"arguments": {"doctype": "Jarvis Conversation", "name": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.docmeta_api.toggle_share": {
			"arguments": {"doctype": "Jarvis Conversation", "name": "$conversation", "user": "$recipient"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.docmeta_api.update_comment": {
			"arguments": {"comment": "$comment", "content": "recipient edit"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.export.download_conversation": {
			"arguments": {"conversation": "$conversation", "format": "md"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.feedback.session_feedback_status": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.feedback.set_reply_reaction": {
			"arguments": {"message_id": "$message", "value": "good"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.feedback.submit_feedback": {
			"arguments": {"message_id": "$message", "rating": "up"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.feedback.submit_session_feedback": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.filebox.bulk_rerun_inbound": {
			"arguments": {"conversations": ["$conversation"]},
			"scope": "chat_scoped",
		},
		"jarvis.chat.filebox.clear_processed_inbound": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.filebox.delete_inbound": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.filebox.delete_inbound_bulk": {
			"arguments": {"conversations": ["$conversation"]},
			"scope": "chat_scoped",
		},
		"jarvis.chat.filebox.drop_file": {"arguments": {"file_url": "$file_url"}, "scope": "chat_scoped"},
		"jarvis.chat.filebox.list_inbound_page": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.filebox.open_waits": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.filebox.rerun_inbound": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.filebox_source.get_source_state": {
			"arguments": {
				"conversation": "$conversation",
				"message": "$message",
				"item": "artifact",
				"file_url": "$file_url",
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.filebox_source.set_source": {
			"arguments": {
				"conversation": "$conversation",
				"message": "$message",
				"item": "artifact",
				"file_url": "$file_url",
				"expected": "",
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.macros_admin_api.admin_stop_run": {
			"arguments": {"run": "$macro_run"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.macros_api.get_macro_run": {"arguments": {"run": "$macro_run"}, "scope": "chat_scoped"},
		"jarvis.chat.macros_api.stop_macro_run": {"arguments": {"run": "$macro_run"}, "scope": "chat_scoped"},
		"jarvis.chat.pwa_send.check_delivery": {
			"arguments": {"request_id": "$request_id"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.pwa_send.send_message": {
			"arguments": {
				"conversation": "$conversation",
				"message": "$message",
				"request_id": "$request_id",
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.report_runs.chat_report_runs": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.send_requests.check_delivery": {
			"arguments": {"request_id": "$request_id"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.send_requests.send_message": {
			"arguments": {
				"conversation": "$conversation",
				"message": "$message",
				"request_id": "$request_id",
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.sharing.get_shared_canvas": {
			"arguments": {"message": "$message", "name": "artifact"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.sharing.get_shared_conversation": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.sharing.get_shared_file": {
			"arguments": {"conversation": "$conversation", "file_url": "$file_url"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.sharing.get_shared_tool_detail": {
			"arguments": {"message": "$message"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.sharing.get_shares": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.sharing.get_sharing_setting": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.sharing.is_shared_with_me": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.sharing.list_all_shares": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.sharing.list_shared_with_me": {"arguments": {}, "scope": "chat_scoped"},
		"jarvis.chat.sharing.revoke_share": {"arguments": {"name": "$share"}, "scope": "chat_scoped"},
		"jarvis.chat.sharing.set_shares": {
			"arguments": {"conversation": "$conversation", "users": ["$outsider"]},
			"scope": "chat_scoped",
		},
		"jarvis.chat.sharing.set_sharing_setting": {"arguments": {"enabled": False}, "scope": "chat_scoped"},
		"jarvis.chat.sharing.share_candidates": {"arguments": {"query": "share-"}, "scope": "chat_scoped"},
		"jarvis.chat.voice_notes_api.save_voice_note": {
			"arguments": {"conversation": "$conversation", "transcript": "recipient note"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.wiki.dismiss_nudge": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		# BASE-11: an agent chat's goal; the read takes the chat's own read rights (owner or
		# a share), the end is the owner's only. A normal chat answers no goal.
		"jarvis.chat.user_agents_api.end_chat_goal": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.user_agents_api.get_chat_goal": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
	}
)

# Actor-aware shared endpoints retain the generic escalation/value sweep.
ENDPOINTS.update(
	{
		"jarvis.chat.collaboration_access.get_access": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_access.set_access": {
			"arguments": {"access_mode": "Chat", "conversation": "$conversation", "user": "$outsider"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_access.set_recipients": {
			"arguments": {
				"conversation": "$conversation",
				"recipients": [{"access_mode": "Chat", "user": "$outsider"}],
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_actions.confirm_action": {
			"arguments": {"action": "$pending_action", "conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_actions.discard_action": {
			"arguments": {"action": "$pending_action", "conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_api.answer_question": {
			"arguments": {"conversation": "$conversation", "decision": "yes", "question": "$approval"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_api.get_canvas": {
			"arguments": {"message": "$message", "name": "artifact"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_api.get_conversation": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_api.get_file": {
			"arguments": {"conversation": "$conversation", "file_url": "$file_url"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_api.get_tool_detail": {
			"arguments": {"message": "$message"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_api.retry_run": {
			"arguments": {"conversation": "$conversation", "run_id": "$run"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_api.send_message": {
			"arguments": {
				"conversation": "$conversation",
				"message": "recipient request",
				"request_id": "11111111-2222-4333-8444-555555555555",
			},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_api.stop_run": {
			"arguments": {"conversation": "$conversation", "run_id": "$run"},
			"scope": "chat_scoped",
		},
		"jarvis.chat.collaboration_api.upload_file": {
			"arguments": {"conversation": "$conversation"},
			"scope": "chat_scoped",
		},
	}
)


_unrelated(
	"jarvis.chat.preferences_api",
	"Caller-owned presentation preferences and suggestion cards (owner-checked by name); shared chat identifiers grant no authority.",
	"""
    get_pending_suggestion
    list_my_preferences
    mark_suggestion_seen
    remove_preference
    respond_to_suggestion
    restore_preference
    set_suggest_preferences
    undo_preference
    """,
)


_unrelated(
	"jarvis.chat.draft_fills_api",
	"Save as default on a master the caller can edit, by finding name; no conversation identifier is taken.",
	"""
    save_pattern_default
    """,
)

# The conversation only tells the fills which values the person typed: it is
# read only when the caller owns the chat, and never echoed.
ENDPOINTS["jarvis.chat.draft_fills_api.get_draft_fills"] = {
	"arguments": {
		"doctype": "Sales Invoice",
		"values": "{}",
		"fields": "[]",
		"tables": "[]",
		"conversation": "$conversation",
	},
	"scope": "chat_scoped",
}

# The card of a routine run by the chat its agent worked in: only for the person the run is for.
ENDPOINTS["jarvis.agents.api_routines.get_approval_card"] = {
	"arguments": {"conversation": "$conversation"},
	"scope": "chat_scoped",
}
