"""HRMS vouchers and ledger rows for the Payment Calendar v2 site tests."""

import frappe
from frappe.utils import add_days

from jarvis.tests.payment_calendar_fixtures import ensure_gender


def department(fx, suffix):
	name = fx._next_name(suffix)
	frappe.get_doc(
		doctype="Department",
		name=name,
		department_name=name,
		company=fx.company,
		is_group=0,
	).db_insert()
	return name


def employee(fx, department=None, user_id=None):
	return fx._insert(
		frappe.new_doc(
			"Employee",
			first_name=fx._next_name("Employee"),
			company=fx.company,
			status="Active",
			gender=ensure_gender(),
			date_of_birth=add_days(fx.today, -10_000),
			date_of_joining=fx.today,
			department=department,
			user_id=user_id,
			create_user_permission=int(bool(user_id)),
		)
	).name


def expense_claim_for(fx, worker, amount, *, account=None):
	claim_type = fx._next_name("Travel")
	fx._insert(
		frappe.new_doc(
			"Expense Claim Type",
			expense_type=claim_type,
			accounts=[{"company": fx.company, "default_account": fx.expense}],
		),
		name=claim_type,
	)
	return fx._submit(
		frappe.new_doc(
			"Expense Claim",
			employee=worker,
			expense_approver="Administrator",
			company=fx.company,
			department=frappe.db.get_value("Employee", worker, "department"),
			posting_date=fx.today,
			approval_status="Approved",
			payable_account=account or fx.payable,
			cost_center=fx.cost_center,
			currency="INR",
			exchange_rate=1,
			expenses=[
				{
					"expense_date": fx.today,
					"expense_type": claim_type,
					"default_account": fx.expense,
					"cost_center": fx.cost_center,
					"amount": amount,
					"sanctioned_amount": amount,
					"currency": "INR",
				},
			],
		)
	)


def advance_settled_claim(fx, worker):
	advance = fx.insert(
		"Employee Advance",
		"EmployeeAdvance",
		employee=worker,
		company=fx.company,
		posting_date=fx.today,
		docstatus=1,
		advance_account=fx.receivable,
		advance_amount=70,
		paid_amount=70,
		claimed_amount=30,
		currency="INR",
		exchange_rate=1,
	)
	advance_payment(fx, worker, advance, suffix="AdvancePayment")
	claim = fx.prefix + "AdvancedClaim"
	fx.voucher_lines(
		"Expense Claim",
		claim,
		[
			{"suffix": "AdvancedClaimPayable", "amount": 100, "party_type": "Employee", "party": worker},
			{"suffix": "AdvancedClaimAdvance", "amount": -30, **_advance_line(fx, worker, advance)},
		],
		header={
			"employee": worker,
			"department": frappe.db.get_value("Employee", worker, "department"),
			"payable_account": fx.payable,
			"total_claimed_amount": 130,
			"total_sanctioned_amount": 130,
			"total_advance_amount": 30,
			"grand_total": 100,
		},
	)
	return claim, advance


def advance_payment(fx, worker, advance, *, suffix):
	return fx.voucher_lines(
		"Payment Entry",
		fx.prefix + suffix,
		[{"suffix": suffix + "Line", "amount": 70, **_advance_line(fx, worker, advance)}],
	)


def gratuity_line(fx, worker, *, account=None):
	return fx.voucher_lines(
		"Gratuity",
		fx.prefix + "Gratuity",
		[
			{
				"suffix": "GratuityLine",
				"amount": 60,
				"party_type": "Employee",
				"party": worker,
				"account": account or fx.payable,
			}
		],
		header={"employee": worker},
	)


def payroll_lines(fx, *, bank_due_date=None):
	target = fx.insert(
		"Payroll Entry",
		"Payroll",
		company=fx.company,
		posting_date=fx.today,
		docstatus=1,
		start_date=fx.today,
		end_date=fx.today,
		payroll_payable_account=fx.payable,
	)
	for suffix, amount, voucher_type, due_date in (
		("Accrual", 1000, "Journal Entry", None),
		("Bank", -400, "Bank Entry", bank_due_date),
	):
		fx.voucher_lines(
			"Journal Entry",
			fx.prefix + suffix,
			[
				{
					"suffix": suffix + "Payroll",
					"amount": amount,
					"due_date": due_date,
					"against_voucher_type": "Payroll Entry",
					"against_voucher_no": target,
				}
			],
			header={"voucher_type": voucher_type, "is_opening": "No", "due_date": due_date},
		)
	return target


def _advance_line(fx, worker, advance):
	return {
		"account_type": "Receivable",
		"account": fx.receivable,
		"party_type": "Employee",
		"party": worker,
		"against_voucher_type": "Employee Advance",
		"against_voucher_no": advance,
		"advance_voucher": ("Employee Advance", advance),
	}
