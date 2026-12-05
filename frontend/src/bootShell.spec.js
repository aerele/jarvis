// The SPA shell (index.html): the boot splash and the theme at first paint. The inline theme
// script that ships is extracted and run, so this tests what the browser runs.
import { describe, it, expect, beforeEach } from "vitest";
import fs from "fs";
import path from "path";

const html = fs.readFileSync(path.resolve(__dirname, "../index.html"), "utf8");
const themeScript = () => {
	const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
	return scripts.find((s) => s.includes("jv-preload-dark"));
};
// Jinja fills the server's desk theme; the tests do the same with a plain replace.
const run = ({ server = "", local = null, osDark = false }) => {
	document.documentElement.className = "";
	delete document.documentElement.dataset.theme;
	localStorage.clear();
	if (local) localStorage.setItem("jarvis-theme", local);
	window.matchMedia = () => ({ matches: osDark });
	const src = themeScript().replace(/\{\{[^}]*\}\}/, server);
	new Function(src)();
	return {
		dark: document.documentElement.classList.contains("jv-preload-dark"),
		attr: document.documentElement.dataset.theme,
	};
};

describe("theme at first paint", () => {
	beforeEach(() => localStorage.clear());

	it("the server's desk theme wins, with nothing stored locally", () => {
		expect(run({ server: "Dark" })).toEqual({ dark: true, attr: "dark" });
		expect(run({ server: "Light", osDark: true })).toEqual({ dark: false, attr: "light" });
	});
	it("beats a stale local copy, as the app does once it boots", () => {
		expect(run({ server: "Dark", local: "light" }).dark).toBe(true);
		expect(run({ server: "Light", local: "dark" }).dark).toBe(false);
	});
	it("Automatic follows the OS", () => {
		expect(run({ server: "Automatic", osDark: true }).dark).toBe(true);
		expect(run({ server: "Automatic", osDark: false }).dark).toBe(false);
	});
	it("without a server value (vite serve) the local copy, then the OS", () => {
		expect(run({ local: "dark" }).dark).toBe(true);
		expect(run({ osDark: true }).dark).toBe(true);
		expect(run({}).dark).toBe(false);
	});
	it("a literal Jinja string in the dev page is ignored", () => {
		const src = themeScript();
		document.documentElement.className = "";
		window.matchMedia = () => ({ matches: false });
		new Function(src)();
		expect(document.documentElement.dataset.theme).toBe("light");
	});
	it("a blocked localStorage does not throw", () => {
		const orig = Storage.prototype.getItem;
		Storage.prototype.getItem = () => {
			throw new Error("blocked");
		};
		try {
			expect(() => run({})).not.toThrow();
		} finally {
			Storage.prototype.getItem = orig;
		}
	});
});

describe("boot splash markup", () => {
	it("is a sibling before #app, so Vue's mount never wipes it by accident", () => {
		const splash = html.indexOf('id="jv-splash"');
		const app = html.indexOf('<div id="app">');
		expect(splash).toBeGreaterThan(-1);
		expect(splash).toBeLessThan(app);
		expect(html.slice(splash, app)).toContain("</div>");
	});
	it("paints the app background for both themes, with no brand colour", () => {
		expect(html).toContain("html.jv-preload-dark #jv-splash { background: #16161a; }");
		const css = html.slice(html.indexOf("#jv-splash {"), html.indexOf("</style>"));
		expect(css).not.toMatch(/purple|#7c3aed|var\(--brand/i);
	});
	it("shows its spinner only after 150 ms and respects reduced motion", () => {
		expect(html).toMatch(/jv-splash-in 0\.15s ease 0\.15s both/);
		const rm = html.slice(html.indexOf("prefers-reduced-motion"));
		expect(rm).toMatch(/#jv-splash \{ transition: none; \}/);
		expect(rm).toMatch(/animation: jv-splash-in 0\.001s/);
	});
	it("the fade out is under 150 ms", () => {
		expect(html).toMatch(/transition: opacity 0\.12s/);
	});
});
