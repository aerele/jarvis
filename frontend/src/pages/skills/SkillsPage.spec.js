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
vi.mock("@/stores/shell", () => ({
	useShellStore: () => ({ reviewCount: 0, refreshReviewCount: vi.fn() }),
}));
vi.mock("wiki-graph-core", () => ({ renderer3dEnabled: () => false }));
vi.mock("@/pages/wiki/KnowledgeGraph.vue", () => ({ default: { template: "<i />" } }));

const tab = vi.hoisted(() => (name) => ({
	default: { name, template: `<div class="tab-${name}" />` },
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
	["skills", "analysis", "review", "personalise", "wiki", "admin"].filter((n) =>
		w.find(`.tab-${n}`).exists()
	);

beforeEach(() => {
	vi.clearAllMocks();
	route.hash = "";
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
		expect(labels(w)).toEqual(["Skills", "Analysis", "Review"]);
	});

	it("is a switch inside Skills, for administrators only", async () => {
		const admin = await mountAs({ analysis: true });
		expect(switchButtons(admin)).toEqual(["Your skills", "All users' skills"]);
		const reviewer = await mountAs({ review: true });
		expect(switchButtons(reviewer)).toEqual([]);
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

describe("SkillsPage, skill sharing requests stay in Review", () => {
	it("reviewers get no switch inside Skills", async () => {
		const reviewer = await mountAs({ review: true });
		expect(reviewer.findAll(".stub-button").map((b) => b.text())).toEqual([]);
	});

	it("an old #skill-requests link opens Review", async () => {
		const w = await mountAs({ review: true }, "#skill-requests");
		expect(body(w)).toEqual(["review"]);
		expect(router.replace).toHaveBeenCalledWith({ hash: "#review", query: {} });
	});
});
