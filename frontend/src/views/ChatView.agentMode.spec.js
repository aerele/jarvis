import fs from "node:fs";
import { describe, expect, it } from "vitest";
import { atItems, sectionAt } from "../lib/mentionMenu";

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
			/const agentMode = computed\(\(\) => isAgentThreadOn\(currentId\.value \|\| route\.params\.id\)\)/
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

	it("puts the agents' faces in the middle of the header, in place of the title, and the panel button among the actions", () => {
		const center = template.indexOf('<slot name="agent-center" />');
		const actions = template.indexOf('<slot name="agent-actions" />');
		expect(center).toBeGreaterThan(template.indexOf("<header"));
		expect(center).toBeLessThan(template.indexOf("</header>"));
		expect(template).toMatch(
			/v-if="\$slots\['agent-center'\]"[\s\S]*transform: translate\(-50%, -50%\)/
		);
		// the title shows only when no faces take its place
		expect(template.indexOf("v-else", center)).toBeLessThan(
			template.indexOf("{{ headerTitle }}")
		);
		expect(actions).toBeGreaterThan(center);
		expect(actions).toBeLessThan(template.indexOf("</header>"));
	});

	it("words the composer placeholder 'Ask <agent>…' in an agent thread, after the special states", () => {
		const at = source.indexOf("const composerPlaceholder = computed(");
		const body = source.slice(at, source.indexOf("function onCreateMacro"));
		expect(body).toContain("`Ask ${agentThread.agentName}…`");
		expect(body).toMatch(/agentMode\.value && agentThread\.agentName/);
		// locked, booting, compacting and trigger building keep priority
		const msg = body.indexOf("`Ask ${agentThread.agentName}…`");
		for (const early of [
			"agentLocked.value",
			"booting.value",
			"compacting.value",
			"triggerMode.value",
		]) {
			expect(body.indexOf(early)).toBeLessThan(msg);
		}
		// a normal chat keeps the brand placeholder
		expect(body).toContain("`Ask ${brand.agentName}");
	});

	it("starts the agent warm-up when an EMPTY agent thread opens (else the agent loader never shows)", () => {
		const at = source.indexOf("syncAgentThread(id, d?.conversation);");
		const after = source.slice(at, at + 700);
		expect(after).toMatch(
			/if \(!_sameConv && d\?\.conversation\?\.agent_thread && !\(d\?\.messages \|\| \[\]\)\.length\)/
		);
		expect(after).toContain("warmup.begin(id)");
		expect(after).toMatch(/route\.query\.warmpreview === "1"\) warmup\.preview\(id\)/);
		expect(template).toMatch(/<AgentChatLoader\s+v-if="warmupLoader && agentMode"/);
		// An agent thread is titled (the agent's name), so showWelcome is false for it and
		// its empty state renders in the thread column: the loader must sit there too.
		expect(template).toMatch(
			/<AgentChatLoader\s+v-if="agentMode && warmupLoader && !visibleMessages\.length"[\s\S]*?<AgentGreeting\s+v-else-if=/
		);
	});

	it("lists the agent's teammates first on '@' in an agent thread only", () => {
		const rows = atItems(
			[
				{ name: "Stock", good_at: "Stock and plans. More." },
				{ name: "Sales", good_at: "" },
			],
			[{ value: "stan@x.com" }],
			"st"
		);
		// a pick inserts "@" + value, so the value is the agent's name
		expect(rows.map((r) => r.value)).toEqual(["Stock", "stan@x.com"]);
		expect([0, 1].map((i) => sectionAt(rows, i))).toEqual(["Agents", "Users"]);
		expect(sectionAt(atItems([], [{ value: "stan@x.com" }], "st"), 0)).toBe("");
		expect(source).toContain('teammatesOf(agentMode.value ? agentThread.agentRow : "")');
		expect(source).toContain('const token = mention.value.type + item.value + " ";');
	});

	it("hides Share chat in agent mode", () => {
		const at = source.indexOf("const canShareChat = computed");
		expect(source.slice(at, at + 120)).toMatch(/\(\) =>\s+!agentMode\.value/);
		const menu = source.slice(
			at,
			source.indexOf("\n});", source.indexOf("const moreMenuOptions = computed"))
		);
		expect(menu).toMatch(/label: __\("Share…"\),[\s\S]*?condition: \(\) => canShare/);
	});

	it("shows the picker in every agent thread, with the agent's own model as the default", () => {
		const at = template.indexOf("<ModelEffortPicker");
		const tag = template.slice(at, template.indexOf("/>", at));
		expect(tag).not.toContain("v-if");
		expect(tag).toContain(':default-model="pickerDefaultModel"');
		expect(tag).toContain(':default-thinking="pickerDefaultThinking"');
		const def = source.slice(source.indexOf("const pickerDefaultModel = computed"));
		expect(def.slice(0, 250)).toMatch(/agentMode\.value \? agentThread\.modelRef : ""/);
	});

	it("syncs the shared state where it stores the loaded agent name, and clears it on leaving", () => {
		expect(source).toMatch(/syncAgentThread\(id, d\?\.conversation\)/);
		expect(source.match(/clearAgentThread\(\)/g).length).toBeGreaterThanOrEqual(2);
	});

	it("marks the agent unavailable on a refused send", () => {
		const at = source.indexOf("const _agentGone = refusalLocksThread(r.reason);");
		expect(at).toBeGreaterThan(0);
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
		expect(template).toMatch(/\|\|\s+agentLocked/);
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

	it("A1: an empty agent thread shows the agent's greeting, never the generic welcome", () => {
		const branch = template.indexOf('v-else-if="showWelcome && agentMode"');
		expect(branch).toBeGreaterThan(0);
		// before the holiday stage and the normal welcome, so neither can win in agent mode
		expect(branch).toBeLessThan(template.indexOf('v-else-if="showWelcome && stageOn"'));
		expect(branch).toBeLessThan(
			template.indexOf('<div v-else-if="showWelcome" class="jv-welcome-scroll">')
		);
		// the titled-but-empty thread (an agent thread is titled with the agent's name) too,
		// and only once the conversation has loaded
		expect(template).toMatch(
			/v-else-if="\s*agentMode &&\s*hasCurrentMessageSnapshot &&\s*!visibleMessages\.length &&\s*!warmupPending\s*"/
		);
		expect(template.match(/<AgentGreeting/g)).toHaveLength(2);
		expect(template.match(/@pick="fillInput"/g)).toHaveLength(2);
	});

	it("A2: the greeting takes its facts from the shared agent state, and calls no backend", () => {
		expect(template).toContain(':job="agentThread.job"');
		expect(template).toContain(':avatar="agentThread.avatar"');
		const greeting = fs.readFileSync("src/components/chat/AgentGreeting.vue", "utf8");
		expect(greeting).not.toMatch(/api\/|call\(|fetch\(/);
	});

	it("A3: the panel's New routine fills the composer of an agent thread and never sends", () => {
		const at = source.indexOf("watch(agentComposerFill");
		expect(at).toBeGreaterThan(0);
		const block = source.slice(at, at + 200);
		expect(block).toContain("agentMode.value");
		expect(block).toContain("fillInput(v.text)");
		expect(block).not.toContain("send(");
	});

	it("A4: the prefill watcher stays: the skills Review tab still uses it", () => {
		expect(source).toContain("takeChatPrefill()");
		const review = fs.readFileSync("src/pages/skills/ReviewTab.vue", "utf8");
		expect(review).toContain("setChatPrefill");
	});

	it("A5: the SFC compiles, and has ONE root element (the Agents theme relies on class and style fallthrough)", async () => {
		const { parse, compileTemplate } = await import("@vue/compiler-sfc");
		const { descriptor, errors } = parse(source, { filename: "ChatView.vue" });
		expect(errors).toEqual([]);
		const compiled = compileTemplate({
			source: descriptor.template.content,
			filename: "ChatView.vue",
			id: "chatview",
		});
		expect(compiled.errors).toEqual([]);
		const roots = descriptor.template.ast.children.filter((n) => n.type === 1);
		expect(roots).toHaveLength(1);
		expect(roots[0].tag).toBe("div");
	});

	// Owner 2026-12-01: the agent's own avatar stands where the Jarvis mark stands.
	describe("the agent's avatar beside the answers", () => {
		it("shows it in agent mode and the Jarvis mark otherwise, beside each answer", () => {
			const at = template.indexOf("<template #avatar>");
			const slot = template.slice(at, template.indexOf("</template>", at));
			// C-20: the avatar is the loader row's only (24px, always thinking); a finished reply has none.
			expect(slot).toMatch(/<AgentAvatar\s+v-if="agentMode"\s+size="sm"/);
			expect(slot).toContain(':avatar="agentThread.avatar || {}"');
			expect(slot).toContain(':thinking="true"');
			expect(slot).toMatch(/<HolidayMark v-else :size="24"/);
		});

		it("shows it on the in-flight row too, queued or running", () => {
			// the placeholder is a thread row: same avatar slot, a queued turn shows the same loader row, no queue position
			expect(template).toMatch(/<AgentAvatar\s+v-if="agentMode"\s+size="sm"/);
			expect(source).not.toContain("streaming: !queuedTurn.value");
		});

		it("starts replies at the column's left edge (no avatar column) for agent threads", () => {
			expect(source).toMatch(/\.jv-thread-inner \{\s*--jv-reply-indent: 0px;/);
			expect(source).not.toMatch(/\.jv-thread-agent \{\s*--jv-reply-indent/);
		});
	});
});
