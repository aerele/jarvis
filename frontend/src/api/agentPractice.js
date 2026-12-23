// The app sign-in of an agent's missing app (jarvis.agents.creation.api).
import { call } from "frappe-ui";

// -> {connector, label} to hand to the shared sign-in (components/settings/oauthSignin)
export const connectApp = (name, app) =>
	call("jarvis.agents.creation.api.connect_app", { name, app });
