vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import GitHubResultCard from "./GitHubResultCard.vue";

const pr = {
	kind: "pr",
	title: "Skip zero-balance invoices",
	repo: "aerele/jarvis",
	number: "2871",
	url: "https://github.com/aerele/jarvis/pull/2871",
	head: "fix/zero",
	base: "develop",
};
afterEach(() => vi.restoreAllMocks());

describe("GitHubResultCard", () => {
	it("shows the repo, number and branches, and opens the link without an opener", async () => {
		const open = vi.spyOn(window, "open").mockImplementation(() => null);
		const w = mount(GitHubResultCard, { props: { result: pr } });
		expect(w.text()).toContain("aerele/jarvis #2871");
		expect(w.findAll("code").map((c) => c.text())).toEqual(["fix/zero", "develop"]);
		await w.find("button").trigger("click");
		expect(open).toHaveBeenCalledWith(pr.url, "_blank", "noopener,noreferrer");
	});

	it("draws no button and no number when the result had no link", () => {
		const w = mount(GitHubResultCard, { props: { result: { ...pr, url: "", number: "" } } });
		expect(w.find("button").exists()).toBe(false);
		expect(w.text()).toContain("aerele/jarvis");
		expect(w.text()).not.toContain("#");
	});
});
