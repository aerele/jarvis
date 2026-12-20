"""Reload Jarvis Turn Usage for Phase 3.2 mixed-reasoning, auxiliary attribution, and period-key snapshot fields, and safely backfill existing rows without fabricating ownership."""

import frappe


def execute() -> None:
	frappe.reload_doc("jarvis", "doctype", "jarvis_turn_usage")

	if frappe.db.has_column("Jarvis Turn Usage", "additional_reasoning_tokens") and frappe.db.has_column(
		"Jarvis Turn Usage", "reasoning_inclusion_mode"
	):
		frappe.db.sql(
			"""
			UPDATE `tabJarvis Turn Usage`
			SET additional_reasoning_tokens = 0,
				reasoning_inclusion_mode = 'included'
			WHERE COALESCE(reasoning_reported, 0) = 1
			  AND COALESCE(reasoning_included_in_output, 1) = 1
			  AND COALESCE(reasoning_inclusion_mode, '') = ''
			"""
		)
		frappe.db.sql(
			"""
			UPDATE `tabJarvis Turn Usage`
			SET additional_reasoning_tokens = COALESCE(reasoning_tokens, 0),
				reasoning_inclusion_mode = 'additional'
			WHERE COALESCE(reasoning_reported, 0) = 1
			  AND COALESCE(reasoning_included_in_output, 1) = 0
			  AND COALESCE(reasoning_inclusion_mode, '') = ''
			"""
		)

	if frappe.db.has_column("Jarvis Turn Usage", "usage_kind") and frappe.db.has_column(
		"Jarvis Turn Usage", "attribution_scope"
	):
		# Rows seeded by the previous DocType defaults can be identified as
		# legacy when their tier or missing user contradicts those defaults.
		frappe.db.sql(
			"""
			UPDATE `tabJarvis Turn Usage`
			SET usage_kind = CASE
					WHEN COALESCE(user, '') = '' THEN 'unattributed'
					WHEN profile_tier = 'auxiliary' OR profile_agent_id LIKE 'aux:%' THEN 'auxiliary_user'
					ELSE 'interactive'
				END,
				attribution_scope = CASE
					WHEN COALESCE(user, '') = '' THEN 'unattributed'
					ELSE 'user'
				END
			WHERE (COALESCE(usage_kind, '') = '' AND COALESCE(attribution_scope, '') IN ('', 'user'))
			   OR (
				usage_kind = 'interactive'
				AND COALESCE(attribution_scope, '') IN ('', 'user')
				AND (profile_tier = 'auxiliary' OR profile_agent_id LIKE 'aux:%' OR COALESCE(user, '') = '')
			   )
			"""
		)

	if frappe.db.has_column("Jarvis Turn Usage", "auxiliary_feature"):
		frappe.db.sql(
			"""
			UPDATE `tabJarvis Turn Usage`
			SET auxiliary_feature = SUBSTRING(profile_agent_id, 5)
			WHERE profile_agent_id LIKE 'aux:%'
			  AND COALESCE(auxiliary_feature, '') = ''
			"""
		)
