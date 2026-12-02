import { describe, it, expect } from "vitest";
import {
	USER_DEFAULT,
	isToken,
	planFilterDefaults,
	defsKey,
	scrubDefs,
	scrubHtml,
	specFilterNames,
	appliedFilterValues,
} from "./dashboardFilterDefaults";

const company = (extra = {}) => ({
	fieldname: "company",
	label: "Company",
	fieldtype: "Link",
	options: "Company",
	default: USER_DEFAULT,
	reqd: 1,
	...extra,
});
const item = (extra = {}) => ({
	fieldname: "item",
	label: "Item",
	fieldtype: "Link",
	options: "Item",
	default: "",
	reqd: 0,
	...extra,
});

describe("isToken", () => {
	it("matches the token with surrounding whitespace only", () => {
		expect(isToken("$user_default")).toBe(true);
		expect(isToken("  $user_default ")).toBe(true);
		expect(isToken("ACME")).toBe(false);
		expect(isToken(null)).toBe(false);
	});
});

describe("planFilterDefaults", () => {
	it("holds a raw token default as a lookup with an empty value", () => {
		const plan = planFilterDefaults([company(), item({ default: "X" })]);
		expect(plan.values).toEqual({ company: "", item: "X" });
		expect(plan.lookup).toEqual(["company"]);
		expect(plan.failed).toEqual([]);
		expect(plan.rows.company).toEqual(company());
	});

	it("keeps an explicit seed over a token default and needs no lookup", () => {
		const plan = planFilterDefaults([company()], { company: "ACME" });
		expect(plan.values).toEqual({ company: "ACME" });
		expect(plan.lookup).toEqual([]);
	});

	it("keeps an explicitly empty seed (the user cleared it)", () => {
		const plan = planFilterDefaults([company()], { company: "" });
		expect(plan.values).toEqual({ company: "" });
		expect(plan.lookup).toEqual([]);
	});

	it("uses the saved detail's resolved default when its status is ok", () => {
		const plan = planFilterDefaults([item({ default: "ACME", default_status: "ok" })]);
		expect(plan.values).toEqual({ item: "ACME" });
		expect(plan.lookup).toEqual([]);
		expect(plan.failed).toEqual([]);
	});

	it("marks a failed saved default as failed with an empty value and a retry row", () => {
		const plan = planFilterDefaults([company({ default: "", default_status: "failed" })]);
		expect(plan.values).toEqual({ company: "" });
		expect(plan.failed).toEqual(["company"]);
		expect(plan.rows.company.default).toBe(USER_DEFAULT);
		expect(plan.rows.company).not.toHaveProperty("default_status");
	});

	it("treats a URL token like the declared token and never keeps it as a value", () => {
		const resolved = planFilterDefaults([company({ default: "ACME", default_status: "ok" })], {
			company: USER_DEFAULT,
		});
		expect(resolved.values).toEqual({ company: "ACME" });

		const failed = planFilterDefaults([company({ default: "", default_status: "failed" })], {
			company: USER_DEFAULT,
		});
		expect(failed.failed).toEqual(["company"]);
		expect(failed.values).toEqual({ company: "" });
	});

	it("looks up a URL token on a def that declares no token default", () => {
		const plan = planFilterDefaults([item()], { item: " $user_default " });
		expect(plan.values).toEqual({ item: "" });
		expect(plan.lookup).toEqual(["item"]);
		expect(plan.rows.item.default).toBe(USER_DEFAULT);
	});
});

describe("defsKey", () => {
	it("changes with a default or option change and ignores resolved status fields", () => {
		const a = defsKey([company()]);
		expect(defsKey([company({ options: "Other" })])).not.toBe(a);
		expect(defsKey([company({ default: "ACME" })])).not.toBe(a);
		expect(defsKey([company({ default_status: "failed" })])).toBe(a);
	});
});

