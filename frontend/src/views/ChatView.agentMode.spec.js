import fs from "node:fs";
import { describe, expect, it } from "vitest";

// Agent mode of ChatView: the chat is the one thread of an agent. ChatView is too large to
// mount here, so this reads the real SFC and pins each guarded edit (as ChatView.userAgent
// and ChatView.unavailable do). The browser check covers the mounted view.
const source = fs.readFileSync("src/views/ChatView.vue", "utf8");
const template = source.slice(0, source.indexOf("</template>\n\n<script setup>"));
const boot = source.slice(source.indexOf("const prefill = takeChatPrefill();"));

describe("ChatView agent mode", () => {
	it("reads the agent state from the shared module, not its own copy", () => {
		expect(source).toMatch(/from "@\/lib\/agentThread"/);
		expect(source).toMatch(
			/const agentMode = computed\(\(\) => isAgentThreadOn\(currentId\.value\)\)/
		);
	});

	it("offers two slots to the Agents frame: the strip under the header and the panel column", () => {
		const headerEnd = template.indexOf("</header>");
		const strip = template.indexOf('<slot name="agent-strip" />');
		expect(strip).toBeGreaterThan(headerEnd);
		const mainEnd = template.indexOf("</main>");
		const panel = template.indexOf('<slot name="agent-panel" />');
		expect(panel).toBeGreaterThan(mainEnd);
		// the panel is a sibling of <main> inside the flex root, before the proactive toast
		expect(panel).toBeLessThan(template.indexOf("PROACTIVE MESSAGE TOAST"));
	});

	it("titles the page 'Agents / <name>' only in agent mode", () => {
		expect(source).toMatch(/const headerTitle = computed\(/);
		expect(source).toMatch(/"Agents \/ " \+/);
		expect(template).toContain("{{ headerTitle }}");
		expect(template).not.toContain("{{ currentTitle }}</span");
	});

	it("hides Share chat in agent mode", () => {
		const share = template.slice(
			template.indexOf('data-create-item="share"') - 700,
			template.indexOf('data-create-item="share"')
		);
		expect(share).toContain("!agentMode");
	});

	it("hides the per-chat model picker only when the agent has its own model", () => {
		const at = template.indexOf("<ModelEffortPicker");
		expect(template.slice(at, at + 120)).toMatch(
			/v-if="!\(agentMode && agentThread\.modelRef\)"/
		);
	});

	it("syncs the shared state where it stores the loaded agent name, and clears it on leaving", () => {
		expect(source).toMatch(/syncAgentThread\(id, d\?\.conversation\)/);
		expect(source.match(/clearAgentThread\(\)/g).length).toBeGreaterThanOrEqual(2);
	});

	it("marks the agent unavailable on a refused send", () => {
		const at = source.indexOf('const _agentGone = r.reason === "agent_unavailable";');
		expect(source.slice(at, at + 1400)).toContain("markAgentUnavailable()");
	});

	it("U1: the root chat takes a prefill handed over while it is already mounted", () => {
		const at = source.indexOf('name !== "Chat" || id || !prefill?.text || booting.value');
		expect(at).toBeGreaterThan(0);
		const block = source.slice(at - 300, at + 700);
		expect(block).toContain("pendingChatPrefill.value");
		expect(block).toContain("takeChatPrefill()");
		expect(block.indexOf("await newChat()")).toBeLessThan(block.indexOf("await send()"));
	});

	it("U7: the business notes nudge stays out of agent threads", () => {
		expect(template).toContain('v-if="bizGreeting.show && !agentMode"');
	});

	it("U8: an agent thread without an agent row is read only", () => {
		expect(source).toContain("agentMode.value && !agentThread.agentRow");
		expect(template).toContain("|| agentLocked");
		expect(source).toContain('"You can no longer use this agent."');
	});

	it("U2: leaving an agent thread mid-turn re-reads it on return until the reply attaches", () => {
		const sel = source.slice(source.indexOf("async function selectConversation(id)"));
		expect(sel.slice(0, 700)).toContain("noteLeftBusy()");
		expect(source).toContain("if (agentMode.value && busy.value) _leftBusy.set(");
		expect(sel).toContain("if (loaded) reattachLeftRun(id)");
		const at = source.indexOf("async function reattachLeftRun(id)");
		const block = source.slice(at, at + 1800);
		expect(block).toContain("loadConversation(id)");
		expect(block).toContain("_lastLoadResumed");
		expect(block).toContain("REATTACH_MAX_MS");
	});

	it("root chat boot drops an agent thread it restored", () => {
		expect(boot).toMatch(/isRootAgentThread\(route\.name, first\)/);
		const at = boot.indexOf("isRootAgentThread(route.name, first)");
		const block = boot.slice(at, at + 1200);
		expect(block).toContain('localStorage.removeItem("jarvis-last-conv")');
		expect(block).toContain("newChat()");
		expect(block).toContain("store.conversations");
	});
});
