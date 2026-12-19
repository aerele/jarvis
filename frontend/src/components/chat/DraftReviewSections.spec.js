import { describe, expect, it, vi } from "vitest";
vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import { mount } from "@vue/test-utils";
import DraftReviewPanel from "./DraftReviewPanel.vue";
import DraftMoneyInput from "./DraftMoneyInput.vue";
import { panelField } from "../../lib/docFields";
import { buildDraftTable } from "../../lib/draftTables";
import { parseMoney } from "../../lib/draftFormat";

const meta = (fieldname, fieldtype, extra = {}) => ({
	fieldname,
	label: extra.label || fieldname,
	fieldtype,
	options: "",
	reqd: 0,
	read_only: 0,
	...extra,
});
const sec = (label, fieldname) => ({ fieldtype: "Section Break", fieldname, label });
const fld = (fieldname, fieldtype = "Data") => ({ fieldtype, fieldname, label: fieldname });

function model(over = {}) {
	const table = buildDraftTable({
		fieldname: "items",
		spec: {
			child_doctype: "Row",
			label: "Items",
			columns: [
				meta("item", "Data", { label: "Item" }),
				meta("rate", "Currency", { label: "Rate" }),
				meta("qty", "Float", { label: "Qty" }),
			],
			form_fields: [],
			rule_fields: [],
		},
		required: false,
		proposed: [{ item: "Bolt", rate: 472780, qty: 2 }],
		saved: [],
		verb: "create",
	});
	return {
		verb: "create",
		doctype: "Sales Order",
		docName: "",
		currency: "INR",
		fields: [
			panelField(meta("customer", "Data", { label: "Customer", reqd: 1 }), "Maruti"),
			panelField(meta("po_no", "Data", { label: "PO No" }), "PO-9"),
			panelField(meta("remarks", "Data", { label: "Remarks" }), ""),
			panelField(meta("tax_id", "Data", { label: "Tax Id" }), "GSTIN1"),
		],
		tables: [table],
		layout: [
			sec("", "main"),
			fld("customer"),
			sec("Address", "address"),
			fld("tax_id"),
			sec("Items", "items_sec"),
			fld("items", "Table"),
			sec("More", "more"),
			fld("po_no"),
			fld("remarks"),
		],
		applying: false,
		...over,
	};
}
const draw = (m) =>
	mount(DraftReviewPanel, { props: { model: m, surface: "phone" }, slots: { edit: "<i/>" } });

describe("Review panel sections", () => {
	// Break: headings missing or out of the DocType's order, or a table far from its section.
	it("draws section headings in the DocType order, each with its own fields", () => {
		const w = draw(model());
		expect(w.findAll(".rp-sec-title").map((h) => h.text())).toEqual([
			"Address",
			"Items",
			"More",
		]);
		const secs = w.findAll(".rp-sec");
		expect(secs[0].text()).toContain("Customer");
		expect(secs[1].text()).toContain("Tax Id");
		expect(secs[2].find("table").exists()).toBe(true);
		expect(secs[3].text()).toContain("PO No");
	});

	// Break: an optional field the draft holds is folded away; an empty optional one is drawn.
	it("shows optional fields that hold a value and hides empty optional ones", () => {
		const w = draw(model());
		expect(w.text()).toContain("PO No");
		expect(w.text()).toContain("PO-9");
		expect(w.text()).not.toContain("Remarks");
	});

	// Break: an empty required field disappears with the empty optionals instead of showing red.
	it("keeps an empty required field, marked", () => {
		const m = model();
		m.fields[0] = panelField(meta("customer", "Data", { label: "Customer", reqd: 1 }), "");
		const w = draw(m);
		expect(w.find(".rp-box-missing").exists()).toBe(true);
	});

	// Break: a field the layout does not name (rule-added) is dropped from view.
	it("puts a field missing from the layout in a last section without a heading", () => {
		const m = model();
		m.fields.push(panelField(meta("extra", "Data", { label: "Extra" }), "x"));
		const w = draw(m);
		const secs = w.findAll(".rp-sec");
		expect(secs[secs.length - 1].text()).toContain("Extra");
		expect(secs[secs.length - 1].find(".rp-sec-title").exists()).toBe(false);
	});

	// Break: an older server sends no layout and the panel shows nothing.
	it("without a layout draws one section of all the fields and the table", () => {
		const m = model();
		delete m.layout;
		const w = draw(m);
		expect(w.findAll(".rp-sec")).toHaveLength(1);
		expect(w.findAll(".rp-fld")).toHaveLength(3);
		expect(w.find("table").exists()).toBe(true);
	});
});

describe("money in the Review item table", () => {
	// Break: a money column shows a bare number, or the Float column gets a symbol.
	it("writes a Currency cell as Rs 4,72,780.00 and right-aligns it, leaving a Float as it was", () => {
		const w = draw(model());
		const tds = w.findAll("tbody tr:first-child td");
		expect(tds[2].text()).toBe("₹ 4,72,780.00");
		expect(tds[2].classes()).toContain("rp-right");
		expect(tds[3].text()).toBe("2");
	});

	// Break: a row whose own currency field says USD is written in rupees.
	it("uses the row's own currency when the column names one", () => {
		const m = model();
		m.tables[0].columns[1].options = "currency";
		m.tables[0].rows[0].currency = "USD";
		const w = draw(m);
		expect(w.find("tbody tr:first-child td:nth-child(3)").text()).toBe("$ 472,780.00");
	});
});

describe("money in Edit", () => {
	const mountInput = (props) =>
		mount(DraftMoneyInput, {
			props: { modelValue: 472780.5, currency: "INR", plain: true, ...props },
		});

	// Break: the input shows 472780.5 at rest, or the formatted text while typing.
	it("shows the grouped value at rest and the plain number while editing", async () => {
		const w = mountInput();
		const input = w.find("input");
		expect(input.element.value).toBe("₹ 4,72,780.50");
		await input.trigger("focus");
		expect(input.element.value).toBe("472780.5");
		expect(w.find("input").classes()).toContain("jv-money");
	});

	// Break: the model keeps "₹ 4,72,780.50" and the save sends NaN.
	it("hands the model a plain number after a blur", async () => {
		const w = mountInput({ modelValue: "" });
		const input = w.find("input");
		await input.trigger("focus");
		await input.setValue("4,72,780.5");
		await input.trigger("blur");
		expect(w.emitted("update:modelValue").pop()).toEqual(["472780.5"]);
	});

	it("parses grouped text back to a number string and leaves other text alone", () => {
		expect(parseMoney("₹ 4,72,780.50")).toBe("472780.5");
		expect(parseMoney("")).toBe("");
		expect(parseMoney("abc")).toBe("abc");
	});
});
