"""Reload Jarvis Turn Usage for Phase 3 historical attribution, pricing snapshots, and composite indexes."""

import frappe


def execute() -> None:
	frappe.reload_doc("jarvis", "doctype", "jarvis_turn_usage")
