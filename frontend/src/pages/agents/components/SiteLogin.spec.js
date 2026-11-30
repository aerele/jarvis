import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import { stubs } from "./frappeUiStubs.js";

const api = vi.hoisted(() => ({
	saveSiteLogin: vi.fn(),
	listSiteLogins: vi.fn(),
	deleteSiteLogin: vi.fn(),
}));
vi.mock("@/api/agentsFramework", () => api);
vi.mock("frappe-ui", async () => (await import("./frappeUiStubs.js")).stubs);

import SiteLoginDialog from "./SiteLoginDialog.vue";
import SavedLoginsList from "./SavedLoginsList.vue";
import PendingCard from "@/components/PendingCard.vue";

const SECRET = "hunter2-very-secret";
const field = (w, label) => w.find(`.dialog [data-label='${label}']`);
const card = {
	kind: "login_request",
	host: "example.com",
	origin: "https://example.com",
	page_title_untrusted: "<b>Log in</b> to Example",
	agent: "UA-1",
	conversation: "CONV-1",
};
const TOKEN = "TOKEN-1";

beforeEach(() => {
	Object.values(api).forEach((f) => f.mockReset());
	api.listSiteLogins.mockResolvedValue([]);
	localStorage.clear();
	sessionStorage.clear();
});

describe("the sign-in card", () => {
	it("shows the full site on its own line, the check line, and the page title as plain text", () => {
		const w = mount(PendingCard, { props: { card, itemId: TOKEN } });
		expect(w.find("[data-origin]").text()).toBe("https://example.com");
		expect(w.text()).toContain("Check that this is the site you expect.");
		const t = w.find("[data-page-title]");
		expect(t.text()).toBe("Page title: <b>Log in</b> to Example");
		expect(t.find("b").exists()).toBe(false);
		expect(t.find("a").exists()).toBe(false);
	});

	it("says Saved only, not that the agent is signing in, when the turn did not continue", async () => {
		api.saveSiteLogin.mockResolvedValue({ name: "SL-1", continued: false });
		const toast = vi.spyOn(stubs.toast, "success");
		const w = mount(PendingCard, { props: { card, itemId: TOKEN } });
		await w.find("[data-label='Sign in']").trigger("click");
		await field(w, "User name").setValue("ann");
		await field(w, "Password").setValue(SECRET);
		await w.find(".dialog [data-label='Save']").trigger("click");
		await flushPromises();
		expect(toast).toHaveBeenCalledWith("Saved.");
		expect(w.text()).toContain("Saved.");
		expect(w.text()).not.toContain("The agent is signing in.");
	});

	it("the dialog shows the origin and page title, and the title stays Sign in to the host", async () => {
		const w = mount(PendingCard, { props: { card, itemId: TOKEN } });
		await w.find("[data-label='Sign in']").trigger("click");
		expect(w.find(".dialog h2").text()).toBe("Sign in to example.com");
		expect(w.find(".dialog [data-origin]").text()).toBe("https://example.com");
		expect(w.find(".dialog").text()).toContain("Check that this is the site you expect.");
		expect(w.find(".dialog [data-page-title]").text()).toBe(
			"Page title: <b>Log in</b> to Example"
		);
		expect(w.find(".dialog [data-page-title] b").exists()).toBe(false);
	});

	it("without the pending item there is no Sign in button, only a pointer to the chat", () => {
		const w = mount(PendingCard, { props: { card } });
		expect(w.find("[data-label='Sign in']").exists()).toBe(false);
		expect(w.text()).toContain("Sign in from the chat.");
	});

	it("the Add a login form has no site check lines", async () => {
		const w = mount(SiteLoginDialog, { props: { modelValue: true } });
		expect(w.find("[data-site-check]").exists()).toBe(false);
	});

	it("reads Sign in to the site, with the vault line, Sign in and Not now", () => {
		const w = mount(PendingCard, { props: { card, itemId: TOKEN, onDismiss: () => {} } });
		expect(w.text()).toContain("Sign in to example.com");
		expect(w.text()).toContain(
			"The agent needs you to sign in. Your password is saved in your private vault, not in the chat."
		);
		expect(w.find("[data-label='Sign in']").exists()).toBe(true);
		expect(w.find("[data-label='Not now']").exists()).toBe(true);
		expect(w.find(".dialog").exists()).toBe(false);
	});

	it("Not now asks the thread to drop the card", async () => {
		const onDismiss = vi.fn();
		const w = mount(PendingCard, { props: { card, itemId: TOKEN, onDismiss } });
		await w.find("[data-label='Not now']").trigger("click");
		expect(onDismiss).toHaveBeenCalledTimes(1);
	});

	it("where nothing listens there is no Not now", () => {
		const w = mount(PendingCard, { props: { card, itemId: TOKEN } });
		expect(w.find("[data-label='Sign in']").exists()).toBe(true);
		expect(w.find("[data-label='Not now']").exists()).toBe(false);
	});

	it("Sign in opens the form; Save sends the password ONLY to save_site_login and keeps no copy", async () => {
		api.saveSiteLogin.mockResolvedValue({
			name: "SL-1",
			host: "example.com",
			username: "ann",
			continued: true,
		});
		const toast = vi.spyOn(stubs.toast, "success");
		const w = mount(PendingCard, { props: { card, itemId: TOKEN } });
		await w.find("[data-label='Sign in']").trigger("click");
		expect(w.find(".dialog h2").text()).toBe("Sign in to example.com");
		await field(w, "User name").setValue("ann");
		await field(w, "Password").setValue(SECRET);
		await field(w, "Label (optional)").setValue("Work");
		await w.find(".dialog [data-label='Save']").trigger("click");
		await flushPromises();
		expect(api.saveSiteLogin).toHaveBeenCalledTimes(1);
		expect(api.saveSiteLogin).toHaveBeenCalledWith({
			host: "example.com",
			username: "ann",
			password: SECRET,
			label: "Work",
			card: TOKEN,
			conversation: "CONV-1",
		});
		expect(toast).toHaveBeenCalledWith("Saved. The agent is signing in.");
		// the dialog closed, the card says so, and no part of the component holds the secret
		expect(w.find(".dialog").exists()).toBe(false);
		expect(w.text()).toContain("Saved. The agent is signing in.");
		expect(w.html()).not.toContain(SECRET);
		const dlg = w.findComponent(SiteLoginDialog);
		const held = ["site", "username", "password", "label", "error"].map(
			(k) => dlg.vm.$.setupState[k]
		);
		expect(JSON.stringify(held)).not.toContain(SECRET);
		expect(dlg.vm.$.setupState.password).toBe("");
		expect(JSON.stringify(localStorage)).not.toContain(SECRET);
		expect(JSON.stringify(sessionStorage)).not.toContain(SECRET);
		expect(JSON.stringify(toast.mock.calls)).not.toContain(SECRET);
	});

	it("the password field is a password input kept off autofill", async () => {
		const w = mount(SiteLoginDialog, { props: { modelValue: true, host: "example.com" } });
		await flushPromises();
		const pw = w
			.findAllComponents(stubs.FormControl)
			.find((c) => c.props("label") === "Password");
		expect(pw.props("type")).toBe("password");
		expect(pw.attributes("autocomplete")).toBe("off");
		expect(w.find("form").attributes("autocomplete")).toBe("off");
	});

	it("an error keeps the user name, clears the password and shows the backend sentence", async () => {
		api.saveSiteLogin.mockRejectedValue({ messages: ["That site is not allowed."] });
		const w = mount(SiteLoginDialog, { props: { modelValue: true, host: "example.com" } });
		await field(w, "User name").setValue("ann");
		await field(w, "Password").setValue(SECRET);
		await w.find(".dialog [data-label='Save']").trigger("click");
		await flushPromises();
		expect(w.find(".err").text()).toContain("That site is not allowed.");
		expect(field(w, "User name").element.value).toBe("ann");
		expect(field(w, "Password").element.value).toBe("");
		expect(w.html()).not.toContain(SECRET);
	});

	it("an empty password is refused before anything is sent", async () => {
		const w = mount(SiteLoginDialog, { props: { modelValue: true, host: "example.com" } });
		await field(w, "User name").setValue("ann");
		await w.find(".dialog [data-label='Save']").trigger("click");
		await flushPromises();
		expect(api.saveSiteLogin).not.toHaveBeenCalled();
		expect(w.find(".err").text()).toContain("Enter your user name and password.");
	});

	it("closing and opening again starts with empty fields", async () => {
		const w = mount(SiteLoginDialog, { props: { modelValue: true, host: "example.com" } });
		await field(w, "Password").setValue(SECRET);
		await w.setProps({ modelValue: false });
		await w.setProps({ modelValue: true });
		expect(field(w, "Password").element.value).toBe("");
	});
});

