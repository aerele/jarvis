# Script automations: check a site for partly saved vouchers

An older Jarvis version could let a save go on after the database had dropped its
transaction during a Script automation. Only the later part of the save was then stored.
The save now stops and asks the user to try again. These queries help an operator find
vouchers that were saved partly before the update.

- The queries only read. They repair nothing.
- A result is a candidate. A person must check each voucher before any change.
- Run them with `bench --site <site> mariadb`.
- Set the date window first, with the statement below. `bench mariadb` limits a session
  (1,000 result rows, a maximum join size). The statement also switches these limits off.
- Queries 1, 2 and 4 can read complete tables on a large site. Run them at a quiet time.

```sql
SET @from_date = '2026-01-01', @to_date = '2026-02-01',
	SESSION sql_select_limit = DEFAULT, max_join_size = DEFAULT;
```

## 1. Drafts that have ledger rows

A draft must have no ledger rows. The window is the time when the ledger rows were written.
Add other voucher types of the site to the list if necessary.

```sql
SELECT l.voucher_type, l.voucher_no, GROUP_CONCAT(DISTINCT l.ledger) AS ledgers, COUNT(*) AS ledger_rows
FROM (
	SELECT 'GL Entry' AS ledger, voucher_type, voucher_no FROM `tabGL Entry`
	WHERE creation >= @from_date AND creation < @to_date
	UNION ALL
	-- version 15 has no index on "creation" here, but one on "modified" (never before "creation")
	SELECT 'Stock Ledger Entry', voucher_type, voucher_no FROM `tabStock Ledger Entry`
	WHERE modified >= @from_date AND creation >= @from_date AND creation < @to_date
	UNION ALL
	SELECT 'Payment Ledger Entry', voucher_type, voucher_no FROM `tabPayment Ledger Entry`
	WHERE modified >= @from_date AND creation >= @from_date AND creation < @to_date
) l
WHERE (l.voucher_type, l.voucher_no) IN (
	SELECT 'Journal Entry', name FROM `tabJournal Entry` WHERE docstatus = 0
	UNION ALL SELECT 'Payment Entry', name FROM `tabPayment Entry` WHERE docstatus = 0
	UNION ALL SELECT 'Sales Invoice', name FROM `tabSales Invoice` WHERE docstatus = 0
	UNION ALL SELECT 'Purchase Invoice', name FROM `tabPurchase Invoice` WHERE docstatus = 0
	UNION ALL SELECT 'Delivery Note', name FROM `tabDelivery Note` WHERE docstatus = 0
	UNION ALL SELECT 'Purchase Receipt', name FROM `tabPurchase Receipt` WHERE docstatus = 0
	UNION ALL SELECT 'Stock Entry', name FROM `tabStock Entry` WHERE docstatus = 0
	UNION ALL SELECT 'Stock Reconciliation', name FROM `tabStock Reconciliation` WHERE docstatus = 0
)
GROUP BY l.voucher_type, l.voucher_no;
```

## 2. Submitted vouchers without ledger rows

This check covers Journal Entry and Payment Entry only, and it is of use only on a site with
Script automations. The window is the last change of the voucher.

```sql
SELECT 'Journal Entry' AS voucher_type, v.name AS voucher_no, v.modified
FROM `tabJournal Entry` v
WHERE v.docstatus = 1 AND v.modified >= @from_date AND v.modified < @to_date
	AND NOT EXISTS (
		SELECT 1 FROM `tabGL Entry` g WHERE g.voucher_type = 'Journal Entry' AND g.voucher_no = v.name
	)
UNION ALL
SELECT 'Payment Entry', v.name, v.modified
FROM `tabPayment Entry` v
WHERE v.docstatus = 1 AND v.modified >= @from_date AND v.modified < @to_date
	AND NOT EXISTS (
		SELECT 1 FROM `tabGL Entry` g WHERE g.voucher_type = 'Payment Entry' AND g.voucher_no = v.name
	);
```

## 3. Vouchers with doubled ledger rows

A voucher that stayed a draft and was submitted again can have each row twice. This check
covers Journal Entry and Payment Entry only. The window is the posting date. Two equal lines
can also be correct, so compare the rows with the voucher.

```sql
SELECT voucher_type, voucher_no, account, debit, credit, COUNT(*) AS copies
FROM `tabGL Entry`
WHERE voucher_type IN ('Journal Entry', 'Payment Entry') AND is_cancelled = 0
	AND posting_date >= @from_date AND posting_date < @to_date
GROUP BY voucher_type, voucher_no, account, party_type, party, cost_center, project,
	against_voucher_type, against_voucher, voucher_detail_no, debit, credit
HAVING COUNT(*) > 1;
```

## 4. Journal Entries that do not agree with their ledger rows

A draft that was changed before the second submit has the old rows and the new rows. For each
account, the ledger rows (not cancelled) must have the same net amount as the voucher lines,
in company currency. The window is the last change of the voucher.

```sql
SELECT voucher_no, account, SUM(in_ledger) AS in_ledger, SUM(in_voucher) AS in_voucher
FROM (
	SELECT v.name AS voucher_no, g.account, g.debit - g.credit AS in_ledger, 0 AS in_voucher
	FROM `tabJournal Entry` v
	JOIN `tabGL Entry` g ON g.voucher_type = 'Journal Entry' AND g.voucher_no = v.name
	WHERE v.docstatus = 1 AND v.modified >= @from_date AND v.modified < @to_date
		AND g.is_cancelled = 0
	UNION ALL
	SELECT v.name, a.account, 0, a.debit - a.credit
	FROM `tabJournal Entry` v
	JOIN `tabJournal Entry Account` a ON a.parenttype = 'Journal Entry' AND a.parent = v.name
	WHERE v.docstatus = 1 AND v.modified >= @from_date AND v.modified < @to_date
) amounts
GROUP BY voucher_no, account
HAVING ABS(SUM(in_ledger) - SUM(in_voucher)) > 0.5;
```

The check compares net amounts for each account. Thus foreign currencies, one account on both
sides, negative amounts and balancing lines for accounting dimensions give no result. A
difference of 0.5 or less is ignored (rounding). Candidates that are not damage: a round-off
account or a cost center allocation that moves more than 0.5.

## 5. Automation runs that met a database conflict

These documents were saved while an older version ignored the conflict. Jarvis deletes
activity rows after 90 days, so no result for an older period proves nothing. A script that
caught the error itself left no such row, so use the checks above also.

```sql
SELECT creation, trigger_label, target_doctype, target_docname, doc_event
FROM `tabJarvis Trigger Activity`
WHERE status = 'Failed' AND action_type = 'Script'
	AND creation >= @from_date AND creation < @to_date
	-- older rows name the error only in "detail"; a stopped save saved nothing
	AND (summary LIKE '%QueryDeadlockError%' OR detail LIKE '%QueryDeadlockError%')
	AND summary <> 'database conflict (save stopped, try again)'
ORDER BY creation;
```