describe("scrubDefs", () => {
	it("blanks token defaults and fills the given values for the rest of the contract", () => {
		const out = scrubDefs([company(), item({ default: "X" })], { company: "ACME" });
		expect(out[0].default).toBe("ACME");
		expect(out[1].default).toBe("X");
		expect(JSON.stringify(out)).not.toContain("$");
	});

	it("blanks a token with no value", () => {
		expect(scrubDefs([company()], {})[0].default).toBe("");
	});
});

describe("scrubHtml", () => {
	const block = (defs) =>
		`<div>$user_default in prose?</div><script type="application/json" id="jarvis-filters">${JSON.stringify(
			{ filters: defs }
		)}</script>`;

	it("replaces the token default inside the filters block with the resolved value", () => {
		const out = scrubHtml(block([company()]), { company: "ACME" });
		expect(out).toContain('"default":"ACME"');
		expect(out).not.toMatch(/"default":"\$user_default"/);
	});

	it("blanks the token when no value is resolved", () => {
		expect(scrubHtml(block([company()]), {})).toContain('"default":""');
	});

	it("leaves html without a token, or without a block, untouched", () => {
		const plain = block([item({ default: "X" })]);
		expect(scrubHtml(plain, {})).toBe(plain);
		expect(scrubHtml("<p>hi</p>", {})).toBe("<p>hi</p>");
	});

	it("finds a token the JSON escapes, since the parsed default is what counts", () => {
		const escaped = block([company()]).replace(
			'"default":"$user_default"',
			'"default":"\\u0024user_default"'
		);
		expect(escaped).toContain("u0024user_default");
		const out = scrubHtml(escaped, { company: "ACME" });
		expect(out).toContain('"default":"ACME"');
		expect(out).not.toContain("u0024user_default");
	});

	it("escapes the replacement so a value cannot close the script tag", () => {
		const out = scrubHtml(block([company()]), { company: "</script><b>x" });
		expect(out).not.toContain("</script><b>");
	});
});

describe("specFilterNames", () => {
	it("collects every $filter placeholder at any depth", () => {
		const spec = {
			doctype: "Sales Invoice",
			filters: [["company", "=", { $filter: "company" }]],
			or_filters: { x: [{ $filter: "item" }] },
			note: { not: "a placeholder", $filter: "x", extra: 1 },
		};
		expect([...specFilterNames(spec)].sort()).toEqual(["company", "item"]);
	});

	it("returns an empty set for non-objects", () => {
		expect(specFilterNames(null).size).toBe(0);
		expect(specFilterNames("x").size).toBe(0);
	});
});

describe("appliedFilterValues", () => {
	const defs = [company(), item()];

	it("gives every declared filter its value, with the bar's label when it matches", () => {
		const labels = { company: { value: "ACME", label: "Acme Limited" } };
		expect(appliedFilterValues(defs, { company: "ACME", item: "" }, labels)).toEqual({
			company: { value: "ACME", label: "Acme Limited" },
			item: { value: "", label: "" },
		});
	});

	it("falls back to the raw value when there is no label, or it belongs to another value", () => {
		const labels = { company: { value: "OLD", label: "Old Limited" } };
		expect(appliedFilterValues(defs, { company: "ACME", item: "X" }, labels)).toEqual({
			company: { value: "ACME", label: "ACME" },
			item: { value: "X", label: "X" },
		});
		expect(appliedFilterValues(defs, { company: "ACME" })).toEqual({
			company: { value: "ACME", label: "ACME" },
			item: { value: "", label: "" },
		});
	});

	it("never carries the token: it reads as an empty value", () => {
		const out = appliedFilterValues(defs, { company: USER_DEFAULT });
		expect(out.company).toEqual({ value: "", label: "" });
		expect(JSON.stringify(out)).not.toContain(USER_DEFAULT);
	});

	it("is {} with no declared filters", () => {
		expect(appliedFilterValues([], { company: "ACME" })).toEqual({});
		expect(appliedFilterValues(undefined)).toEqual({});
	});
});
