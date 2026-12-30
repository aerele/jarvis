// The sentence for a failed request on the phone: the server's own, else `fallback` with the
// cause read from the status.
import { errMessage } from "../../../frontend/src/lib/errors.js";

export function errorText(e, fallback) {
	// frappe-ui fills `messages` with this status phrase when the server sent no sentence.
	if (e?.messages?.[0] === "Internal Server Error")
		return errMessage({ status: e.status, exc_type: e.exc_type }, fallback);
	return errMessage(e, fallback);
}
