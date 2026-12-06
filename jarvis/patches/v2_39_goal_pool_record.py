"""BASE-11 goal gate, security review round 2 (F1): the record that the runtime holds an all
Claude plan pool moved from redis into two hidden Jarvis Settings fields
(``user_agents.PUSHED_FP`` / ``APPLIED_FP``). On a site that has never had a pool apply since
this code, the record is empty, so every agent would lose the goal tools on the release until
the next pool apply. This writes it once, from the state the site already trusts.

The proof is the one the product used before the gate existed: ``last_sync_status`` starts with
"ok" and ``llm_pool_synced_at`` is set. A pool save writes a "pending:" status in the save
itself (``_enqueue_pool_sync`` -> ``_stamp_pool_pending``), so "ok" means no pool change is
waiting for its apply, and the pool that is stored is the pool that was applied. Residual risk:
an apply admin reported but the runtime later lost (a container rebuilt on an older pool) reads
"ok" too; that was also true of the gate before, and the next pool push re-checks it. Only when
user agents are on, the stored pool is all Claude plan, and no record exists. No commit: the
migrate commits.
"""

import frappe

SETTINGS = "Jarvis Settings"


def execute():
	from jarvis.chat import user_agents

	if not user_agents.is_enabled():
		return
	if frappe.db.get_single_value(SETTINGS, user_agents.APPLIED_FP, cache=False):
		return
	settings = frappe.get_cached_doc(SETTINGS)
	if not str(settings.get("last_sync_status") or "").startswith("ok"):
		return
	if not settings.get("llm_pool_synced_at") or not user_agents.goals_runtime_ok(settings):
		return
	fp = user_agents.pool_fp(settings)
	frappe.db.set_single_value(
		SETTINGS, {user_agents.PUSHED_FP: fp, user_agents.APPLIED_FP: fp}, update_modified=False
	)
