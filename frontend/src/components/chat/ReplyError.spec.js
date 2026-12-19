import { describe, expect, it, vi } from "vitest";

vi.mock("frappe-ui", async () => await import("@/test/frappeUiStubs.js"));
import { mount } from "@vue/test-utils";
import ReplyError from "./ReplyError.vue";
import { turnErrorInfo } from "@/lib/errors";

const FAILOVER =
	"All models failed (2): openai/gpt-5.6-terra: 429 rate limit exceeded | anthropic/claude-x: 500 internal";
const info = (raw, admin = false, code) => ({ ...turnErrorInfo(raw, code, { admin }) });
const draw = (props) =>
	mount(ReplyError, { props: { info: info("boom unknown"), raw: "boom unknown", ...props } });
const btn = (w, act) => w.find(`[data-act="${act}"]`);

describe("ReplyError titles", () => {
	// Break: a failover reply goes back to model jargon or a red title.
	it("says Jarvis couldn't answer and keeps model names out of the front", () => {
		const w = draw({ info: info(FAILOVER), raw: FAILOVER });
		expect(w.get("[data-re-title]").text()).toBe("Jarvis couldn't answer");
		expect(w.text()).not.toContain("gpt-5.6-terra");
		expect(w.text()).not.toContain("429");
	});
	// Break: the rate-limit headline slips back to "request limit" wording.
	it("rate limit reads Too many requests right now with a plain wait hint", () => {
		const w = draw({ info: info("429 Too Many Requests: rate limit exceeded"), raw: "429" });
		expect(w.get("[data-re-title]").text()).toBe("Too many requests right now");
		expect(w.get("[data-re-hint]").text()).toBe("Wait a minute, then try again.");
	});
	// Break: the alert role is lost, or the card steals focus (screen readers jump).
	it("is role=alert and has no autofocus", () => {
		const w = draw({});
		expect(w.get("[data-reply-error]").attributes("role")).toBe("alert");
		expect(w.html()).not.toContain("autofocus");
	});
});

describe("ReplyError details fold", () => {
	// Break: the raw reason or model names show before Show details is pressed.
	it("hides the raw reason, models and codes until Show details", async () => {
		const w = draw({ info: info(FAILOVER), raw: FAILOVER });
		expect(w.find("[data-re-details]").exists()).toBe(false);
		expect(btn(w, "details").text()).toBe("Show details");
		await btn(w, "details").trigger("click");
		expect(btn(w, "details").text()).toBe("Hide details");
		const d = w.get("[data-re-details]").text();
		expect(d).toContain("gpt-5.6-terra");
		expect(d).toContain("Reason");
		await btn(w, "details").trigger("click");
		expect(w.find("[data-re-details]").exists()).toBe(false);
	});
});

describe("ReplyError buttons", () => {
	// Break: a plain member gets a settings button they cannot use.
	it("a member sees Try again only, with the ask-your-admin hint", () => {
		const w = draw({ info: info(FAILOVER, false), raw: FAILOVER, canRetry: true });
		expect(btn(w, "action").exists()).toBe(false);
		expect(btn(w, "retry").text()).toContain("Try again");
		expect(btn(w, "retry").attributes("data-variant")).toBe("solid");
		expect(w.get("[data-re-hint]").text()).toBe("Ask your admin to check AI models.");
	});
	// Break: the admin's fix is not the solid button, or Try again stays solid beside it.
	it("an admin gets a solid Check models and a subtle Try again", async () => {
		const w = draw({ info: info(FAILOVER, true), raw: FAILOVER, canRetry: true, admin: true });
		expect(btn(w, "action").text()).toBe("Check models");
		expect(btn(w, "action").attributes("data-variant")).toBe("solid");
		expect(btn(w, "retry").attributes("data-variant")).toBe("subtle");
		expect(w.get("[data-re-hint]").text()).toBe("Check them in AI models.");
		await btn(w, "action").trigger("click");
		expect(w.emitted("check-models")).toHaveLength(1);
	});
	// Break: a button grows past two words.
	it("keeps every button to two words", () => {
		const w = draw({
			info: info(FAILOVER, true),
			raw: FAILOVER,
			canRetry: true,
			canReport: true,
			admin: true,
		});
		for (const b of w.findAll("button")) {
			expect(
				b.text().replace("Retrying…", "").trim().split(/\s+/).length
			).toBeLessThanOrEqual(2);
		}
	});
	// Break: Try again fires while a retry is already running.
	it("locks Try again while a retry runs", () => {
		const w = draw({ canRetry: true, busy: true });
		expect(btn(w, "retry").attributes("disabled")).toBeDefined();
	});
	it("admin whose sign-in expired gets Reconnect, a member the hint only", () => {
		const raw = "refresh_token_reused for codex";
		const admin = draw({ info: info(raw, true), raw, admin: true });
		expect(btn(admin, "action").text()).toBe("Reconnect");
		const member = draw({ info: info(raw, false), raw });
		expect(btn(member, "action").exists()).toBe(false);
		expect(member.get("[data-re-hint]").text()).toBe("Ask your admin to reconnect it.");
	});
});

describe("ReplyError keeps failing", () => {
	// Break: the third failure still just says Try again, or the report button is missing.
	it("after 3 failed tries the title changes and Report issue appears", async () => {
		const w = draw({ canRetry: true, canReport: true, failStreak: 3 });
		expect(w.get("[data-re-title]").text()).toBe("This keeps failing");
		expect(w.get("[data-re-hint]").text()).toBe(
			"It failed 3 times. Tell us and we'll look into it."
		);
		await btn(w, "report").trigger("click");
		expect(w.emitted("report")).toHaveLength(1);
	});
	it("two failures keep the plain title", () => {
		const w = draw({ canRetry: true, failStreak: 2 });
		expect(w.get("[data-re-title]").text()).not.toBe("This keeps failing");
	});
});
