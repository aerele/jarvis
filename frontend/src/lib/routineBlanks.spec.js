import { describe, expect, it } from "vitest";
import { blanks } from "./routineBlanks";

const LISTS = {
	calculations: [
		{ name: "group_sum", inputs: ["key", "value"] },
		{ name: "join_rows", inputs: ["key", "value", "other_key", "other_value"] },
	],
	apps: [
		{
			key: "gmail",
			reads: [],
			changes: [
				{
					id: "create_draft",
					args: [
						{ name: "to", label: "To", required: 1 },
						{ name: "body", label: "Body", required: 1 },
						{ name: "cc", label: "Cc" },
					],
				},
			],
		},
	],
};
const FIND = { step: "erp.list", out: "found", params: { doctype: "ToDo", fields: ["name"] } };
// what the page says about a second step
const said = (step, params) => blanks([FIND, { step, out: "x", params }], LISTS)[2];
const on = { input_from: "found" };
const to = { values_from: "found", doctype: "ToDo" };

describe("an empty box is named as the form names it", () => {
	it.each([
		[
			"code.method",
			{ ...on, method: "group_sum", inputs: {} },
			'"One group for each" and "Add up"',
		],
		["code.method", { ...on, method: "group_sum", inputs: { key: "a" } }, 'Fill in "Add up".'],
		["code.method", { ...on, method: "join_rows", inputs: {} }, '"Compare with"'],
		["check.rule", { ...on, rule: "required_fields", fields: [] }, "must have a value"],
		["check.rule", { ...on, rule: "keep_if:>0" }, "number field"],
		[
			"check.exists",
			{ ...on, doctype: "Quotation", match_from: { a: "" } },
			"find the Quotation",
		],
		["erp.create_draft", { ...to, fields: [], defaults: {} }, "fields to fill"],
		["erp.update", { ...to, doctype: "", defaults: { a: 1 } }, "no record to update"],
		[
			"app.act",
			{ ...on, app: "gmail", action: "create_draft", args_from: { to: "a" } },
			"Body",
		],
	])("%s %o", (step, params, words) => {
		expect(said(step, params)).toContain(words);
	});

	it("asks for a value that would empty the field, but takes 0 and no", () => {
		expect(said("erp.update", { ...to, defaults: { due_date: "" } })).toContain("Due date");
		expect(said("erp.update", { ...to, defaults: { amount: 0, urgent: false } })).toBe(
			undefined
		);
	});

	it("says a deleted source is gone, and leaves an email's own text names alone", () => {
		expect(said("think.json", { input_from: "old", prompt: "x" })).toContain("is gone");
		expect(said("notify.owner", { body_from: "old.message" })).toContain("is gone");
		const mail = { ...on, doctype: "ToDo", to: "a@b.example" };
		expect(said("erp.send_email", { ...mail, subject_from: "s", body_from: "m" })).toBe(
			undefined
		);
	});
});
