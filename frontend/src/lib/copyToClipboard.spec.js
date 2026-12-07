import { afterEach, describe, expect, it, vi } from "vitest";
import { copyToClipboard } from "./copyToClipboard";

afterEach(() => {
	document.body.innerHTML = "";
	vi.restoreAllMocks();
});

describe("copyToClipboard", () => {
	it("uses the Clipboard API on a secure page", async () => {
		const writeText = vi.fn().mockResolvedValue();
		const win = { navigator: { clipboard: { writeText } }, isSecureContext: true, document };
		expect(await copyToClipboard("abc", null, win)).toBe(true);
		expect(writeText).toHaveBeenCalledWith("abc");
	});

	it("on plain http copies through a textarea placed inside the open dialog", async () => {
		document.body.innerHTML =
			'<div role="dialog"><span><button id="b">Copy</button></span></div>';
		const dialog = document.querySelector("[role=dialog]");
		let seen = null;
		document.execCommand = vi.fn(() => {
			const ta = document.activeElement;
			seen = { parent: ta.parentElement, value: ta.value };
			return true;
		});
		const win = { navigator: {}, isSecureContext: false, document };
		expect(await copyToClipboard("http://x/cb", document.getElementById("b"), win)).toBe(true);
		expect(seen).toEqual({ parent: dialog, value: "http://x/cb" });
		expect(dialog.querySelector("textarea")).toBeNull();
	});

	it("falls back to the textarea when the Clipboard API refuses", async () => {
		const writeText = vi.fn().mockRejectedValue(new Error("denied"));
		document.execCommand = vi.fn(() => true);
		const win = { navigator: { clipboard: { writeText } }, isSecureContext: true, document };
		expect(await copyToClipboard("abc", null, win)).toBe(true);
		expect(document.execCommand).toHaveBeenCalledWith("copy");
	});

	it("says false when nothing could copy", async () => {
		document.execCommand = vi.fn(() => false);
		const win = { navigator: {}, isSecureContext: false, document };
		expect(await copyToClipboard("abc", null, win)).toBe(false);
		expect(await copyToClipboard("", null, win)).toBe(false);
	});
});
