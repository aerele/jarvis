import { describe, it, expect, vi } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

// The REAL frappe-ui Autocomplete (the shared stub cannot type): typing in its search
// box must reach searchShareTargets, debounced, with the typed text.
const fw = vi.hoisted(() => ({ setAccess: vi.fn(), searchShareTargets: vi.fn() }));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("frappe-ui", async () => {
	const stubs = (await import("./frappeUiStubs.js")).stubs;
	const Autocomplete = (
		await import("../../../../node_modules/frappe-ui/src/components/Autocomplete/Autocomplete.vue")
	).default;
	return { ...stubs, Autocomplete };
});

import AgentAccessDialog from "./AgentAccessDialog.vue";

describe("AgentAccessDialog picker", () => {
	it("searches with the typed text, once, after the debounce", async () => {
		vi.useFakeTimers();
		fw.searchShareTargets.mockResolvedValue([{ type: "User", principal: "bob@x.io", label: "Bob" }]);
		const w = mount(AgentAccessDialog, {
			attachTo: document.body,
			props: { modelValue: true, agent: { name: "a1", access: [] } },
		});
		await flushPromises();
		await w.find("button.flex.h-7").trigger("click");
		await flushPromises();
		const input = document.body.querySelector("input[placeholder=Search]");
		for (const text of ["b", "bo", "bob"]) {
			input.value = text;
			input.dispatchEvent(new Event("input", { bubbles: true }));
			await vi.advanceTimersByTimeAsync(50);
		}
		expect(fw.searchShareTargets.mock.calls.map((c) => c[0])).toEqual([""]);
		await vi.advanceTimersByTimeAsync(300);
		expect(fw.searchShareTargets.mock.calls.map((c) => c[0])).toEqual(["", "bob"]);
		w.unmount();
		vi.useRealTimers();
	});
});