describe("saved logins", () => {
	const rows = [
		{ name: "SL-1", host: "example.com", username: "ann", label: "", last_used: "" },
		{
			name: "SL-2",
			host: "shop.test",
			username: "bob",
			label: "",
			last_used: "2026-11-29 09:00:00",
		},
	];

	it("lists host, user name and last used, with the one help line", async () => {
		api.listSiteLogins.mockResolvedValue(rows);
		const w = mount(SavedLoginsList);
		await flushPromises();
		const r = w.findAll("[data-login-row]");
		expect(r[0].text()).toBe("example.com · ann · not used yet");
		expect(r[1].text()).toContain("shop.test · bob · used");
		expect(w.text()).toContain("Your saved logins work for all your agents and only for you.");
		expect(w.text()).not.toMatch(/password/i);
	});

	it("delete asks first, then removes the row", async () => {
		api.listSiteLogins.mockResolvedValue(rows);
		api.deleteSiteLogin.mockResolvedValue({});
		const w = mount(SavedLoginsList);
		await flushPromises();
		await w.find("[data-delete='SL-1']").trigger("click");
		expect(w.find(".dialog").text()).toContain("Delete this login?");
		expect(api.deleteSiteLogin).not.toHaveBeenCalled();
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(api.deleteSiteLogin).toHaveBeenCalledWith("SL-1");
		expect(w.findAll("[data-login-row]")).toHaveLength(1);
	});

	it("Add a login opens the form with a Site field and saves without a card", async () => {
		api.saveSiteLogin.mockResolvedValue({ name: "SL-3", host: "new.test", username: "cy" });
		const w = mount(SavedLoginsList);
		await flushPromises();
		await w.find("[data-add-login]").trigger("click");
		expect(w.find(".dialog [data-label='Site']").exists()).toBe(true);
		await field(w, "Site").setValue("new.test");
		await field(w, "User name").setValue("cy");
		await field(w, "Password").setValue(SECRET);
		await w.find(".dialog [data-label='Save']").trigger("click");
		await flushPromises();
		expect(api.saveSiteLogin).toHaveBeenCalledWith({
			host: "new.test",
			username: "cy",
			password: SECRET,
			label: "",
			card: "",
			conversation: "",
		});
		expect(api.listSiteLogins).toHaveBeenCalledTimes(2);
	});
});
