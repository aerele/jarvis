import { describe, it, expect, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("@/components/settings/ConnectorLogo.vue", () => ({
	default: { name: "ConnectorLogo", template: `<span />` },
}));
vi.mock("frappe-ui", () => ({
	Badge: { name: "Badge", props: ["label"], template: `<span class="badge">{{ label }}</span>` },
	FeatherIcon: { name: "FeatherIcon", template: `<i />` },
	FormControl: {
		name: "FormControl",
		props: ["modelValue"],
		emits: ["update:modelValue"],
		template: `<input class="search" :value="modelValue" @input="$emit('update:modelValue', $event.target.value)" />`,
	},
	Button: {
		name: "Button",
		props: ["label", "disabled"],
		emits: ["click"],
		template: `<button :data-label="label" :disabled="disabled" @click="$emit('click')">{{ label }}</button>`,
	},
}));

import ConnectorDirectory from "./ConnectorDirectory.vue";

const catalog = [
	{ name: "Linear", auth: "dcr", category: "work", description: "Issues", coming_soon: true },
	{ name: "GitHub", auth: "static", category: "dev", description: "Repos", coming_soon: false },
	{ name: "Stripe", auth: "token", category: "payments", description: "Payments" },
];

const mountIt = () => mount(ConnectorDirectory, { props: { catalog } });
const cards = (w) => w.findAll("article.jv-card");
const card = (w, name) => cards(w).find((c) => c.text().includes(name));
const connectButtons = (w) => w.findAll('button[data-label="Connect"]');

describe("ConnectorDirectory coming soon", () => {
	it("shows a Coming soon label and no Connect control on a coming-soon card", async () => {
		const w = mountIt();
		const soon = card(w, "Linear");
		expect(soon.find(".badge").text()).toBe("Coming soon");
		expect(soon.find("button").exists()).toBe(false);
		expect(soon.attributes("aria-label")).toBe("Linear, coming soon");
		expect(soon.classes()).toContain("is-disabled");
	});

	it("opens nothing when a coming-soon card is clicked", async () => {
		const w = mountIt();
		await card(w, "Linear").trigger("click");
		expect(w.emitted("add")).toBeUndefined();
	});

	it("leaves available cards unchanged", async () => {
		const w = mountIt();
		const github = card(w, "GitHub");
		const stripe = card(w, "Stripe");
		// GitHub signs in with the customer's own OAuth app: setup first.
		expect(github.find(".badge").text()).toBe("Setup required");
		expect(stripe.find(".badge").text()).toBe("Setup required");
		expect(github.attributes("aria-label")).toBeUndefined();
		expect(github.classes()).not.toContain("is-disabled");
		expect(connectButtons(w)).toHaveLength(2);
		await github.find('button[data-label="Connect"]').trigger("click");
		expect(w.emitted("add")).toEqual([["GitHub"]]);
	});

	it("drops Setup required once a visible row has its own app registered", () => {
		const row = { preset: "GitHub", scope: "Shared", auth_method: "OAuth" };
		const tagOf = (rows) =>
			card(mount(ConnectorDirectory, { props: { catalog, installedRows: rows } }), "GitHub")
				.text()
				.includes("Setup required");
		expect(tagOf([{ ...row, needs_static_client: true }])).toBe(true);
		expect(tagOf([{ ...row, needs_static_client: false }])).toBe(false);
	});

	it("shows a Shared sign-in app as Connected only after this user signed in", () => {
		const row = {
			preset: "GitHub",
			scope: "Shared",
			auth_method: "OAuth",
			needs_static_client: false,
		};
		const github = (rows) =>
			card(mount(ConnectorDirectory, { props: { catalog, installedRows: rows } }), "GitHub");
		const notSignedIn = github([{ ...row, oauth_connected: false }]);
		expect(notSignedIn.find('button[data-label="Connect"]').exists()).toBe(true);
		expect(notSignedIn.text()).not.toContain("Connected");
		expect(github([{ ...row, oauth_connected: true }]).text()).toContain("Connected");
	});

	it("sends a card set up in Settings there, with no Connect and no tag", async () => {
		const whatsapp = {
			name: "WhatsApp",
			key: "whatsapp",
			category: "communication",
			settings_section: "whatsapp",
		};
		const w = mount(ConnectorDirectory, { props: { catalog: [whatsapp] } });
		const c = card(w, "WhatsApp");
		expect(c.find('button[data-label="Connect"]').exists()).toBe(false);
		expect(c.find(".badge").exists()).toBe(false);
		await c.find('button[data-label="Open settings"]').trigger("click");
		expect(w.emitted("open-settings")).toEqual([["whatsapp"]]);
		expect(w.emitted("add")).toBeUndefined();
	});

	it("tags a preset Fleet signs in to as One click", () => {
		const fleetCatalog = [{ ...catalog[1], name: "Gmail", fleet_oauth: true }];
		const w = mount(ConnectorDirectory, { props: { catalog: fleetCatalog } });
		expect(card(w, "Gmail").find(".badge").text()).toBe("One click");
	});

	it("lists coming-soon cards after available ones", () => {
		const names = cards(mountIt()).map((c) => c.find(".jv-card__title").text());
		expect(names).toEqual(["GitHub", "Stripe", "Linear"]);
	});

	it("keeps a coming-soon card in its category and in search results", async () => {
		const w = mountIt();
		await w.find('button[data-label="Work"]').trigger("click");
		expect(cards(w).map((c) => c.find(".jv-card__title").text())).toEqual(["Linear"]);
		await w.find('button[data-label="All"]').trigger("click");
		await w.find(".search").setValue("lin");
		expect(cards(w).map((c) => c.find(".jv-card__title").text())).toEqual(["Linear"]);
	});

	it("keeps Connect on a Personal sign-in row that never signed in", () => {
		const row = { preset: "GitHub", scope: "Personal", auth_method: "OAuth" };
		const notSignedIn = mount(ConnectorDirectory, {
			props: { catalog, installedRows: [row] },
		});
		expect(card(notSignedIn, "GitHub").text()).not.toContain("Connected");
		expect(card(notSignedIn, "GitHub").find('button[data-label="Connect"]').exists()).toBe(
			true
		);
		const signedIn = mount(ConnectorDirectory, {
			props: { catalog, installedRows: [{ ...row, oauth_connected: true }] },
		});
		expect(card(signedIn, "GitHub").text()).toContain("Connected");
	});

	it("never shows Connected on a coming-soon card", () => {
		const w = mount(ConnectorDirectory, {
			props: { catalog, installedRows: [{ preset: "Linear", scope: "Personal" }] },
		});
		expect(card(w, "Linear").text()).not.toContain("Connected");
	});
});
