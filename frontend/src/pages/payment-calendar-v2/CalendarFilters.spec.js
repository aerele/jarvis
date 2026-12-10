import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { DOMWrapper, flushPromises, mount } from "@vue/test-utils";
import { nextTick, reactive } from "vue";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { listCompanies } from "@/api/paymentCalendarV2";
import CalendarFilters from "./CalendarFilters.vue";

vi.mock("@/api/paymentCalendarV2", () => ({ listCompanies: vi.fn() }));
vi.mock("frappe-ui", async () => ({
	Autocomplete: (
		await import(
			"../../../node_modules/frappe-ui/src/components/Autocomplete/Autocomplete.vue"
		)
	).default,
}));

let wrapper;
let target;

beforeEach(() => {
	listCompanies.mockReset();
	listCompanies.mockResolvedValue(companyPage("Northwind"));
});

afterEach(() => {
	wrapper?.unmount();
	target?.remove();
	vi.useRealTimers();
});

function render(model = {}) {
	target = document.createElement("div");
	document.body.append(target);
	wrapper = mount(CalendarFilters, {
		attachTo: target,
		props: { model: reactive({ company: "", booting: false, ...model }) },
	});
	return wrapper.getComponent({ name: "Autocomplete" });
}

function getSearchInput() {
	const input = document.querySelector('[role="combobox"]');
	expect(input).not.toBeNull();
	return new DOMWrapper(input);
}

async function openBeforeOutsideClick(trigger) {
	await trigger.trigger("click");
	await flushPromises();
	// Reka installs the outside pointer listener in the next task.
	await new Promise((resolve) => setTimeout(resolve, 0));
	return getSearchInput();
}

function companyPage(...names) {
	return { ok: true, data: { rows: names.map((name) => ({ name })), next_cursor: null } };
}

