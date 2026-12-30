"""Effective finance access and current permission proofs for every delivery."""

import json
from hashlib import sha256

import frappe

from jarvis.permissions import require_jarvis_access
from jarvis.tools._ledger_access import gl_dimension_doctypes

# What the Accounts Payable / Receivable Link columns point at (not already listed in `_doctypes`): the report row
# filter applies user permissions on them, so a change to their permission rows must change the fingerprint.
REPORT_LINK_DOCTYPES = (
	"Contact",
	"Currency",
	"Customer Group",
	"DocType",
	"Payment Term",
	"Project",
	"Sales Person",
	"Supplier Group",
	"Territory",
)


def refresh_actor_access() -> str:
	actor = frappe.session.user
	user = frappe.db.get_value("User", actor, ["enabled", "user_type"], as_dict=True)
	if not user or not user.enabled or user.user_type != "System User" or actor == "Guest":
		raise frappe.PermissionError("Payment Calendar access is unavailable.")
	frappe.cache.hdel("roles", actor)
	frappe.cache.hdel("user_permissions", actor)
	frappe.clear_document_cache("User", actor)
	frappe.local.role_permissions = {}
	require_jarvis_access()
	return actor


def _doctypes():
	configured = frappe.get_all(
		"Party Type", filters={"account_type": ["in", ["Payable", "Receivable"]]}, pluck="name"
	)
	return sorted(
		{
			"Company",
			"Account",
			"GL Entry",
			"Payment Ledger Entry",
			"Purchase Invoice",
			"Sales Invoice",
			"Journal Entry",
			"Payment Entry",
			"Supplier",
			"Customer",
			"Report",
			"Payment Schedule",
			"Purchase Taxes and Charges",
			*REPORT_LINK_DOCTYPES,
			*gl_dimension_doctypes(),
			*(dt for dt in configured if frappe.db.exists("DocType", dt)),
		}
	)


def _rows(doctype, filters=None, fields=None, or_filters=None):
	return frappe.get_all(
		doctype,
		filters=filters or {},
		or_filters=or_filters,
		fields=fields or ["*"],
		order_by="name",
		limit_page_length=0,
	)


def _hook_identity(value):
	if callable(value):
		return value.__module__ + "." + value.__qualname__
	if isinstance(value, dict):
		return {key: _hook_identity(item) for key, item in value.items()}
	if isinstance(value, (list, tuple)):
		return [_hook_identity(item) for item in value]
	return value


# Input names used by permission fingerprint tooling.
FINGERPRINT_INPUTS = (
	"scope",
	"user",
	"roles",
	"role_definitions",
	"user_permissions",
	"doc_permissions",
	"custom_permissions",
	"reports",
	"report_roles",
	"custom_report_roles",
	"custom_role_children",
	"dimensions",
	"party_types",
	"properties",
	"custom_fields",
	"field_permissions",
	"shares",
	"company",
	"accounts",
	"floor",
	"defaults",
	"system",
	"fiscal_years",
	"fiscal_companies",
	"fetch",
	"hooks",
	"server_scripts",
	"server_script_enabled",
	"domains",
)


def fingerprint_hash(data: dict) -> str:
	return sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
