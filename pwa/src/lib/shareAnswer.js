// Share one answer through the phone's own share sheet (WhatsApp, Mail, Notes...).
// Where the browser has no share sheet (most desktops, Firefox), copy it instead.
// Resolves to what happened, so the button can say so: "shared", "copied",
// "cancelled" (the person closed the sheet) or "failed".
export function canShare(nav = navigator) {
	return typeof nav?.share === "function";
}

export async function shareAnswer({ title, text }, nav = navigator) {
	const body = String(text || "").trim();
	if (!body) return "failed";
	if (canShare(nav)) {
		try {
			await nav.share({ title: title || undefined, text: body });
			return "shared";
		} catch (e) {
			if (e?.name === "AbortError") return "cancelled";
			// NotAllowedError and friends: fall through to the clipboard.
		}
	}
	try {
		await nav.clipboard.writeText(body);
		return "copied";
	} catch {
		return "failed";
	}
}
