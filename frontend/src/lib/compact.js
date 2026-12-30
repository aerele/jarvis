// The composer shortcut: "/compact" or "/compact <what to keep>" runs the
// compact action instead of sending a turn. Case-insensitive, optional colon.
export function parseCompactCommand(text) {
	const m = /^\s*\/compact(?:\s*:\s*|\s+|$)(.*)$/i.exec(text || "");
	if (!m) return null;
	return { hint: (m[1] || "").trim() };
}

// One entry per reason: the toast text and its type. "Nothing to compact" outcomes
// are a calm info note, everything else an error.
const COPY = {
	runtime_declined: { text: "Nothing to compact yet", type: "info" },
	runtime_failed: {
		text: "The compact step failed and gave no reason. Wait a minute, then try again.",
	},
	nothing_to_compact: { text: "Nothing new to compact yet", type: "info" },
	conversation_busy: { text: "A reply is in progress. Wait for it to finish, then compact." },
	already_compacting: { text: "Already compacting this chat" },
	macro_armed: { text: "This chat is running a macro. Wait for it to finish, then compact." },
	bad_hint: { text: "The hint cannot start with a slash" },
	directive_refused: { text: "Model and runtime changes are not available in chat." },
	timeout: { text: "Compacting took too long. Try again." },
	gateway_unreachable: { text: "Your assistant did not answer. Wait a minute, then try again." },
};
const FALLBACK = {
	text: "This chat was not compacted. The server gave a reason this page does not know. Try again.",
};

/** Toast text and type ("info" | "error") for a compact outcome reason. */
export function compactOutcome(reason) {
	const e = COPY[reason] || FALLBACK;
	return { text: e.text, type: e.type || "error" };
}
export function compactFailureCopy(reason) {
	return compactOutcome(reason).text;
}
