// Copy ``text`` and resolve true when it was copied.
// On https (a secure page) the Clipboard API is used. On plain http (the VM test site, a customer
// behind http) there is no Clipboard API, so a hidden textarea is selected and copied. The
// textarea is put INSIDE the open dialog (``anchor``'s closest [role=dialog]): a frappe-ui Dialog
// traps focus, and a textarea outside it never keeps the selection, so the copy took nothing.
export async function copyToClipboard(text, anchor = null, win = globalThis.window) {
	if (!text || !win) return false;
	const clip = win.navigator?.clipboard;
	if (clip && win.isSecureContext && typeof clip.writeText === "function") {
		try {
			await clip.writeText(text);
			return true;
		} catch (e) {
			// fall through to the textarea
		}
	}
	const doc = win.document;
	const host = anchor?.closest?.("[role=dialog]") || anchor?.parentElement || doc.body;
	const ta = doc.createElement("textarea");
	ta.value = text;
	ta.setAttribute("readonly", "");
	ta.style.position = "fixed";
	ta.style.top = "0";
	ta.style.left = "0";
	ta.style.opacity = "0";
	host.appendChild(ta);
	const before = doc.activeElement;
	ta.focus();
	ta.select();
	ta.setSelectionRange(0, text.length);
	let ok = false;
	try {
		ok = !!doc.execCommand("copy");
	} catch (e) {
		ok = false;
	}
	host.removeChild(ta);
	before?.focus?.();
	return ok;
}
