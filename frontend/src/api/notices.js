// The caller's own Approval Board notices (#3226). `title` is model-derived text:
// render it as text, never HTML.
import { call } from "frappe-ui";

export const listNotices = () => call("jarvis.notifications.api.list_notices");
export const markNoticesRead = (name) =>
	call("jarvis.notifications.api.mark_notices_read", name ? { name } : {});