describe("Payment Calendar v2 company picker", () => {
	it("does not read the picker component's $props", () => {
		const file = "./CalendarFilters.vue";
		const source = readFileSync(fileURLToPath(new URL(file, import.meta.url)), "utf8");
		expect(source).not.toContain("$props");
	});

	it("primes on focus and sends typed text to the company endpoint", async () => {
		vi.useFakeTimers();
		listCompanies.mockResolvedValueOnce(companyPage("Contoso"));
		const picker = render();
		const trigger = picker.get("button");
		trigger.element.focus();
		expect(listCompanies.mock.calls).toEqual([[{ txt: "" }]]);
		await trigger.trigger("click");
		await getSearchInput().setValue("North");
		await vi.advanceTimersByTimeAsync(300);
		expect(listCompanies.mock.calls).toEqual([[{ txt: "" }], [{ txt: "North" }]]);
		expect(picker.props("options")).toEqual([{ label: "Northwind", value: "Northwind" }]);
	});

	it("emits the name when a company is picked", async () => {
		const picker = render();
		const trigger = picker.get("button");
		await trigger.trigger("click");
		await flushPromises();
		await new DOMWrapper(document.querySelector('[role="option"]')).trigger("mousedown", {
			button: 0,
		});
		await flushPromises();
		expect(wrapper.emitted("company")).toEqual([["Northwind"]]);
		expect(document.activeElement).toBe(trigger.element);
	});

	it("keeps the active company when an earlier search reply overlaps a poll", async () => {
		vi.useFakeTimers();
		listCompanies.mockImplementation(async () => companyPage("Northwind", "Northwind Peer"));
		let resolvePreviousSearch;
		const picker = render({ company: "Northwind Peer", calendars: {} });
		const model = wrapper.props("model");
		const trigger = picker.get("button");
		await trigger.trigger("click");
		await flushPromises();
		const input = getSearchInput();
		listCompanies.mockReturnValueOnce(
			new Promise((resolve) => {
				resolvePreviousSearch = resolve;
			})
		);
		await input.setValue("Peer");
		await vi.advanceTimersByTimeAsync(300);
		expect(listCompanies).toHaveBeenLastCalledWith({ txt: "Peer" });
		await input.setValue("North");
		await input.trigger("keydown", { key: "ArrowUp" });
		await vi.advanceTimersByTimeAsync(20);
		const activeCompany = () =>
			document.getElementById(input.attributes("aria-activedescendant"))?.textContent.trim();
		expect(activeCompany()).toBe("Northwind");
		const options = picker.props("options");
		const selected = picker.props("modelValue");

		model.overview = { state: "preparing", job: { retry_after_ms: 2000 } };
		model.calendars["2026-11"] = { state: "refreshing" };
		await nextTick();
		expect(activeCompany()).toBe("Northwind");
		expect(picker.props("options")).toBe(options);
		resolvePreviousSearch(companyPage("Northwind Peer"));
		await flushPromises();
		expect(activeCompany()).toBe("Northwind");
		expect(picker.props("options")).toBe(options);
		await vi.advanceTimersByTimeAsync(300);
		expect(listCompanies).toHaveBeenLastCalledWith({ txt: "North" });
		expect(activeCompany()).toBe("Northwind");
		expect(picker.props("options")).toBe(options);
		expect(picker.props("modelValue")).toBe(selected);
		expect(getSearchInput().element).toBe(input.element);

		await input.trigger("keydown", { key: "Enter" });
		await flushPromises();
		expect(wrapper.emitted("company")).toEqual([["Northwind"]]);
		expect(document.activeElement).toBe(trigger.element);
	});

	it("keeps the keyboard highlight when switching back during a calendar poll", async () => {
		vi.useFakeTimers({
			toFake: [
				"setTimeout",
				"clearTimeout",
				"requestAnimationFrame",
				"cancelAnimationFrame",
			],
		});
		listCompanies.mockImplementation(async ({ txt }) =>
			txt === "Peer"
				? companyPage("Northwind Peer")
				: companyPage("Northwind", "Northwind Peer")
		);
		const picker = render({ company: "Northwind", calendars: {} });
		const model = wrapper.props("model");
		const trigger = picker.get("button");
		await trigger.trigger("click");
		await flushPromises();
		const firstSearch = getSearchInput();
		await firstSearch.setValue("Peer");
		await vi.advanceTimersByTimeAsync(300);
		await firstSearch.trigger("keydown", { key: "Enter" });
		await flushPromises();
		expect(wrapper.emitted("company")).toEqual([["Northwind Peer"]]);
		model.company = "Northwind Peer";

		await trigger.trigger("click");
		await flushPromises();
		const input = getSearchInput();
		await input.setValue("North");
		await vi.advanceTimersByTimeAsync(300);
		expect(listCompanies).toHaveBeenLastCalledWith({ txt: "North" });
		expect(picker.props("loading")).toBe(false);
		expect(
			[...document.querySelectorAll('[role="option"]')].map((row) => row.textContent.trim())
		).toEqual(["Northwind", "Northwind Peer"]);

		const activeCompany = () =>
			document.getElementById(input.attributes("aria-activedescendant"))?.textContent.trim();
		// Stop pressing keys as soon as the wanted row appears active.
		await input.trigger("keydown", { key: "ArrowDown" });
		if (activeCompany() !== "Northwind") {
			await vi.advanceTimersByTimeAsync(20);
			await input.trigger("keydown", { key: "ArrowUp" });
			await vi.advanceTimersByTimeAsync(20);
		}
		expect(activeCompany()).toBe("Northwind");
		const options = picker.props("options");
		const selected = picker.props("modelValue");
		const searchCount = listCompanies.mock.calls.length;

		model.overview = { state: "preparing", job: { retry_after_ms: 2000 } };
		model.calendars["2026-11"] = { state: "refreshing" };
		await vi.advanceTimersByTimeAsync(2000);
		expect(picker.props("options")).toBe(options);
		expect(picker.props("modelValue")).toBe(selected);
		expect(getSearchInput().element).toBe(input.element);
		expect(listCompanies).toHaveBeenCalledTimes(searchCount);
		expect(activeCompany()).toBe("Northwind");
		await input.trigger("keydown", { key: "Enter" });
		await flushPromises();
		expect(wrapper.emitted("company")).toEqual([["Northwind Peer"], ["Northwind"]]);
		expect(document.activeElement).toBe(trigger.element);
	});

	it("returns focus to the company trigger when Escape closes the picker", async () => {
		const trigger = render().get("button");
		await trigger.trigger("click");
		await flushPromises();
		const input = getSearchInput();
		expect(document.activeElement).toBe(input.element);

		await input.trigger("keydown", { key: "Escape" });
		await flushPromises();

		expect(input.element.isConnected).toBe(false);
		await vi.waitFor(() => expect(document.activeElement).toBe(trigger.element));
	});

	it("keeps focus on the outside button that closes the picker", async () => {
		const trigger = render({ context: {} }).get("button");
		const outsideButton = wrapper.get(".pcal2-segmented button");
		const input = await openBeforeOutsideClick(trigger);
		expect(document.activeElement).toBe(input.element);

		const pointerDown = outsideButton.trigger("pointerdown");
		outsideButton.element.focus();
		await pointerDown;
		await outsideButton.trigger("click");
		await flushPromises();

		expect(input.element.isConnected).toBe(false);
		expect(document.activeElement).toBe(outsideButton.element);
	});

	it("leaves focus on the body after a click outside on a non-focusable area", async () => {
		const trigger = render().get("button");
		const outsideArea = wrapper.get(".pcal2-field-label");
		const input = await openBeforeOutsideClick(trigger);
		expect(document.activeElement).toBe(input.element);

		const pointerDown = outsideArea.trigger("pointerdown");
		// jsdom does not move focus as part of the default pointer action.
		input.element.blur();
		await pointerDown;
		await outsideArea.trigger("click");
		await flushPromises();

		expect(input.element.isConnected).toBe(false);
		expect(document.activeElement).toBe(document.body);
	});

	it("displays a selected company outside the loaded options", async () => {
		const picker = render({ company: "Contoso" });
		await picker.get("button").trigger("click");
		await flushPromises();
		expect(picker.props("options")).toEqual([{ label: "Northwind", value: "Northwind" }]);
		expect(picker.props("modelValue")).toEqual({ label: "Contoso", value: "Contoso" });
		expect(picker.get("button").text()).toContain("Contoso");
	});

	it("disables the picker during startup", () => {
		const picker = render({ booting: true });
		expect(picker.get("button").element.matches(":disabled")).toBe(true);
	});

	it("shows the error and retries the failed query", async () => {
		vi.useFakeTimers();
		const picker = render();
		await picker.get("button").trigger("click");
		listCompanies.mockResolvedValueOnce({ ok: false, code: "network_error" });
		await getSearchInput().setValue("North");
		await vi.advanceTimersByTimeAsync(300);
		const alert = wrapper.get('[role="alert"]');
		expect(alert.text()).toContain("Could not load the companies. Try again.");
		expect(wrapper.find('[role="status"]').exists()).toBe(false);
		await alert.get("button").trigger("click");
		await flushPromises();
		expect(listCompanies.mock.calls).toEqual([
			[{ txt: "" }],
			[{ txt: "North" }],
			[{ txt: "North" }],
		]);
		expect(wrapper.find('[role="alert"]').exists()).toBe(false);
		expect(picker.props("options")).toEqual([{ label: "Northwind", value: "Northwind" }]);
	});

	it("shows the empty note when the first unfiltered result has no companies", async () => {
		listCompanies.mockResolvedValueOnce(companyPage());
		const picker = render();
		expect(wrapper.find('[role="status"]').exists()).toBe(false);
		await picker.get("button").trigger("click");
		await flushPromises();
		expect(wrapper.get('[role="status"]').text()).toBe("No companies available.");
	});
});
