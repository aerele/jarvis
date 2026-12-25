"""Reload Jarvis Turn Usage for recorded_auth_mode and safely backfill only unambiguous historical execution credentials."""

import frappe


def execute() -> None:
	frappe.reload_doc("jarvis", "doctype", "jarvis_turn_usage")

	if not frappe.db.has_column("Jarvis Turn Usage", "recorded_auth_mode"):
		return

	if frappe.db.has_column("Jarvis Turn Usage", "provider_cost_reported") and frappe.db.has_column(
		"Jarvis Turn Usage", "provider_cost_usd"
	):
		frappe.db.sql(
			"""
			UPDATE `tabJarvis Turn Usage`
			SET recorded_auth_mode = 'api_key'
			WHERE COALESCE(recorded_auth_mode, '') = ''
			  AND COALESCE(provider_cost_reported, 0) = 1
			  AND provider_cost_usd IS NOT NULL
			"""
		)

	if frappe.db.has_column("Jarvis Turn Usage", "recorded_provider"):
		frappe.db.sql(
			"""
			UPDATE `tabJarvis Turn Usage`
			SET recorded_auth_mode = 'subscription'
			WHERE COALESCE(recorded_auth_mode, '') = ''
			  AND LOWER(COALESCE(recorded_provider, '')) IN (
				'anthropic_cli',
				'claude-cli',
				'openai-codex',
				'cliproxy-subs'
			  )
			"""
		)
		frappe.db.sql(
			"""
			UPDATE `tabJarvis Turn Usage`
			SET recorded_auth_mode = 'api_key'
			WHERE COALESCE(recorded_auth_mode, '') = ''
			  AND LOWER(COALESCE(recorded_provider, '')) IN (
				'openrouter',
				'deepseek',
				'deepseek_api',
				'google',
				'gemini',
				'google_ai',
				'google gemini',
				'mistral',
				'mistral_api',
				'groq',
				'groq_api',
				'together',
				'together ai',
				'zai',
				'zai_api',
				'zai_coding',
				'fireworks',
				'fireworks_ai',
				'cohere',
				'perplexity',
				'azure',
				'azure_openai',
				'bedrock',
				'aws_bedrock',
				'vertex',
				'vertex_ai',
				'google_vertex'
			  )
			"""
		)
