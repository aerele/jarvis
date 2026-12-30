"""ERPNext report rows and direct document gates for the PR-F site test."""

from collections import defaultdict
from decimal import Decimal

import frappe
from frappe.desk import query_report


def report_rows(actor, side, company, report_date, voucher_types):
	return report_totals(report_details(actor, side, company, report_date, voucher_types))


def report_totals(rows):
	return {key: sum(Decimal(str(row["outstanding"])) for row in entries) for key, entries in rows.items()}


def report_details(actor, side, company, report_date, voucher_types):
	previous = frappe.session.user
	try:
		frappe.set_user(actor)
		result = query_report.run(
			"Accounts Payable" if side == "Payable" else "Accounts Receivable",
			filters={
				"company": company,
				"report_date": str(report_date),
				"ageing_based_on": "Due Date",
				"range": "30,60,90,120",
				"based_on_payment_terms": 0,
				"group_by_party": 0,
			},
			ignore_prepared_report=True,
		)
		rows = defaultdict(list)
		for row in result["result"]:
			# Frappe appends a list for the grand total after normalizing the detail rows.
			if not isinstance(row, dict):
				continue
			if row.get("voucher_type") in voucher_types and row.get("voucher_no"):
				key = tuple(row.get(field) for field in ("voucher_type", "voucher_no", "party_type", "party"))
				rows[key].append(row)
		return dict(rows)
	finally:
		frappe.set_user(previous)


def gate3(actor, rows):
	previous = frappe.session.user
	try:
		frappe.set_user(actor)
		grouped = defaultdict(set)
		for doctype, name, _, _ in rows:
			grouped[doctype].add(name)
		for doctype, names in grouped.items():
			if frappe.has_permission(doctype, "read", ignore_share_permissions=True):
				grouped[doctype] = set(
					frappe.get_list(doctype, filters={"name": ["in", sorted(names)]}, pluck="name", limit=0)
				)
		return {key: amount for key, amount in rows.items() if key[1] in grouped[key[0]]}
	finally:
		frappe.set_user(previous)


def gate4(actor, rows):
	previous = frappe.session.user
	try:
		frappe.set_user(actor)
		grouped = defaultdict(set)
		for _, _, doctype, name in rows:
			grouped[doctype].add(name)
		allowed = {
			doctype: set(
				frappe.get_list(doctype, filters={"name": ["in", sorted(names)]}, pluck="name", limit=0)
			)
			for doctype, names in grouped.items()
		}
		return {key: amount for key, amount in rows.items() if key[3] in allowed[key[2]]}
	finally:
		frappe.set_user(previous)
