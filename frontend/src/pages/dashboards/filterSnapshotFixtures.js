// Shared fixtures for the filter-snapshot specs (canvas, builder page, saved view).
export const COMPANY = {
	fieldname: "company",
	label: "Company",
	fieldtype: "Link",
	options: "Company",
	default: "$user_default",
	reqd: 1,
};
export const ITEM = {
	fieldname: "item",
	label: "Item",
	fieldtype: "Link",
	options: "Item",
	default: "",
	reqd: 0,
};

// Source specs by name: which filter each one binds.
export const SOURCES = {
	by_company: { doctype: "Sales Invoice", filters: [["company", "=", { $filter: "company" }]] },
	by_item: { doctype: "Item", filters: [["name", "=", { $filter: "item" }]] },
	plain: { doctype: "ToDo" },
};

export function dashboardHtml(defs = [COMPANY]) {
	const sources = Object.entries(SOURCES).map(([source_name, spec]) => ({
		source_name,
		tool: "get_list",
		spec,
	}));
	return (
		`<script type="application/json" id="jarvis-sources">${JSON.stringify({
			sources,
		})}</script>` +
		`<script type="application/json" id="jarvis-filters">${JSON.stringify({
			filters: defs,
		})}</script>`
	);
}

// The frame asks for one source's data.
export const askFor = (name) => ({
	type: "data",
	id: "i-" + name,
	name,
	tool: "get_list",
	spec: SOURCES[name],
});

// Deliver a validated frame message (source = the iframe's own window, jarvis:1).
export function sendFrameMessage(wrapper, data) {
	const fw = wrapper.find("iframe").element.contentWindow;
	const ev = new MessageEvent("message", { data: { jarvis: 1, ...data } });
	Object.defineProperty(ev, "source", { value: fw });
	window.dispatchEvent(ev);
}

// resolveFilterDefaults stand-in whose replies the test settles by hand.
export function manualResolver() {
	const calls = [];
	const fn = (defs) => new Promise((res, rej) => calls.push({ defs, res, rej }));
	return { calls, fn };
}
