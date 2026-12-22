import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

/**
 * The Skills page's tab strip and hash. Other users' skills (the former Admin tab) are
 * a view INSIDE Skills: a "Your skills / All users' skills" switch shown only to the
 * people the caps probe calls `analysis` (Jarvis Admin, System Manager). `#admin` still
 * opens that view for them; for anyone else it lands on Skills with the hash cleared.
 */

vi.mock("frappe-ui", () => ({
	Badge: { props: ["label"], template: `<span class="badge">{{ label }}</span>` },
	Button: {
		props: ["label", "variant"],
		emits: ["click"],
		template: `<button class="stub-button" :data-variant="variant" @click="$emit('click')">{{ label }}</button>`,
	},
}));

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
// The route is reactive, as the real one: the page watches its hash.
vi.mock("vue-router", async () => {
	const { reactive } = await import("vue");
	const route = reactive({ name: "SkillsList", hash: "", query: {} });
	return { useRoute: () => route, useRouter: () => router, route };
});

const caps = vi.hoisted(() => ({ getSkillsAreaCaps: vi.fn() }));
vi.mock("@/api/personalise", () => caps);
const shellStore = vi.hoisted(() => ({
	reviewCount: 0,
	skillSharingCount: 0,
	wikiSharingCount: 0,
	refreshReviewCount: () => {},
}));
vi.mock("@/stores/shell", () => ({ useShellStore: () => shellStore }));
vi.mock("wiki-graph-core", () => ({ renderer3dEnabled: () => false }));
vi.mock("@/pages/wiki/KnowledgeGraph.vue", () => ({ default: { template: "<i />" } }));

const tab = vi.hoisted(() => (name) => ({
	default: {
		name,
		props: ["only", "crumb", "canAdmin"],
		template: `<div :class="only ? 'tab-${name}-' + only : 'tab-${name}'" />`,
	},
}));
vi.mock("./SkillsList.vue", () => tab("skills"));
vi.mock("./AnalysisTab.vue", () => tab("analysis"));
vi.mock("./ReviewTab.vue", () => tab("review"));
vi.mock("./PersonaliseTab.vue", () => tab("personalise"));
vi.mock("./WikiTab.vue", () => tab("wiki"));
vi.mock("./AdminTab.vue", () => tab("admin"));

import { route } from "vue-router";
import SkillsPage from "./SkillsPage.vue";

// Every page watches the one shared route, so each is unmounted after its test.
const mounted = [];
function mountPage() {
	const w = mount(SkillsPage);
	mounted.push(w);
	return w;
}
async function mountAs(flags, hash = "") {
	route.hash = hash;
	caps.getSkillsAreaCaps.mockResolvedValue(flags);
	const w = mountPage();
	await flushPromises();
	return w;
}
const labels = (w) => w.findAll('[role="tab"]').map((t) => t.text());
const body = (w) =>
	[
		"skills",
		"analysis",
		"review",
		"review-skillpromotions",
		"review-promotions",
		"personalise",
		"wiki",
		"admin",
	].filter((n) => w.find(`.tab-${n}`).exists());

beforeEach(() => {
	vi.clearAllMocks();
	route.hash = "";
	shellStore.skillSharingCount = 0;
	shellStore.wikiSharingCount = 0;
});
afterEach(() => {
	for (const w of mounted.splice(0)) w.unmount();
});

describe("SkillsPage, all users' skills (the former Admin tab)", () => {
	const switchButtons = (w) => w.findAll(".stub-button").map((b) => b.text());
	const press = (w, text) =>
		w
			.findAll(".stub-button")
			.find((b) => b.text() === text)
			.trigger("click");

	it("is no longer a tab of its own", async () => {
		const w = await mountAs({ analysis: true, review: true });
		expect(labels(w)).toEqual(["Skills", "Behavioural learning"]);
	});

	it("is a switch inside Skills, for administrators only", async () => {
		const admin = await mountAs({ analysis: true });
		expect(switchButtons(admin)).toEqual(["Your skills", "All users' skills"]);
		const reviewer = await mountAs({ review: true });
		expect(switchButtons(reviewer)).toEqual(["Your skills", "Skill sharing"]);
	});

	it("is not offered to anyone the probe gives nothing", async () => {
		const w = await mountAs({});
		expect(w.find('[role="tablist"]').exists()).toBe(false);
		expect(switchButtons(w)).toEqual([]);
	});

	it("opens on #admin for an administrator, with Skills highlighted", async () => {
		const w = await mountAs({ analysis: true }, "#admin");
		expect(body(w)).toEqual(["admin"]);
		expect(router.replace).not.toHaveBeenCalled();
		expect(w.find('[role="tab"][aria-selected="true"]').text()).toBe("Skills");
	});

	it("sends a non-administrator on #admin to Skills and clears the hash", async () => {
		const w = await mountAs({ review: true }, "#admin");
		expect(body(w)).toEqual(["skills"]);
		expect(router.replace).toHaveBeenCalledWith({ hash: "", query: {} });
	});

	it("does the same for someone with no tabs at all", async () => {
		const w = await mountAs({}, "#admin");
		expect(body(w)).toEqual(["skills"]);
		expect(router.replace).toHaveBeenCalledWith({ hash: "", query: {} });
	});

	it("does not clear the hash before the probe has answered", async () => {
		let answer;
		caps.getSkillsAreaCaps.mockReturnValue(new Promise((r) => (answer = r)));
		route.hash = "#admin";
		const w = mountPage();
		await flushPromises();
		expect(router.replace).not.toHaveBeenCalled();
		answer({ analysis: true });
		await flushPromises();
		expect(body(w)).toEqual(["admin"]);
	});

	it("the switch moves between the two views and keeps the address in step", async () => {
		const w = await mountAs({ analysis: true });
		await press(w, "All users' skills");
		expect(body(w)).toEqual(["admin"]);
		expect(router.push).toHaveBeenCalledWith({ hash: "#admin", query: {} });
		await press(w, "Your skills");
		expect(router.push).toHaveBeenLastCalledWith({ hash: "", query: {} });
	});

	it("follows back and forward onto and off #admin", async () => {
		const w = await mountAs({ analysis: true });
		route.hash = "#admin";
		await flushPromises();
		expect(body(w)).toEqual(["admin"]);
		route.hash = "";
		await flushPromises();
		expect(body(w)).toEqual(["skills"]);
	});
});

