// w71: a NEW agent's name on the builder card is a suggestion the person can change before
// Confirm. Desktop and phone cards both show an editable field and send only the name.
import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

vi.mock("frappe-ui", () => ({
	Badge: { props: ["label"], template: "<span class='badge'>{{ label }}<slot /></span>" },
	Button: {
		props: ["label", "disabled", "loading"],
		emits: ["click"],
		template:
			"<button class='btn' :disabled='disabled' @click=\"$emit('click')\">{{ label }}</button>",
	},
	Checkbox: { template: "<input type='checkbox' />" },
	ErrorMessage: { props: ["message"], template: "<p class='err'>{{ message }}</p>" },
	FormControl: {
		props: ["modelValue", "label", "disabled"],
		emits: ["update:modelValue"],
		template:
			"<input class='fc' :value='modelValue' @input=\"$emit('update:modelValue', $event.target.value)\" />",
	},
}));

const rename = vi.fn();
vi.mock("@/api/agentsFramework", () => ({ renameAgentCard: (a) => rename(a) }));
const phoneRename = vi.fn();
vi.mock("../../../pwa/src/api.js", () => ({
	renameAgentCard: (t, n) => phoneRename(t, n),
}));

import Card from "./PendingCard.vue";
import PwaCard from "../../../pwa/src/components/PendingCard.vue";

const card = (over = {}) => ({
	kind: "agent",
	action: "create",
	agent: "",
	name: "Monday Quote Chaser",
	name_suggested: true,
	current_name: "",
	shared_with: 0,
	enabled: true,
	model: "Workspace default",
	memory: true,
	tools: { changed: true, count: 1, read: ["get_list"], write: [] },
	connector_actions: { changed: false, count: 0, items: [] },
	skills: { changed: false, count: 0, items: [] },
	instructions: { changed: true, text: "Follow up on quotes." },
	apps: { changed: false, count: 0, items: [] },
	avatar: { changed: false, color: "", shape: "circle" },
	...over,
});

beforeEach(() => {
	rename.mockReset();
	phoneRename.mockReset();
});

describe.each([
	["desktop", Card, rename],
	["phone", PwaCard, phoneRename],
])("%s agent card name", (_label, Component, spy) => {
	it("shows the suggested name in an editable field", () => {
		const w = mount(Component, { props: { card: card(), itemId: "PA-1" } });
		expect(w.find("[data-agent-name] .fc").element.value).toBe("Monday Quote Chaser");
	});

	it("sends only the name and shows the confirmed one", async () => {
		spy.mockResolvedValue({ name: "Quote Nudger", data: { name: "Quote Nudger" } });
		const w = mount(Component, { props: { card: card(), itemId: "PA-1" } });
		await w.find("[data-agent-name] .fc").setValue("Quote Nudger");
		await w.find("[data-agent-name] .btn").trigger("click");
		await flushPromises();
		if (spy === rename)
			expect(spy).toHaveBeenCalledWith({ token: "PA-1", name: "Quote Nudger" });
		else expect(spy).toHaveBeenCalledWith("PA-1", "Quote Nudger");
		expect(w.find(".jv-pcard-head, .jv-pc-head").text()).toContain("Quote Nudger");
	});

	it("shows the server's plain sentence for a bad name and keeps the old head", async () => {
		spy.mockRejectedValue({
			messages: ["You already have an agent called Taken."],
			message: "x",
		});
		const w = mount(Component, { props: { card: card(), itemId: "PA-1" } });
		await w.find("[data-agent-name] .fc").setValue("Taken");
		await w.find("[data-agent-name] .btn").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("Taken");
		expect(w.find(".jv-pcard-head, .jv-pc-head").text()).toContain("Monday Quote Chaser");
	});

	it("has no field for an update, a card without the flag, or a card without its token", () => {
		for (const [c, id] of [
			[card({ action: "update", agent: "a1", current_name: "Old" }), "PA-1"],
			[card({ name_suggested: false }), "PA-1"],
			[card(), ""],
		]) {
			expect(
				mount(Component, { props: { card: c, itemId: id } })
					.find("[data-agent-name]")
					.exists(),
			).toBe(false);
		}
	});
});
