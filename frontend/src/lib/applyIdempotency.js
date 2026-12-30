// One idempotency key per Apply attempt on the AI-models panel.
//
// Admin resolves a repeated key to the operation it already made, so a retry never
// pushes the same config twice. The catch is WHICH retries may share a key: only a
// retry of the same attempt whose answer we never saw. A fresh Apply after a
// failure the server told us about must get a NEW key, because admin treats a key
// it has already seen as "that same attempt", and would hand back the failed one.
//
// So a key is kept only while an attempt's outcome is unknown (the request or its
// reply was lost), and only for the identical payload. Anything the server
// answered, success or error, ends the attempt.
//
// Pure (no DOM, no vue), so `node --test` runs it.

function defaultMint() {
	try {
		if (typeof crypto !== "undefined" && crypto.randomUUID)
			return `apply-${crypto.randomUUID()}`;
	} catch (e) {
		// fall through to the timestamp key
	}
	return `apply-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

/**
 * @param {() => string} [mint] key factory, injectable for tests
 */
export function createApplyKeys(mint = defaultMint) {
	let pending = null; // { fingerprint, key } while an attempt's outcome is unknown

	return {
		/** The key for an Apply of this payload: the open attempt's, or a fresh one. */
		keyFor(fingerprint) {
			if (pending && pending.fingerprint === fingerprint) return pending.key;
			pending = { fingerprint, key: mint() };
			return pending.key;
		},
		/** The server answered (success or error): the attempt is over. */
		settle() {
			pending = null;
		},
	};
}

// A gateway answering for a server that did not: the work may well have happened
// behind it, so the outcome is as unknown as for a dropped connection.
const GATEWAY_STATUSES = new Set([502, 503, 504]);
export function isGatewayLoss(e) {
	return !!e && GATEWAY_STATUSES.has(Number(e.status));
}

/** A stable fingerprint of what an Apply would send. */
export function applyFingerprint(models, preset) {
	return JSON.stringify([models, preset || ""]);
}
