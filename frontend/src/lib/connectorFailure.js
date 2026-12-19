// One short plain line for a failed `call_connector` row: what happened and what to do. The
// connector's own words (tool_error, rpc_error, protocol_error) are shown trimmed; every other
// code is the bench's and gets fixed copy.
import { connectorName } from "./connectorActionLabels.js";

const APP_WORDS_MAX = 140;
const HTTP_STATUS = /\(HTTP (\d{3})\)/;

function parse(v) {
	if (typeof v !== "string") return v;
	try {
		return JSON.parse(v);
	} catch {
		return null;
	}
}

// The error of a row's stored result: inside the broker envelope (data.error) or on the outside.
function errorOf(toolResult) {
	const v = parse(toolResult);
	if (!v || typeof v !== "object") return null;
	const inner = v.data && typeof v.data === "object" ? v.data.error : null;
	const err = inner || v.error;
	return err && typeof err === "object" ? err : null;
}

function appWords(message) {
	const plain = String(message || "")
		.replace(/[\x00-\x1f\x7f-\x9f]+/g, " ")
		.replace(/\s+/g, " ")
		.trim();
	return plain.length > APP_WORDS_MAX
		? `${plain.slice(0, APP_WORDS_MAX - 1).trimEnd()}\u2026`
		: plain;
}

/** The copy for one error {code, message} about the app named `name`. */
export function connectorErrorLine(err, name) {
	const code = String((err && err.code) || "");
	const message = (err && err.message) || "";
	switch (code) {
		case "connector_not_ready":
			return `${name} is not connected. Connect it in Add-ons, then ask again.`;
		case "connector_not_found":
		case "connector_disabled":
			return `${name} is not available. Check it in Add-ons, then ask again.`;
		case "at_capacity":
		case "circuit_open":
			return `${name} is busy. Try again in a minute.`;
		case "transport_error":
			return `Could not reach ${name}.`;
		case "invalid_arguments":
			return "The request was missing details.";
		case "agent_not_usable":
			return "This agent cannot use connected apps.";
		case "http_error": {
			const status = Number((HTTP_STATUS.exec(message) || [])[1]) || 0;
			if (status === 401 || status === 403)
				return `${name} said no access. Check the app's permissions.`;
			if (status === 404) return `${name} could not find that. Check the repo and name.`;
			if (status === 429) return `${name} is busy. Try again in a minute.`;
		}
		// falls through: any other HTTP answer shows the app's own words
		case "tool_error":
		case "rpc_error":
		case "protocol_error": {
			const words = appWords(message);
			return words ? `${name} said: ${words}` : `${name} reported an error.`;
		}
		default:
			return `${name} could not do that.`;
	}
}

/**
 * {message, hint} for a failed call_connector row, or null when the row is another tool
 * (the caller then uses toolFailureCopy). `known` is the loaded connector option, if any.
 */
export function connectorFailureCopy(row, toolArgs, known) {
	if (!row || String(row.tool_name || "").replace(/^jarvis__/, "") !== "call_connector")
		return null;
	const err = errorOf(row.tool_result);
	if (!err) return null;
	const name = connectorName(toolArgs && toolArgs.connector, known);
	return { message: connectorErrorLine(err, name || "The app"), hint: "" };
}