describe("SkillsPage, skill sharing requests live in Skills", () => {
	const press = (w, text) =>
		w
			.findAll(".stub-button")
			.find((b) => b.text() === text)
			.trigger("click");

	it("reviewers and admins see Skill sharing inside Skills", async () => {
		const reviewer = await mountAs({ review: true });
		expect(reviewer.findAll(".stub-button").map((b) => b.text())).toEqual([
			"Your skills",
			"Skill sharing",
		]);
		const admin = await mountAs({ analysis: true, review: true });
		expect(admin.findAll(".stub-button").map((b) => b.text())).toEqual([
			"Your skills",
			"All users' skills",
			"Skill sharing",
		]);
	});

	it("shows the pending count on the Skill sharing and Wiki sharing tabs", async () => {
		shellStore.skillSharingCount = 3;
		shellStore.wikiSharingCount = 2;
		const skills = await mountAs({ review: true });
		expect(skills.findAll(".stub-button").map((b) => b.text())).toContain("Skill sharing · 3");
		const wiki = await mountAs({ review: true, personalise: true }, "#wiki");
		expect(wiki.findAll(".stub-button").map((b) => b.text())).toContain("Wiki sharing · 2");
	});

	it("opens on #skill-requests inside Skills and highlights Skills", async () => {
		const w = await mountAs({ review: true }, "#skill-requests");
		expect(body(w)).toEqual(["review-skillpromotions"]);
		expect(router.replace).not.toHaveBeenCalled();
		expect(w.find('[role="tab"][aria-selected="true"]').text()).toBe("Skills");
	});

	it("sends a non-reviewer on #skill-requests to Skills and clears the hash", async () => {
		const w = await mountAs({}, "#skill-requests");
		expect(body(w)).toEqual(["skills"]);
		expect(router.replace).toHaveBeenCalledWith({ hash: "", query: {} });
	});

	it("switches to #skill-requests when clicking Skill sharing", async () => {
		const w = await mountAs({ review: true });
		await press(w, "Skill sharing");
		expect(body(w)).toEqual(["review-skillpromotions"]);
		expect(router.push).toHaveBeenCalledWith({ hash: "#skill-requests", query: {} });
	});
});

describe("SkillsPage, wiki sharing requests live in Wiki", () => {
	const press = (w, text) =>
		w
			.findAll(".stub-button")
			.find((b) => b.text() === text)
			.trigger("click");

	it("reviewers see Wiki pages / Wiki sharing switch inside Wiki", async () => {
		const w = await mountAs({ personalise: true, review: true }, "#wiki");
		expect(w.findAll(".stub-button").map((b) => b.text())).toEqual([
			"Wiki pages",
			"Wiki sharing",
		]);
		await press(w, "Wiki sharing");
		expect(body(w)).toEqual(["review-promotions"]);
		expect(router.push).toHaveBeenCalledWith({ hash: "#wiki-requests", query: {} });
	});

	it("opens on #wiki-requests inside Wiki and highlights Wiki", async () => {
		const w = await mountAs({ personalise: true, review: true }, "#wiki-requests");
		expect(body(w)).toEqual(["review-promotions"]);
		expect(router.replace).not.toHaveBeenCalled();
		expect(w.find('[role="tab"][aria-selected="true"]').text()).toBe("Wiki");
	});

	it("lets a reviewer without Personalise open Wiki sharing", async () => {
		const w = await mountAs({ review: true }, "#wiki-requests");
		expect(body(w)).toEqual(["review-promotions"]);
		expect(router.replace).not.toHaveBeenCalled();
		// no Wiki pages button: that view needs Personalise
		expect(w.findAll(".stub-button").map((b) => b.text())).toEqual(["Wiki sharing"]);
	});

	it("sends a non-reviewer on #wiki-requests to Skills and clears the hash", async () => {
		const w = await mountAs({ personalise: true }, "#wiki-requests");
		expect(body(w)).toEqual(["skills"]);
		expect(router.replace).toHaveBeenCalledWith({ hash: "", query: {} });
	});

	it("redirects #review and #learning to Behavioural learning (#analysis)", async () => {
		const w1 = await mountAs({ review: true }, "#review");
		expect(body(w1)).toEqual(["analysis"]);
		expect(router.replace).toHaveBeenCalledWith({ hash: "#analysis", query: {} });

		const w2 = await mountAs({ analysis: true }, "#learning");
		expect(body(w2)).toEqual(["analysis"]);
		expect(router.replace).toHaveBeenCalledWith({ hash: "#analysis", query: {} });
	});
});
