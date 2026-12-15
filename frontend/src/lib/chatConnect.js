// The ```jarvis-connect contract: the agent asks the person to connect an app by
// ending its reply with a fenced block {"app": "gmail"}. The chat draws it as a
// Connect card (components/chat/ConnectCard.vue) and cuts the block from the
// text (lib/chatBlocks.js). The agent never writes an address or a settings path.

export const CONNECT_RE = /```jarvis-connect[ \t]*\n([\s\S]*?)```/;

const APP_KEY = /^[a-z0-9][a-z0-9_-]{0,39}$/;

/**
 * Parse the first ```jarvis-connect block out of a message.
 * @param {string} content raw assistant message text
 * @returns {{app: string}|null}
 */
export function parseConnect(content) {
	const mt = String(content || "").match(CONNECT_RE);
	if (!mt) return null;
	try {
		const a = JSON.parse(mt[1].trim());
		const app = String((a && a.app) || "")
			.trim()
			.toLowerCase();
		return APP_KEY.test(app) ? { app } : null;
	} catch (e) {
		return null;
	}
}
