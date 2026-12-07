import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

const fw = vi.hoisted(() => ({ setAccess: vi.fn(), searchShareTargets: vi.fn() }));
vi.mock("@/api/agentsFramework", () => fw);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import AgentAccessDialog from "./AgentAccessDialog.vue";

const agent = (extra = {}) => ({
	name: "a1",
	visibility: "Private",
	access: [],
	...extra,
});

beforeEach(() => {
	fw.setAccess.mockReset();
	fw.searchShareTargets.mockReset();
	fw.searchShareTargets.mockResolvedValue([
		{ type: "User", principal: "bob@x.io", label: "Bob" },
		{ type: "Role", principal: "Sales Manager", label: "Sales Manager" },
	]);
});

describe("AgentAccessDialog", () => {
	it("has one search box and one list for people and roles, labelled by type", async () => {
		const w = mount(AgentAccessDialog, { props: { modelValue: true, agent: agent() } });
		await flushPromises();
		expect(w.findAll("input.fc")).toHaveLength(1);
		expect(fw.searchShareTargets).toHaveBeenCalledWith("");
		const rows = w.findAll("[data-pick]");
		expect(rows[0].text()).toContain("Bob");
		expect(rows[0].text()).toContain("bob@x.io");
		expect(rows[0].text()).toContain("Person");
		expect(rows[1].text()).toContain("Sales Manager");
		expect(rows[1].text()).toContain("Role");
	});

	it("typing searches with the typed text after the debounce, and the list follows", async () => {
		vi.useFakeTimers();
		const w = mount(AgentAccessDialog, { props: { modelValue: true, agent: agent() } });
		await flushPromises();
		fw.searchShareTargets.mockClear();
		fw.searchShareTargets.mockResolvedValue([
			{ type: "Role", principal: "F0 Accounts", label: "F0 Accounts" },
		]);
		const input = w.find("input.fc");
		for (const text of ["a", "ac", "acct"]) {
			await input.setValue(text);
			await vi.advanceTimersByTimeAsync(50);
		}
		expect(fw.searchShareTargets).not.toHaveBeenCalled();
		await vi.advanceTimersByTimeAsync(300);
		expect(fw.searchShareTargets.mock.calls.map((c) => c[0])).toEqual(["acct"]);
		expect(input.element.value).toBe("acct");
		expect(w.findAll("[data-pick]").map((r) => r.attributes("data-pick"))).toEqual([
			"Role:F0 Accounts",
		]);
		w.unmount();
		vi.useRealTimers();
	});

	it("says nothing at once when the first page is empty, and 'No one matches' only after typing", async () => {
		vi.useFakeTimers();
		fw.searchShareTargets.mockResolvedValue([]);
		const w = mount(AgentAccessDialog, { props: { modelValue: true, agent: agent() } });
		await flushPromises();
		expect(w.text()).not.toContain("No one matches");
		await w.find("input.fc").setValue("zzz");
		await vi.advanceTimersByTimeAsync(300);
		expect(w.text()).toContain("No one matches");
		w.unmount();
		vi.useRealTimers();
	});

	it("does not say 'No one matches' after the last match is picked", async () => {
		fw.searchShareTargets.mockResolvedValue([
			{ type: "User", principal: "bob@x.io", label: "Bob" },
		]);
		const w = mount(AgentAccessDialog, { props: { modelValue: true, agent: agent() } });
		await flushPromises();
		await w.find("[data-pick='User:bob@x.io']").trigger("click");
		await flushPromises();
		expect(w.text()).not.toContain("No one matches");
	});

	it("Enter in the search box adds the first match", async () => {
		const w = mount(AgentAccessDialog, { props: { modelValue: true, agent: agent() } });
		await flushPromises();
		await w.find("input.fc").trigger("keydown", { key: "Enter" });
		expect(w.find("[data-chip='User:bob@x.io']").exists()).toBe(true);
	});

	it("adds a person and a role, then saves with visibility Shared", async () => {
		fw.setAccess.mockResolvedValue(agent({ visibility: "Shared" }));
		const w = mount(AgentAccessDialog, { props: { modelValue: true, agent: agent() } });
		await flushPromises();
		await w.find("[data-pick='User:bob@x.io']").trigger("click");
		await w.find("[data-pick='Role:Sales Manager']").trigger("click");
		await w.find("[data-label='Save']").trigger("click");
		await flushPromises();
		expect(fw.setAccess).toHaveBeenCalledWith("a1", "Shared", [
			{ type: "User", principal: "bob@x.io" },
			{ type: "Role", principal: "Sales Manager" },
		]);
		expect(w.emitted("saved")).toBeTruthy();
	});

	it("saves Private when nobody is listed", async () => {
		fw.setAccess.mockResolvedValue(agent());
		const w = mount(AgentAccessDialog, {
			props: {
				modelValue: true,
				agent: agent({
					visibility: "Shared",
					access: [{ type: "User", principal: "bob@x.io" }],
				}),
			},
		});
		await flushPromises();
		await w.find("[data-remove='User:bob@x.io']").trigger("click");
		await w.find("[data-label='Save']").trigger("click");
		await flushPromises();
		expect(fw.setAccess).toHaveBeenCalledWith("a1", "Private", []);
	});

	it("shows a picked person as a name with the email beside it, and hides Nobody yet", async () => {
		const w = mount(AgentAccessDialog, { props: { modelValue: true, agent: agent() } });
		await flushPromises();
		expect(w.text()).toContain("Nobody yet");
		await w.find("[data-pick='User:bob@x.io']").trigger("click");
		expect(w.text()).not.toContain("Nobody yet");
		const chip = w.find("[data-chip='User:bob@x.io']");
		expect(chip.find("[data-chip-name]").text()).toBe("Bob");
		expect(chip.find("[data-chip-email]").text()).toBe("bob@x.io");
	});

	it("names a person who was already shared with", async () => {
		fw.searchShareTargets.mockImplementation(async (txt) =>
			txt === "bob@x.io" ? [{ type: "User", principal: "bob@x.io", label: "Bob" }] : []
		);
		const w = mount(AgentAccessDialog, {
			props: {
				modelValue: true,
				agent: agent({ access: [{ type: "User", principal: "bob@x.io" }] }),
			},
		});
		await flushPromises();
		expect(w.find("[data-chip='User:bob@x.io'] [data-chip-name]").text()).toBe("Bob");
	});

	it("a role chip shows the role name only", async () => {
		const w = mount(AgentAccessDialog, {
			props: {
				modelValue: true,
				agent: agent({ access: [{ type: "Role", principal: "Sales Manager" }] }),
			},
		});
		await flushPromises();
		const chip = w.find("[data-chip='Role:Sales Manager']");
		expect(chip.find("[data-chip-name]").text()).toBe("Sales Manager");
		expect(chip.find("[data-chip-email]").exists()).toBe(false);
	});
});
