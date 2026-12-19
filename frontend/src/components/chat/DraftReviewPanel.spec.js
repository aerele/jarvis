import { describe, expect, it, vi } from "vitest";

// frappe-ui does not load under vitest: plain stand-ins (src/test/frappeUiStubs.js).
vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import fs from "fs";
import path from "path";
import { mount } from "@vue/test-utils";
import DraftReviewPanel from "./DraftReviewPanel.vue";
import { panelField } from "../../lib/docFields";
import { buildDraftTable } from "../../lib/draftTables";

const meta = (fieldname, fieldtype, extra = {}) => ({
	fieldname,
	label: fieldname,
	fieldtype,
	options: "",
	reqd: 0,
	read_only: 0,
	...extra,
});
function model({ rows = 2, party = "Maruti Hardware" } = {}) {
	const fields = [
		panelField(meta("posting_date", "Date", { label: "Posting Date" }), "2026-12-16"),
		panelField(meta("party", "Link", { label: "Party", options: "Customer", reqd: 1 }), party),
		panelField(meta("note", "Data", { label: "Note" }), ""),
		panelField(meta("currency", "Link", { label: "Currency", read_only: 1 }), ""),
		panelField(
			meta("grand_total", "Currency", { label: "Grand Total", read_only: 1 }),
			"4,72,780.00"
		),
	];
	const table = buildDraftTable({
		fieldname: "items",
		spec: {
			child_doctype: "Item Row",
			label: "Items",
			columns: [
				meta("item", "Data", { label: "Item" }),
				meta("qty", "Float", { label: "Qty" }),
			],
			form_fields: [],
			rule_fields: [],
		},
		required: false,
		proposed: Array.from({ length: rows }, (_, i) => ({ item: "I" + i, qty: i + 1 })),
		saved: [],
		verb: "create",
	});
	return {
		verb: "create",
		doctype: "Payment Entry",
		docName: "",
		fields,
		tables: [table],
		applying: false,
	};
}
const draw = (props = {}, m = model()) =>
	mount(DraftReviewPanel, {
		props: { model: m, surface: "phone", ...props },
		slots: { edit: '<div class="the-form">form</div>' },
	});
const names = (w) => w.findAll(".rp-foot button").map((b) => b.text());

describe("DraftReviewPanel read view", () => {
	// Break: a field is folded away, a date shows as ISO, or a Link is plain text.
	it("shows every field, a date as 16 Dec 2026 and a link as a record link", () => {
		const w = draw();
		// the empty optional "Note" and the empty read-only "Currency" (set on save) are hidden
		expect(w.findAll(".rp-fld")).toHaveLength(3);
		expect(w.text()).not.toContain("Note");
		expect(w.text()).toContain("16 Dec 2026");
		const link = w.find("a.rp-link");
		expect(link.text()).toBe("Maruti Hardware");
		expect(link.attributes("href")).toBe("/app/customer/Maruti%20Hardware");
	});

	// Break: an empty required field looks like an empty optional one, or shows a placeholder, or
	// Create stays on while it is empty.
	it("marks an empty required field: red star, red empty box, no words, Create off, Fill 1", () => {
		const w = draw({}, model({ party: "" }));
		const fld = w.findAll(".rp-fld").find((f) => f.text().includes("Party"));
		expect(fld.find(".rp-star").exists()).toBe(true);
		const box = fld.find(".rp-box-missing");
		expect(box.exists()).toBe(true);
		expect(box.text()).toBe("");
		expect(w.find(".rp-fill").text()).toBe("Fill 1 required field");
		expect(
			w.find(".rp-foot .fui-button[data-variant='solid']").attributes("disabled")
		).toBeDefined();
	});

	// Break: Create stays off after every required value is filled.
	it("Create is on once every required value is filled, and emits create", async () => {
		const w = draw();
		expect(w.find(".rp-fill").exists()).toBe(false);
		const create = w.find(".rp-foot .fui-button[data-variant='solid']");
		expect(create.attributes("disabled")).toBeUndefined();
		await create.trigger("click");
		expect(w.emitted("create")).toHaveLength(1);
	});

	// Break: the fields ERPNext fills on save (Series, Company, currencies, rates) crowd the review.
	it("hides an empty read-only field that is set on save", () => {
		const w = draw();
		expect(w.findAll(".rp-fld").find((f) => f.text().includes("Currency"))).toBeUndefined();
		expect(w.text()).not.toContain("set on save");
	});

	// Break: the footer names drift (Discard, Close, Preview) or the X throws the draft away.
	it("names Create, Edit, Cancel draft; the X only asks to hide", async () => {
		const w = draw();
		expect(names(w)).toEqual(["Create", "Edit", "Cancel draft"]);
		await w.find(".rp-close").trigger("click");
		expect(w.emitted("close")).toHaveLength(1);
		expect(w.emitted("cancel")).toBeUndefined();
		await w.findAll(".rp-foot button")[2].trigger("click");
		expect(w.emitted("cancel")).toHaveLength(1);
	});

	// Break: a long table draws all its rows, loses the way to the rest, or the total.
	it("with more than 5 rows shows 5, Show all N items and the form's total", async () => {
		const w = draw({}, model({ rows: 10 }));
		expect(w.findAll(".rp-table tbody tr")).toHaveLength(5);
		expect(w.find(".rp-more").text()).toContain("Show all 10 items");
		expect(w.find(".rp-total").text()).toBe("Total 4,72,780.00");
		await w.find(".rp-more button").trigger("click");
		expect(w.findAll(".rp-table tbody tr")).toHaveLength(10);
	});

	// Break: numbers in a grid are left-aligned.
	it("right-aligns number columns", () => {
		const w = draw();
		const heads = w.findAll(".rp-table th").map((h) => h.classes().includes("rp-right"));
		expect(heads).toEqual([false, false, true]);
	});
});

describe("DraftReviewPanel edit mode", () => {
	// Break: Edit opens a different panel, or the footer keeps Edit while editing.
	it("shows the host's form in the same panel; footer Create, Done, Cancel draft", async () => {
		const w = draw({ mode: "edit" });
		expect(w.find(".the-form").exists()).toBe(true);
		expect(w.find(".rp-fields").exists()).toBe(false);
		expect(w.find(".fui-badge").text()).toBe("Draft, editing");
		expect(names(w)).toEqual(["Create", "Done", "Cancel draft"]);
		await w.findAll(".rp-foot button")[1].trigger("click");
		expect(w.emitted("done")).toHaveLength(1);
	});

	// Break: an uppercase label comes back through text-transform.
	it("no uppercase text-transform in the draft parts", () => {
		for (const f of ["DraftReviewPanel.vue", "DraftCard.vue"]) {
			const src = fs.readFileSync(path.resolve(__dirname, f), "utf8");
			expect(src, f).not.toMatch(/text-transform\s*:\s*uppercase/);
		}
		const form = fs.readFileSync(path.resolve(__dirname, "DraftEditForm.vue"), "utf8");
		// the old rules stay (the style baseline), and the last rule of each selector turns them off
		expect(form.slice(form.lastIndexOf("No uppercase labels"))).toContain(
			"text-transform: none"
		);
	});
});
