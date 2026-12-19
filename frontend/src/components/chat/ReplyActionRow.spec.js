import { describe, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import path from "node:path";
import { mount } from "@vue/test-utils";
import ReplyActionRow from "@/components/chat/ReplyActionRow.vue";

vi.mock("frappe-ui", () => ({
	Button: {
		inheritAttrs: false,
		// Like the real Button: aria-label comes from the label prop (see ReplyActionRow.realButton.spec.js).
		props: ["variant", "disabled", "label"],
		template:
			'<button v-bind="$attrs" :aria-label="label" :disabled="disabled"><slot name="icon" /></button>',
	},
	Tooltip: { props: ["text"], template: "<span><slot /></span>" },
}));

const base = { canRead: true, canShare: true, canRetry: true, time: "Just now", timeFull: "Wed" };
const acts = (w) => w.findAll("[data-act]").map((b) => b.attributes("data-act"));
const css = (rel) => readFileSync(path.resolve(__dirname, rel), "utf8");

describe("ReplyActionRow", () => {
	// Break: icons reordered or a label added; the owner's order is Copy, Read aloud, Good, Bad, Share, Retry, time.
	it("orders Copy, Read aloud, Good, Bad, Share, Retry, then the time, each with an aria-label and no text", () => {
		const w = mount(ReplyActionRow, { props: base });
		expect(acts(w)).toEqual(["copy", "read", "good", "bad", "share", "retry"]);
		expect(w.findAll("[data-act]").map((b) => b.attributes("aria-label"))).toEqual([
			"Copy",
			"Read aloud",
			"Good reply",
			"Bad reply",
			"Share this chat",
			"Retry",
		]);
		w.findAll("[data-act]").forEach((b) => expect(b.text()).toBe(""));
		const last = w.element.lastElementChild;
		expect(last.className).toContain("jv-msgtime");
		expect(last.textContent).toBe("Just now");
		expect(last.getAttribute("title")).toBe("Wed");
	});

	// Break: an older reply offers Retry (it would re-send an old turn).
	it("shows Retry only when canRetry is set", () => {
		expect(acts(mount(ReplyActionRow, { props: { ...base, canRetry: false } }))).not.toContain(
			"retry"
		);
	});

	// Break: Share shows where the chat cannot be shared (agent chat, file box).
	it("hides Share and Read aloud when they are unavailable", () => {
		const a = acts(
			mount(ReplyActionRow, { props: { ...base, canShare: false, canRead: false } })
		);
		expect(a).toEqual(["copy", "good", "bad", "retry"]);
	});

	// Break: the stored choice is not drawn after a reload, or both thumbs look chosen.
	it("marks exactly the stored thumb as chosen", () => {
		const w = mount(ReplyActionRow, { props: { ...base, reaction: "bad" } });
		expect(w.get('[data-act="bad"]').attributes("aria-pressed")).toBe("true");
		expect(w.get('[data-act="good"]').attributes("aria-pressed")).toBe("false");
		expect(w.get('[data-act="bad"] svg').attributes("fill")).toBe("currentColor");
		expect(w.get('[data-act="good"] svg').attributes("fill")).toBe("none");
	});

	// Break: a tap emits the wrong value, so the parent stores the wrong choice.
	it("emits the tapped action", async () => {
		const w = mount(ReplyActionRow, { props: base });
		await w.get('[data-act="good"]').trigger("click");
		await w.get('[data-act="bad"]').trigger("click");
		await w.get('[data-act="share"]').trigger("click");
		await w.get('[data-act="retry"]').trigger("click");
		expect(w.emitted("react")).toEqual([["good"], ["bad"]]);
		expect(w.emitted("share")).toHaveLength(1);
		expect(w.emitted("retry")).toHaveLength(1);
	});

	// Break: a streaming reply offers actions on half a reply.
	it("shows only the time while the reply is not final", () => {
		const w = mount(ReplyActionRow, { props: { ...base, final: false } });
		expect(acts(w)).toEqual([]);
		expect(w.text()).toContain("Just now");
	});
});

describe("thread rows: last reply vs older replies", () => {
	const chat = css("../../views/ChatView.vue");
	// Break: the last reply's row is hover-only or overlays the next element again.
	it("the last reply's row is in flow and always on; older ones keep the hover overlay", () => {
		expect(chat).toMatch(
			/\.jv-metabar--last \{\s*position: static;[^}]*pointer-events: auto;/
		);
		// 12px between the last line of the reply and its always-on row (owner, 12-16).
		expect(chat).toMatch(/\.jv-metabar--last \{\s*position: static;\s*margin-top: 12px;/);
		expect(chat).toMatch(/\.jv-metabar--last \.jv-msgbar \{\s*opacity: 1 !important;/);
		expect(chat).toMatch(/\.jv-metabar \{\s*position: absolute;[^}]*pointer-events: none;/);
		expect(chat).toMatch(
			/\.jv-amsg:hover \.jv-metabar,\s*\.jv-amsg:focus-within \.jv-metabar \{\s*pointer-events: auto;/
		);
		expect(chat).toMatch(/:class="\{ 'jv-metabar--last': m === _lastAssistant \}"/);
	});
	// Break: Retry shows on older replies.
	it("only the last assistant reply gets Retry", () => {
		expect(chat).toContain(':can-retry="m === _lastAssistant"');
	});
	// Break: the thumbs choice is lost on reload (not read from the row, or not stored).
	it("a reply's choice is read from its row and stored through the endpoint", () => {
		expect(chat).toContain('String(m.reaction || "").toLowerCase()');
		expect(chat).toContain('api.setReplyReaction(m.name, next || "clear")');
	});
});
