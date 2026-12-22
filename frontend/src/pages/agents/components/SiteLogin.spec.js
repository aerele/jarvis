import { describe, it, expect, vi, beforeEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";
import { stubs } from "./frappeUiStubs.js";

const api = vi.hoisted(() => ({
	saveSiteLogin: vi.fn(),
	listSiteLogins: vi.fn(),
	deleteSiteLogin: vi.fn(),
	allowSiteLogin: vi.fn(),
	askBeforeSignIn: vi.fn(),
	confirmSiteLogin: vi.fn(),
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
		await w.find(".dialog [data-label='Save and sign in']").trigger("click");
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
		await w.find(".dialog [data-label='Save and sign in']").trigger("click");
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

	it("the password field is the Password control, hidden and kept off autofill", async () => {
		const w = mount(SiteLoginDialog, { props: { modelValue: true, host: "example.com" } });
		await flushPromises();
		// frappe-ui's Password: hidden by default, with the eye to check what was typed
		const pw = w.findComponent(stubs.Password);
		expect(pw.props("label")).toBe("Password");
		expect(pw.find("input").attributes("type")).toBe("password");
		// "off" is ignored on password fields: the browser would fill in the ERP's own password
		expect(pw.attributes("autocomplete")).toBe("new-password");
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

describe("saved logins (the Logins tab)", () => {
	const rows = [
		{
			name: "SL-1",
			host: "example.com",
			username: "ann",
			label: "",
			last_used: "",
			created: "2026-11-30 10:00:00",
			allowed: true,
			no_ask: false,
		},
		{
			name: "SL-2",
			host: "shop.test",
			username: "bob",
			label: "Work",
			last_used: "2026-11-29 09:00:00",
			created: "2026-11-28 08:00:00",
			allowed: true,
			no_ask: false,
		},
	];
	const INTRO =
		"Logins this agent may use for you. Only you can see yours. The agent never sees a password.";
	const list = async (props = { available: true, agent: "UA-1" }) => {
		const w = mount(SavedLoginsList, { props });
		await flushPromises();
		return w;
	};

	it("shows the intro, then each login's site, user name and saved date, never a password", async () => {
		api.listSiteLogins.mockResolvedValue(rows);
		const w = await list();
		expect(w.text()).toContain(INTRO);
		const r = w.findAll("[data-login-row]");
		expect(r).toHaveLength(2);
		expect(r[0].find("[data-login-line]").text()).toBe(
			"example.com · ann · Saved 2026-11-30 10:00:00"
		);
		expect(r[1].find("[data-login-line]").text()).toBe(
			"shop.test · bob · Saved 2026-11-28 08:00:00"
		);
		expect(r[0].find("[data-replace='SL-1']").text()).toBe("Replace");
		expect(r[0].find("[data-delete='SL-1']").text()).toBe("Delete");
		expect(w.find("[data-add-login]").text()).toBe("Add login");
		expect(w.text().replace(INTRO, "")).not.toMatch(/password/i);
		expect(w.text()).not.toMatch(new RegExp("computer_|\\u2014|\\u2013"));
	});

	it("a row from an older server without a saved date shows the site and user name only", async () => {
		api.listSiteLogins.mockResolvedValue([{ ...rows[0], created: undefined }]);
		const w = await list();
		expect(w.find("[data-login-line]").text()).toBe("example.com · ann");
	});

	it("says No saved logins yet and still offers Add login when there are none", async () => {
		const w = await list();
		expect(w.find("[data-logins-empty]").text()).toContain("No saved logins yet");
		expect(w.findAll("[data-login-row]")).toHaveLength(0);
		expect(w.find("[data-add-login]").exists()).toBe(true);
	});

	it("while saved logins are off: the intro and one line, no list call and no Add", async () => {
		const w = await list({ available: false, agent: "UA-1" });
		expect(w.text()).toContain(INTRO);
		expect(w.find("[data-logins-off]").text()).toBe(
			"Saved logins are not switched on for this site yet."
		);
		expect(api.listSiteLogins).not.toHaveBeenCalled();
		expect(w.find("[data-add-login]").exists()).toBe(false);
		expect(w.find("[data-logins-empty]").exists()).toBe(false);
	});

	it("shows the server's sentence when the list fails", async () => {
		api.listSiteLogins.mockRejectedValue({ messages: ["Not now."] });
		const w = await list();
		expect(w.find(".err").text()).toContain("Not now.");
	});

	it("Delete asks first, then removes the row", async () => {
		api.listSiteLogins.mockResolvedValue(rows);
		api.deleteSiteLogin.mockResolvedValue({});
		const w = await list();
		await w.find("[data-delete='SL-1']").trigger("click");
		expect(w.find(".dialog").text()).toContain("Delete this login?");
		expect(w.find(".dialog").text()).toContain(
			"The saved login for example.com is removed for all your agents."
		);
		expect(api.deleteSiteLogin).not.toHaveBeenCalled();
		await w.find(".dialog [data-confirm]").trigger("click");
		await flushPromises();
		expect(api.deleteSiteLogin).toHaveBeenCalledWith("SL-1");
		expect(w.findAll("[data-login-row]")).toHaveLength(1);
	});

	it("Cancel on the delete question keeps the login", async () => {
		api.listSiteLogins.mockResolvedValue(rows);
		const w = await list();
		await w.find("[data-delete='SL-1']").trigger("click");
		await w.find(".dialog [data-label='Cancel']").trigger("click");
		await flushPromises();
		expect(api.deleteSiteLogin).not.toHaveBeenCalled();
		expect(w.findAll("[data-login-row]")).toHaveLength(2);
	});

	it("Add login opens the form with a Site field and saves without a card", async () => {
		api.saveSiteLogin.mockResolvedValue({ name: "SL-3", host: "new.test", username: "cy" });
		const w = await list();
		await w.find("[data-add-login]").trigger("click");
		expect(w.find(".dialog h2").text()).toBe("Add a login");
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
			agent: "UA-1",
		});
		expect(api.listSiteLogins).toHaveBeenCalledTimes(2);
		expect(api.listSiteLogins).toHaveBeenCalledWith("UA-1");
		expect(w.html()).not.toContain(SECRET);
	});

	it("Replace keeps the site, user name and label, and saves only a new password", async () => {
		api.listSiteLogins.mockResolvedValue(rows);
		api.saveSiteLogin.mockResolvedValue({ ...rows[1] });
		const w = await list();
		await w.find("[data-replace='SL-2']").trigger("click");
		expect(w.find(".dialog h2").text()).toBe("Replace the login for shop.test");
		expect(field(w, "Site").exists()).toBe(false);
		const user = field(w, "User name");
		expect(user.element.value).toBe("bob");
		expect(user.attributes("disabled")).toBeDefined();
		expect(field(w, "Label (optional)").element.value).toBe("Work");
		await field(w, "Password").setValue(SECRET);
		await w.find(".dialog [data-label='Save']").trigger("click");
		await flushPromises();
		expect(api.saveSiteLogin).toHaveBeenCalledWith({
			host: "shop.test",
			username: "bob",
			password: SECRET,
			label: "Work",
			card: "",
			conversation: "",
			agent: "UA-1",
		});
		expect(api.listSiteLogins).toHaveBeenCalledTimes(2);
		expect(w.find(".dialog").exists()).toBe(false);
		expect(w.html()).not.toContain(SECRET);
	});

	it("Replace and then Add start the form clean (no user name carried over)", async () => {
		api.listSiteLogins.mockResolvedValue(rows);
		const w = await list();
		await w.find("[data-replace='SL-2']").trigger("click");
		await w.find(".dialog [data-label='Cancel']").trigger("click");
		await w.find("[data-add-login]").trigger("click");
		expect(field(w, "User name").element.value).toBe("");
		expect(field(w, "User name").attributes("disabled")).toBeUndefined();
		expect(field(w, "Site").exists()).toBe(true);
	});
});

describe("saved logins of other agents and asking first", () => {
	const mine = {
		name: "SL-1",
		host: "example.com",
		username: "ann",
		label: "",
		created: "2026-11-30 10:00:00",
		allowed: true,
		no_ask: true,
	};
	const other = {
		name: "SL-9",
		host: "mail.test",
		username: "ann@mail.test",
		label: "",
		created: "2026-11-01 10:00:00",
		allowed: false,
		no_ask: false,
	};
	const list = async () => {
		api.listSiteLogins.mockResolvedValue([mine, other]);
		const w = mount(SavedLoginsList, { props: { available: true, agent: "UA-1" } });
		await flushPromises();
		return w;
	};

	it("shows only this agent's logins as its own, the others below with Use for this agent", async () => {
		const w = await list();
		expect(w.findAll("[data-login-row]")).toHaveLength(1);
		expect(w.find("[data-other-logins]").text()).toContain("Your other saved logins");
		expect(w.findAll("[data-other-row]")).toHaveLength(1);
		expect(w.find("[data-allow='SL-9']").text()).toBe("Use for this agent");
	});

	it("Use for this agent asks first in a dialog, then allows the login for this agent", async () => {
		api.allowSiteLogin.mockResolvedValue({ ...other, allowed: true });
		const w = await list();
		await w.find("[data-allow='SL-9']").trigger("click");
		expect(w.find(".dialog h2").text()).toBe("Use my saved login for mail.test?");
		expect(w.find("[data-allow-message]").text()).toBe(
			"This agent may then sign in to mail.test as ann@mail.test. It asks you each time."
		);
		expect(api.allowSiteLogin).not.toHaveBeenCalled();
		await w.find("[data-allow-confirm]").trigger("click");
		await flushPromises();
		expect(api.allowSiteLogin).toHaveBeenCalledWith("UA-1", "SL-9");
		expect(w.findAll("[data-login-row]")).toHaveLength(2);
		expect(w.find("[data-other-logins]").exists()).toBe(false);
	});

	it("Cancel allows nothing", async () => {
		const w = await list();
		await w.find("[data-allow='SL-9']").trigger("click");
		await w.find(".dialog [data-label='Cancel']").trigger("click");
		await flushPromises();
		expect(api.allowSiteLogin).not.toHaveBeenCalled();
	});

	it("a login that signs in without asking says so, and Ask first turns asking back on", async () => {
		api.askBeforeSignIn.mockResolvedValue({ ...mine, no_ask: false });
		const w = await list();
		expect(w.find("[data-no-ask='SL-1']").text()).toContain("Signs in without asking.");
		await w.find("[data-ask-first='SL-1']").trigger("click");
		await flushPromises();
		expect(api.askBeforeSignIn).toHaveBeenCalledWith("UA-1", "SL-1");
		expect(w.find("[data-no-ask='SL-1']").exists()).toBe(false);
	});
});

describe("the consent card (a saved login this agent may use)", () => {
	const consent = {
		kind: "login_consent",
		headline: "Sign in to example.com as alice?",
		host: "example.com",
		username: "alice",
		origin: "https://example.com",
		agent: "UA-1",
		conversation: "CONV-1",
	};

	it("asks with the site and the user name, never a password", () => {
		const w = mount(PendingCard, { props: { card: consent, itemId: TOKEN } });
		expect(w.find("[data-consent-head]").text()).toBe("Sign in to example.com as alice?");
		expect(w.find("[data-origin]").text()).toBe("https://example.com");
		expect(w.text()).toContain("Do not ask again for this site and this agent");
		expect(w.find("input[type='password']").exists()).toBe(false);
	});

	it("Sign in answers only this card, without do-not-ask unless ticked", async () => {
		api.confirmSiteLogin.mockResolvedValue({ continued: true });
		const w = mount(PendingCard, { props: { card: consent, itemId: TOKEN } });
		expect(api.confirmSiteLogin).not.toHaveBeenCalled();
		await w.find("[data-consent-yes]").trigger("click");
		await flushPromises();
		expect(api.confirmSiteLogin).toHaveBeenCalledWith({
			card: TOKEN,
			conversation: "CONV-1",
			remember: false,
		});
		expect(w.text()).toContain("Signing in.");
	});

	it("the tick sends do not ask again", async () => {
		api.confirmSiteLogin.mockResolvedValue({ continued: true });
		const w = mount(PendingCard, { props: { card: consent, itemId: TOKEN } });
		await w.find("[data-no-ask] input").setValue(true);
		await w.find("[data-consent-yes]").trigger("click");
		await flushPromises();
		expect(api.confirmSiteLogin.mock.calls[0][0].remember).toBe(true);
	});

	it("shows the server's sentence when the sign-in is refused", async () => {
		api.confirmSiteLogin.mockRejectedValue({
			messages: ["This sign-in request is no longer open."],
		});
		const w = mount(PendingCard, { props: { card: consent, itemId: TOKEN } });
		await w.find("[data-consent-yes]").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("This sign-in request is no longer open.");
		expect(w.text()).not.toContain("Signing in.");
	});
});
