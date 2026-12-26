"""Add the Jarvis Turn Usage columns that say how a turn was paid for and what it was for,
and fill them in on old rows where the row itself gives the answer.

A row that does not say how it was paid for keeps an empty ``recorded_auth_mode`` (unknown).
Its provider's name is not proof: most providers can be used in more than one way.

The table can be large, so rows are updated in batches by ``name`` and each batch is
committed. Every update only touches rows still missing the value, so the patch can be
stopped and run again.
"""

import frappe
from pypika.functions import Coalesce, Lower, Substring
from pypika.terms import Case

TURN_USAGE = "Jarvis Turn Usage"
BATCH = 5000
# Names the runtime itself gives a signed-in plan. An API key never runs under these.
SUBSCRIPTION_PROVIDERS = ("anthropic_cli", "claude-cli", "openai-codex", "cliproxy-subs")


def execute() -> None:
	frappe.reload_doc("jarvis", "doctype", "jarvis_turn_usage")
	tu = frappe.qb.DocType(TURN_USAGE)
	done = ""
	while True:
		names = (frappe.qb.from_(tu).select(tu.name).where(tu.name > done).orderby(tu.name).limit(BATCH)).run(
			pluck=True
		)
		if not names:
			return
		_backfill(tu, (tu.name > done) & (tu.name <= names[-1]))
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- one transaction per batch
		done = names[-1]


def _backfill(tu, batch) -> None:
	def blank(column):
		return Coalesce(column, "") == ""

	def update(where):
		return frappe.qb.update(tu).where(batch & where)

	# Reasoning: already inside the output count, or billed on top of it.
	reported = (Coalesce(tu.reasoning_reported, 0) == 1) & blank(tu.reasoning_inclusion_mode)
	included = Coalesce(tu.reasoning_included_in_output, 1)
	(
		update(reported & (included == 1))
		.set(tu.additional_reasoning_tokens, 0)
		.set(tu.reasoning_inclusion_mode, "included")
	).run()
	(
		update(reported & (included == 0))
		.set(tu.additional_reasoning_tokens, Coalesce(tu.reasoning_tokens, 0))
		.set(tu.reasoning_inclusion_mode, "additional")
	).run()

	# What the turn was for, and whose it was.
	background = (tu.profile_tier == "auxiliary") | tu.profile_agent_id.like("aux:%")
	(
		update(blank(tu.usage_kind) & Coalesce(tu.attribution_scope, "").isin(["", "user"]))
		.set(
			tu.usage_kind,
			Case()
			.when(blank(tu.user), "unattributed")
			.when(background, "auxiliary_user")
			.else_("interactive"),
		)
		.set(tu.attribution_scope, Case().when(blank(tu.user), "unattributed").else_("user"))
	).run()
	(
		update(tu.profile_agent_id.like("aux:%") & blank(tu.auxiliary_feature)).set(
			tu.auxiliary_feature, Substring(tu.profile_agent_id, 5, 140)
		)
	).run()

	# How it was paid for. Providers only report a charge for an API key.
	has_cost = (Coalesce(tu.provider_cost_reported, 0) == 1) & tu.provider_cost_usd.notnull()
	update(blank(tu.recorded_auth_mode) & has_cost).set(tu.recorded_auth_mode, "api_key").run()
	(
		update(
			blank(tu.recorded_auth_mode)
			& Lower(Coalesce(tu.recorded_provider, "")).isin(SUBSCRIPTION_PROVIDERS)
		).set(tu.recorded_auth_mode, "subscription")
	).run()
