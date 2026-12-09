// The onboarding wizard's VIEW half - the paths that live in OnboardingView.vue
// itself, not in the reducer or the orchestrator (those have their own specs).
// This is the first spec to mount the view; it exists for the bench re-probe's
// view-level gaps: provider discovery loading (X4) and fail-closed narrowing
// (D10), the stale checkout-marker mount clear (X3), the defensive reconnect
// identity fields (X7), and the refused-restart note (X8).

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { mount, flushPromises } from "@vue/test-utils";

import { CHECKOUT_NAV_KEY } from "@/onboarding/checkoutNav";
import { STATES } from "@/onboarding/paymentMachine";
import { ACTIONS } from "@/onboarding/paymentCodes";
import { toast } from "frappe-ui";

// A raw {status, body} envelope, exactly what the flow's codec decodes.
const ENVELOPE = (data, over = {}) => ({
	status: 200,
	body: { message: { ok: true, contract_version: 2, data, context: {}, ...over } },
});

const api = vi.hoisted(() => ({
	isReadyForChat: vi.fn(async () => ({ ready: false, reason: "" })),
	getLlmSyncStatus: vi.fn(async () => ({})),
	listPlans: vi.fn(async () => []),
	listPaymentProviders: vi.fn(async () => ({
		providers: ["razorpay", "cashfree"],
		default: "razorpay",
	})),
	reconnectAvailable: vi.fn(async () => ({ available: false })),
	startAccountReconnect: vi.fn(async () => ({})),
	checkAccountReconnect: vi.fn(async () => ({})),
	redeemReconnectCode: vi.fn(async () => ({})),
	getAccountDefaults: vi.fn(async () => ({})),
	captureOnboardingLead: vi.fn(async () => ({ ok: true })),
	getTermsUrl: vi.fn(async () => ({ url: "" })),
	// Capability probe fires on entering Details; default "unavailable" keeps the Fetch button hidden.
	gstinAutofillAvailable: vi.fn(async () => ({ available: false })),
	gstinAutofill: vi.fn(async () => ({ found: false, reason: "unavailable" })),
	// Private-network onboarding. A public bench never calls any of these; the describe
	// blocks below that exercise a private bench set the answers they need.
	networkStatus: vi.fn(async () => ({
		host_public: false,
		admin_reachable: true,
		network_mode: "",
		public_address: "",
		test_mode: false,
	})),
	privateSetupTargets: vi.fn(async () => ({
		admin_host: "fleet.klerk.in",
		admin_ips: ["178.104.214.114"],
	})),
	checkAdminConnection: vi.fn(async () => ({
		reachable: true,
		enabled: true,
		caller_ip: "8.8.8.8",
	})),
	savePublicAddress: vi.fn(async (address) => ({ ok: true, public_address: address })),
	reserveHost: vi.fn(async () => ({
		ok: true,
		host_ip: "198.51.100.27",
		reach_url: "https://reach.h3.fleet.example/",
		hold_until: "2026-10-17 09:10:00",
	})),
	startConnectionTest: vi.fn(async () => ({
		ok: true,
		check: "JCC-000123",
		outbound: { ok: true, reason: "ok" },
	})),
	connectionTestStatus: vi.fn(async () => ({
		ok: true,
		status: "Verified",
		reason: "ok",
		checked_at: "",
	})),
	onboardingPaymentApi: {
		getOnboardingState: vi.fn(async () => ENVELOPE({ code: "BENCH_NO_SIGNUP_CONTEXT" })),
		startSignup: vi.fn(),
		initiateSignupPayment: vi.fn(),
		checkSignupPaymentStatus: vi.fn(async () =>
			ENVELOPE({ code: "PAYMENT_CONFIRMATION_PENDING" })
		),
		confirmSignupPayment: vi.fn(),
		syncConnection: vi.fn(async () => ({ synced: false })),
		resendVerification: vi.fn(),
	},
}));
vi.mock("@/api", () => api);
// The connect controller (plan-05) navigates via useRouter; stub it so mounting
// the view here does not warn about a missing router injection.
vi.mock("vue-router", () => ({ useRouter: () => ({ replace: vi.fn() }) }));
vi.mock("frappe-ui", () => ({
	Button: { name: "Button", template: "<button><slot /></button>" },
	FormControl: { name: "FormControl", template: "<input />" },
	ErrorMessage: {
		name: "ErrorMessage",
		props: ["message"],
		template: '<div v-if="message">{{ message }}</div>',
	},
	FeatherIcon: { name: "FeatherIcon", template: "<i />" },
	Checkbox: {
		name: "Checkbox",
		props: ["modelValue", "label", "id"],
		emits: ["update:modelValue"],
		template:
			'<input type="checkbox" :id="id" :checked="!!modelValue" @change="$emit(\'update:modelValue\', $event.target.checked)" />',
	},
	call: vi.fn(),
	dayjs: () => ({ format: () => "", fromNow: () => "", isValid: () => false }),
	toast: { error: vi.fn(), success: vi.fn() },
}));

import OnboardingView from "./OnboardingView.vue";

const STUBS = {
	LlmPoolEditor: true,
	JvCombo: true,
	JvSpinner: true,
	JarvisMark: true,
	Banner: true,
	TourIntro: true,
	SetupNeuralNet: true,
};

function mountView() {
	return mount(OnboardingView, { global: { stubs: STUBS } });
}

// Fill every billing field the Details step now REQUIRES (contact + address + city +
// state + pincode) so onDetailsSubmit's validation gate passes and a test can reach
// the behaviour it targets. Country auto-defaults to India, so it is left alone.
function fillRequiredBilling(wrapper) {
	wrapper.vm.billing.setUserValue("contact", "+91 98765 43210");
	wrapper.vm.billing.setUserValue("address", "12 MG Road");
	wrapper.vm.billing.setUserValue("city", "Chennai");
	wrapper.vm.billing.setUserValue("state", "Tamil Nadu");
	wrapper.vm.billing.setUserValue("pincode", "600001");
}

beforeEach(() => {
	window.matchMedia = (q) => ({
		matches: false,
		media: q,
		addEventListener() {},
		removeEventListener() {},
		addListener() {},
		removeListener() {},
		dispatchEvent() {},
	});
	// Reset the mutable mocks to their happy defaults.
	api.listPaymentProviders.mockResolvedValue({
		providers: ["razorpay", "cashfree"],
		default: "razorpay",
	});
	api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
		ENVELOPE({ code: "BENCH_NO_SIGNUP_CONTEXT" })
	);
	try {
		window.sessionStorage.clear();
		// Also clear localStorage: the billing snapshot key is constant across the file
		// (one host+user namespace), so without this a test's persisted billing/identity
		// leaks into later tests and can mask a missing-field guard.
		window.localStorage.clear();
	} catch (e) {
		/* jsdom */
	}
});
afterEach(() => {
	vi.clearAllMocks();
});

describe("X4: provider discovery loading state", () => {
	it("providersLoading is true while discovery is in flight and false once it resolves", async () => {
		let resolveProviders;
		api.listPaymentProviders.mockReturnValue(new Promise((r) => (resolveProviders = r)));
		const wrapper = mountView();
		// loadPaymentProviders is fired (not awaited) in onMounted and flips the flag
		// true synchronously before its first await.
		expect(wrapper.vm.state.providersLoading).toBe(true);
		resolveProviders({ providers: ["razorpay", "cashfree"], default: "razorpay" });
		await flushPromises();
		expect(wrapper.vm.state.providersLoading).toBe(false);
		expect(wrapper.vm.state.availableProviders).toEqual(["razorpay", "cashfree"]);
	});
});

describe("D10 (view): provider discovery is narrowed to known families and fails closed", () => {
	it("drops an unknown third gateway and keeps only the known ones", async () => {
		api.listPaymentProviders.mockResolvedValue({
			providers: ["stripe", "razorpay", "cashfree"],
			default: "stripe",
		});
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.state.availableProviders).toEqual(["razorpay", "cashfree"]);
		// The default was the unknown gateway; the preselect must fall to a known one.
		expect(["razorpay", "cashfree"]).toContain(wrapper.vm.state.paymentProvider);
		expect(wrapper.vm.state.providersError).toBe(false);
	});

	it("an unknown-ONLY answer fails closed (no provider, error surfaced)", async () => {
		api.listPaymentProviders.mockResolvedValue({ providers: ["stripe"], default: "stripe" });
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.state.availableProviders).toEqual([]);
		expect(wrapper.vm.state.paymentProvider).toBe("");
		expect(wrapper.vm.state.providersError).toBe(true);
	});

	it("the Secured-by label is empty for anything not a known gateway (never defaults to Razorpay)", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.paymentProvider = "stripe";
		await flushPromises();
		expect(wrapper.vm.securedProviderLabel).toBe("");
		wrapper.vm.state.paymentProvider = "cashfree";
		await flushPromises();
		expect(wrapper.vm.securedProviderLabel).toBe("Cashfree");
	});
});

describe("X3 (view-half): a stale external-checkout marker is cleared on mount", () => {
	it("a leftover marker is dropped when the mount is not mid-sheet", async () => {
		window.sessionStorage.setItem(CHECKOUT_NAV_KEY, "att_from_a_previous_attempt");
		const wrapper = mountView();
		await flushPromises();
		// Fresh mount lands on the intro (not checkout_open/confirming), so the stale
		// marker must be gone - it can no longer drive a returnFromCheckout into a
		// later live sheet.
		expect(wrapper.vm.pay.value).not.toBe(STATES.CHECKOUT_OPEN);
		expect(window.sessionStorage.getItem(CHECKOUT_NAV_KEY)).toBeNull();
	});
});

describe("X7: defensive reconnect identity fields", () => {
	it("reconnectNeedsIdentity is true when reconnect is offered but no identity exists", async () => {
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "ACCOUNT_RECONNECT_REQUIRED",
				attempt_id: "att_1",
				generation: 1,
				can_reconnect: true,
			})
		);
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.pay.value).toBe(STATES.RECONNECT);
		expect(wrapper.vm.reconnectNeedsIdentity).toBe(true);
	});

	it("reconnectNeedsIdentity is false when server truth carries an identity", async () => {
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "ACCOUNT_RECONNECT_REQUIRED",
				attempt_id: "att_1",
				generation: 1,
				can_reconnect: true,
				email: "known@example.com",
				company: "Known Co",
			})
		);
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.pay.value).toBe(STATES.RECONNECT);
		expect(wrapper.vm.reconnectNeedsIdentity).toBe(false);
	});
});

describe("operator-issued reconnect code: direct redeem vs emailed request", () => {
	it("enterReconnectDirect opens the code screen in direct mode WITHOUT mailing a request", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.enterReconnectDirect();
		expect(wrapper.vm.state.step).toBe("reconnect");
		expect(wrapper.vm.state.reconnectDirect).toBe(true);
		// A support code already exists out of band - never ask admin to mail one.
		expect(api.startAccountReconnect).not.toHaveBeenCalled();
	});

	it("direct-mode submit redeems the code WITH the email, never the request poll", async () => {
		api.redeemReconnectCode.mockResolvedValue({ status: "connected" });
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "reconnect";
		wrapper.vm.state.reconnectDirect = true;
		wrapper.vm.state.reconnectCode = "ABCD2345";
		wrapper.vm.state.reconnectEmail = "known@example.com";
		await wrapper.vm.submitReconnectCode();
		expect(api.redeemReconnectCode).toHaveBeenCalledWith("ABCD2345", "known@example.com");
		expect(api.checkAccountReconnect).not.toHaveBeenCalled();
	});

	it("a lapsed (renew_payment) landing hands off to the billing page, not Connect", async () => {
		// The v1 fix for the shipped-gate strand: an Expired account's container was stopped on
		// expiry, so the code re-authenticates but there is nothing to connect to. The bench must
		// hand off to /jarvis/billing (the renew surface), never advance to Connect and strand.
		const assign = vi.fn();
		const realLocation = window.location;
		Object.defineProperty(window, "location", {
			configurable: true,
			value: { ...realLocation, assign },
		});
		api.redeemReconnectCode.mockResolvedValue({ status: "renew_payment" });
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "reconnect";
		wrapper.vm.state.reconnectDirect = true;
		wrapper.vm.state.reconnectCode = "ABCD2345";
		wrapper.vm.state.reconnectEmail = "known@example.com";
		await wrapper.vm.submitReconnectCode();
		expect(assign).toHaveBeenCalledWith("/jarvis/billing");
		expect(wrapper.vm.state.step).not.toBe("connect");
		Object.defineProperty(window, "location", { configurable: true, value: realLocation });
	});

	it("request-mode submit polls the started request, never the direct redeem", async () => {
		api.checkAccountReconnect.mockResolvedValue({ status: "connected" });
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "reconnect";
		wrapper.vm.state.reconnectDirect = false;
		wrapper.vm.state.reconnectRequestId = "rid-1";
		wrapper.vm.state.reconnectCode = "ABCD2345";
		await wrapper.vm.submitReconnectCode();
		expect(api.checkAccountReconnect).toHaveBeenCalledWith("rid-1", "ABCD2345");
		expect(api.redeemReconnectCode).not.toHaveBeenCalled();
	});

	it("direct-mode submit is blocked until the email is supplied (the 2nd factor)", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "reconnect";
		wrapper.vm.state.reconnectDirect = true;
		wrapper.vm.state.reconnectCode = "ABCD2345";
		wrapper.vm.state.reconnectEmail = "   ";
		await wrapper.vm.submitReconnectCode();
		expect(api.redeemReconnectCode).not.toHaveBeenCalled();
	});

	it("a direct-mode invalid shows the code-or-email copy, never the confirmation-page one", async () => {
		api.redeemReconnectCode.mockResolvedValue({ status: "invalid" });
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "reconnect";
		wrapper.vm.state.reconnectDirect = true;
		wrapper.vm.state.reconnectCode = "ABCD2345";
		wrapper.vm.state.reconnectEmail = "known@example.com";
		await wrapper.vm.submitReconnectCode();
		// A support-code customer never saw a confirmation page - the copy must not send them there.
		expect(wrapper.vm.state.payErr).not.toContain("confirmation page");
		expect(wrapper.vm.state.payErr.toLowerCase()).toContain("email");
	});

	it("startReconnect (emailed path) clears direct-mode state so it can't leak in", async () => {
		const wrapper = mountView();
		await flushPromises();
		// Simulate a prior direct attempt leaving residue.
		wrapper.vm.state.reconnectDirect = true;
		wrapper.vm.state.reconnectEmail = "stale@example.com";
		await wrapper.vm.startReconnect();
		expect(wrapper.vm.state.reconnectDirect).toBe(false);
		expect(wrapper.vm.state.reconnectEmail).toBe("");
	});
});

describe("X8: a refused restart explains itself instead of a silent no-op", () => {
	it("sets restartHeldNote when restart is refused, and clears it on the next state change", async () => {
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_AUTHORIZED_PENDING_CONFIRM",
				attempt_id: "att_1",
				generation: 1,
				can_initiate_payment: false,
			})
		);
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.pay.value).toBe(STATES.CONFIRM_REQUIRED);
		// "Start again" here is refused (a payment is still recoverable) - it must say
		// so rather than appear to do nothing.
		await wrapper.vm.onPayAction(ACTIONS.RESTART);
		expect(wrapper.vm.restartHeldNote).toBeTruthy();
		expect(wrapper.vm.state.step).not.toBe("details");
		// A later real state change drops the note so it never lingers past the state
		// it explained: a check that lands paid moves the machine off confirm_required.
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_ALREADY_ACTIVE",
				subscription_status: "Active",
				attempt_id: "att_1",
				generation: 1,
			})
		);
		await wrapper.vm.flow.checkStatus();
		await flushPromises();
		expect(wrapper.vm.restartHeldNote).toBe("");
	});
});

// ---------------------------------------------------------------------------
// jarvis#297 P0-2a: the email-verification dead end - resend + change email.
// ---------------------------------------------------------------------------
describe("jarvis#297 P0-2a: verification is no longer a dead end", () => {
	async function mountOnVerify(overrides = {}) {
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "SIGNUP_VERIFICATION_REQUIRED",
				pending_verification: true,
				attempt_id: "att_1",
				generation: 0,
				email: "typo@exmaple.com",
				...overrides,
			})
		);
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.pay.value).toBe(STATES.VERIFICATION_REQUIRED);
		return wrapper;
	}

	it("RESEND is absent until the server grants can_resend_verification", async () => {
		const wrapper = await mountOnVerify();
		expect(wrapper.vm.verifyActions).toEqual([ACTIONS.VERIFY, ACTIONS.RESTART]);
		expect(wrapper.vm.pay.canResendVerification).toBe(false);
	});

	it("RESEND appears once granted, sends, then disables itself for the cooldown", async () => {
		const wrapper = await mountOnVerify({ can_resend_verification: true });
		expect(wrapper.vm.verifyActions).toEqual([
			ACTIONS.VERIFY,
			ACTIONS.RESEND,
			ACTIONS.RESTART,
		]);
		expect(wrapper.vm.payActionDisabled(ACTIONS.RESEND)).toBe(false);

		api.onboardingPaymentApi.resendVerification.mockResolvedValue(
			ENVELOPE({
				code: "SIGNUP_VERIFICATION_REQUIRED",
				pending_verification: true,
				attempt_id: "att_1",
				generation: 0,
				can_resend_verification: true,
			})
		);
		await wrapper.vm.onPayAction(ACTIONS.RESEND);
		await flushPromises();

		expect(api.onboardingPaymentApi.resendVerification).toHaveBeenCalledTimes(1);
		// Truthful confirmation, and the button cannot be spammed while it cools.
		expect(wrapper.vm.resendNote).toBe("We sent a new link to typo@exmaple.com.");
		expect(wrapper.vm.payActionDisabled(ACTIONS.RESEND)).toBe(true);
	});

	it("a failed resend claims nothing sent and starts no cooldown", async () => {
		const wrapper = await mountOnVerify({ can_resend_verification: true });
		api.onboardingPaymentApi.resendVerification.mockResolvedValue({
			status: 0,
			body: null,
			networkError: true,
		});
		await wrapper.vm.onPayAction(ACTIONS.RESEND);
		await flushPromises();

		expect(wrapper.vm.resendNote).toBe("");
		expect(wrapper.vm.payActionDisabled(ACTIONS.RESEND)).toBe(false);
	});

	it("'Use a different email' walks back to Details, ready to re-request verification", async () => {
		const wrapper = await mountOnVerify();
		expect(wrapper.vm.payActionLabel(ACTIONS.RESTART)).toBe("Use a different email");
		await wrapper.vm.onPayAction(ACTIONS.RESTART);
		await flushPromises();

		expect(wrapper.vm.pay.value).toBe(STATES.REVIEW);
		expect(wrapper.vm.state.step).toBe("details");
		// The mistyped address the customer typed is still there to correct, not
		// wiped along with the machine.
		expect(wrapper.vm.state.email).toBe("typo@exmaple.com");

		// Re-submitting a corrected address re-requests verification exactly like
		// the first attempt did - the existing signup path, unchanged.
		api.onboardingPaymentApi.startSignup.mockResolvedValue(
			ENVELOPE({
				code: "SIGNUP_VERIFICATION_REQUIRED",
				pending_verification: true,
				attempt_id: "att_fixed",
				generation: 0,
				email: "real@example.com",
			})
		);
		wrapper.vm.state.email = "real@example.com";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.planName = "pro";
		await wrapper.vm.flow.submitReview({
			email: "real@example.com",
			company: "Acme",
			plan: "pro",
		});
		await flushPromises();
		expect(wrapper.vm.pay.value).toBe(STATES.VERIFICATION_REQUIRED);
	});

	it("VERIFY still works unchanged", async () => {
		const wrapper = await mountOnVerify();
		expect(wrapper.vm.payActionLabel(ACTIONS.VERIFY)).toBe("I've verified my email");
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({ code: "SIGNUP_VERIFICATION_REQUIRED", pending_verification: true })
		);
		await wrapper.vm.onPayAction(ACTIONS.VERIFY);
		await flushPromises();
		// verifyAndContinue re-reads state exactly as it did before this change.
		expect(api.onboardingPaymentApi.getOnboardingState).toHaveBeenCalled();
		expect(wrapper.vm.pay.value).toBe(STATES.VERIFICATION_REQUIRED);
	});
});

// ---------------------------------------------------------------------------
// GST tax breakdown (2026-08): Review & pay card's Subtotal/GST/Total rows.
// ---------------------------------------------------------------------------
describe("GST tax breakdown: Review & pay Subtotal/GST/Total rows", () => {
	it("a trial Standard plan with gst_percent 18 shows the base/GST/total split and a ₹0 due-today", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.plans = [
			{
				name: "standard",
				plan_name: "Standard",
				price_inr: 3500,
				gst_percent: 18,
				billing_cycle: "Monthly",
				trial_days: 7,
				signup_fee_inr: 0,
			},
		];
		wrapper.vm.state.planName = "standard";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.email = "acme@example.com";
		wrapper.vm.state.step = "pay";
		await flushPromises();

		// The default pay machine state is STATES.REVIEW (initialState()), so a fresh
		// mount with none of the paid/verify/confirming/busy/recovery/maintenance
		// branches triggered lands on the Review & pay summary card.
		expect(wrapper.vm.pay.value).toBe(STATES.REVIEW);
		expect(wrapper.vm.pricing).toEqual({
			subtotal: 3500,
			gstPercent: 18,
			gstAmount: 630,
			total: 4130,
		});
		expect(wrapper.vm.dueTodayLabel).toBe("₹0 today · then ₹4,130/mo after 7 days");

		const text = wrapper.text();
		const html = wrapper.html();
		expect(text).toContain("Subtotal");
		expect(text).toContain("GST (18%)");
		expect(text).toContain("₹630");
		// A plain toContain("Total") would also pass if the Total row went missing,
		// since "Subtotal" and "₹4,130" (from the due-today label) are already on
		// the page - match the row's own span so it verifies the row itself renders.
		expect(html).toMatch(/<span[^>]*class="text-ink-gray-5">Total<\/span>/);
		expect(text).toContain("₹4,130");
		expect(text).toContain("Due today");
		expect(text).toContain("₹0 today");
	});

	it("a plan without gst_percent renders no Subtotal/GST/Total rows", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.plans = [
			{
				name: "legacy",
				plan_name: "Legacy",
				price_inr: 3500,
				billing_cycle: "Monthly",
				trial_days: 0,
				signup_fee_inr: 0,
			},
		];
		wrapper.vm.state.planName = "legacy";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.email = "acme@example.com";
		wrapper.vm.state.step = "pay";
		await flushPromises();

		expect(wrapper.vm.pay.value).toBe(STATES.REVIEW);
		expect(wrapper.vm.pricing.gstPercent).toBe(0);
		const text = wrapper.text();
		expect(text).not.toContain("Subtotal");
		expect(text).not.toContain("GST (");
	});

	// #10-e: gstAmount/total can be a genuine fraction (price_inr=3475,
	// gst_percent=18 -> gstAmount=625.5, total=4100.5), and the backend charges
	// exactly that paise-precise value (to_paise -> 410050). The Review card
	// must render the SAME value it will be charged - inrExact, not inr()'s
	// bare one-decimal "₹4,100.5" and never a rounded-off "₹4,101".
	it("a fractional GST split renders its exact paise-precise value on every row", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.plans = [
			{
				name: "standard",
				plan_name: "Standard",
				price_inr: 3475,
				gst_percent: 18,
				billing_cycle: "Monthly",
				trial_days: 0,
				signup_fee_inr: 0,
			},
		];
		wrapper.vm.state.planName = "standard";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.email = "acme@example.com";
		wrapper.vm.state.step = "pay";
		await flushPromises();

		expect(wrapper.vm.pricing).toEqual({
			subtotal: 3475,
			gstPercent: 18,
			gstAmount: 625.5,
			total: 4100.5,
		});
		expect(wrapper.vm.dueTodayLabel).toBe("₹4,100.50");

		const text = wrapper.text();
		expect(text).toContain("₹3,475");
		expect(text).toContain("₹625.50");
		expect(text).toContain("₹4,100.50");
		// Neither the collapsed one-decimal form nor a rounded integer may appear.
		expect(text).not.toContain("₹625.5 ");
		expect(text).not.toContain("₹4,101");
	});
});

// ---------------------------------------------------------------------------
// #10-e review: the plan-selection card's "excl. GST" caveat must track the
// plan's own gst_percent, not render unconditionally.
// ---------------------------------------------------------------------------
describe("Plan step: excl. GST label tracks the plan's own gst_percent", () => {
	async function mountOnPlanStep(plan) {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.plans = [plan];
		wrapper.vm.state.step = "plan";
		await flushPromises();
		return wrapper;
	}

	it("is absent when gst_percent is undefined (pre-companion-PR get_plans row)", async () => {
		const wrapper = await mountOnPlanStep({
			name: "legacy",
			plan_name: "Legacy",
			price_inr: 3999,
			billing_cycle: "Monthly",
		});
		expect(wrapper.text()).not.toContain("excl. GST");
	});

	it("is absent when gst_percent is 0", async () => {
		const wrapper = await mountOnPlanStep({
			name: "zero-gst",
			plan_name: "Zero GST",
			price_inr: 3999,
			billing_cycle: "Monthly",
			gst_percent: 0,
		});
		expect(wrapper.text()).not.toContain("excl. GST");
	});

	it("is present when gst_percent is a positive number", async () => {
		const wrapper = await mountOnPlanStep({
			name: "standard",
			plan_name: "Standard",
			price_inr: 3999,
			billing_cycle: "Monthly",
			gst_percent: 18,
		});
		expect(wrapper.text()).toContain("excl. GST");
	});
});

describe("B3: gateway picker shows on trial plans", () => {
	it("a trial plan with one available provider still renders the gateway chooser", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.plans = [
			{
				name: "standard",
				plan_name: "Standard",
				price_inr: 3500,
				gst_percent: 18,
				billing_cycle: "Monthly",
				trial_days: 7,
				signup_fee_inr: 0,
			},
		];
		wrapper.vm.state.planName = "standard";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.email = "acme@example.com";
		wrapper.vm.state.availableProviders = ["razorpay"];
		wrapper.vm.state.paymentProvider = "razorpay";
		wrapper.vm.state.step = "pay";
		await flushPromises();

		expect(wrapper.vm.pay.value).toBe(STATES.REVIEW);
		expect(wrapper.vm.isTrialPlan).toBe(true);
		expect(wrapper.vm.showProviderChooser).toBe(true);
		expect(wrapper.find(".ob-provseg").exists()).toBe(true);
		expect(wrapper.find('[aria-label="Payment method: Razorpay"]').exists()).toBe(true);
	});
});

describe("812: Company field is constrained once ERPNext has real Company records", () => {
	it("prefillAccount captures erpnext_installed and companies from the server", async () => {
		api.getAccountDefaults.mockResolvedValue({
			email: "",
			company: "Acme",
			companies: ["Acme", "Beta"],
			erpnext_installed: true,
		});
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.state.erpnextInstalled).toBe(true);
		expect(wrapper.vm.state.companies).toEqual(["Acme", "Beta"]);
	});

	it("ERPNext installed with Company records: the field is a constrained picker", async () => {
		api.getAccountDefaults.mockResolvedValue({
			email: "",
			company: "",
			companies: ["Acme", "Beta"],
			erpnext_installed: true,
		});
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		await flushPromises();
		const combo = wrapper.find("jv-combo-stub");
		expect(combo.attributes("allowcustom")).toBe("false");
	});

	it("ERPNext absent: the field stays free text even with no companies", async () => {
		api.getAccountDefaults.mockResolvedValue({
			email: "",
			company: "",
			companies: [],
			erpnext_installed: false,
		});
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		await flushPromises();
		const combo = wrapper.find("jv-combo-stub");
		expect(combo.attributes("allowcustom")).toBe("true");
	});

	it("ERPNext installed but zero Company rows: the field stays free text (no dead end)", async () => {
		api.getAccountDefaults.mockResolvedValue({
			email: "",
			company: "",
			companies: [],
			erpnext_installed: true,
		});
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		await flushPromises();
		const combo = wrapper.find("jv-combo-stub");
		expect(combo.attributes("allowcustom")).toBe("true");
	});
});

// Forced-reconnect gate: an eligible returning (email, company) may only reconnect,
// keyed on the customer-ASSERTED identity (identityFromUser), never the admin prefill.
describe("Returning-customer forced reconnect gate", () => {
	async function detailsView({
		eligible,
		needs_company = false,
		typed = true,
		company = "Corp",
	}) {
		api.reconnectAvailable.mockResolvedValue({ eligible, needs_company });
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		wrapper.vm.state.email = "back@corp.test";
		wrapper.vm.state.company = company;
		wrapper.vm.state.identityFromUser = typed; // typed => reconnectIdentity present
		// Fill every field Details now requires so onDetailsSubmit's gate doesn't
		// block these reconnect-flow tests on an unrelated field.
		fillRequiredBilling(wrapper);
		// The required T&C checkbox now lives on Details too, but these tests are
		// about the reconnect gate specifically, so tick it by default (a
		// dedicated test below asserts the reconnect branch does NOT need it).
		wrapper.vm.state.termsAccepted = true;
		await flushPromises();
		return wrapper;
	}

	it("C1: forces reconnect (no goNext to plan) for an eligible account matching the typed identity", async () => {
		api.startAccountReconnect.mockResolvedValue({ request: "req_1" });
		const wrapper = await detailsView({ eligible: true });
		await wrapper.vm.onDetailsSubmit();
		await flushPromises();
		// The await inside onDetailsSubmit resolved eligibility (it was NOT pre-settled
		// by the debounce) - this is also the race-closure guarantee (C3).
		expect(api.startAccountReconnect).toHaveBeenCalledWith("back@corp.test", "Corp");
		expect(wrapper.vm.state.step).toBe("reconnect");
	});

	it("the required T&C checkbox does NOT gate the reconnect branch - a returning customer reconnecting an existing paid account never went through it before", async () => {
		api.startAccountReconnect.mockResolvedValue({ request: "req_1" });
		const wrapper = await detailsView({ eligible: true });
		wrapper.vm.state.termsAccepted = false; // deliberately unticked
		await wrapper.vm.onDetailsSubmit();
		await flushPromises();
		expect(api.startAccountReconnect).toHaveBeenCalledWith("back@corp.test", "Corp");
		expect(wrapper.vm.state.step).toBe("reconnect");
	});

	it("C1: does NOT force reconnect when the eligible email was only prefilled (not typed)", async () => {
		const wrapper = await detailsView({ eligible: true, typed: false });
		await wrapper.vm.onDetailsSubmit();
		await flushPromises();
		expect(api.startAccountReconnect).not.toHaveBeenCalled();
		expect(wrapper.vm.state.step).toBe("plan");
	});

	it("mustReconnect is true only when eligible AND the identity is asserted", async () => {
		const wrapper = await detailsView({ eligible: true, typed: false });
		wrapper.vm.state.reconnectEligible = true; // eligible, but prefill-only identity
		await flushPromises();
		expect(wrapper.vm.mustReconnect).toBe(false);
		wrapper.vm.state.identityFromUser = true; // now asserted
		await flushPromises();
		expect(wrapper.vm.mustReconnect).toBe(true);
	});

	it("C2: two rapid submits fire exactly one reconnect request", async () => {
		let resolveReq;
		api.startAccountReconnect.mockReturnValue(new Promise((r) => (resolveReq = r)));
		const wrapper = await detailsView({ eligible: true });
		const p1 = wrapper.vm.onDetailsSubmit();
		const p2 = wrapper.vm.onDetailsSubmit(); // second click during the await window
		resolveReq({ request: "req_1" });
		await Promise.all([p1, p2]);
		await flushPromises();
		expect(api.startAccountReconnect).toHaveBeenCalledTimes(1);
	});

	it("C2: startReconnect ignores a re-entrant call while a request is in flight", async () => {
		let resolveReq;
		api.startAccountReconnect.mockReturnValue(new Promise((r) => (resolveReq = r)));
		const wrapper = await detailsView({ eligible: true });
		const p1 = wrapper.vm.startReconnect();
		const p2 = wrapper.vm.startReconnect(); // e.g. a double-click on the Reconnect button
		resolveReq({ request: "req_1" });
		await Promise.all([p1, p2]);
		await flushPromises();
		expect(api.startAccountReconnect).toHaveBeenCalledTimes(1);
	});

	it("C2: two rapid submits on a non-eligible identity reach 'plan', never skipping to 'pay'", async () => {
		const wrapper = await detailsView({ eligible: false });
		const p1 = wrapper.vm.onDetailsSubmit();
		const p2 = wrapper.vm.onDetailsSubmit();
		await Promise.all([p1, p2]);
		await flushPromises();
		expect(wrapper.vm.state.step).toBe("plan");
	});

	it("C4: cancel then continue with the same identity reuses the request (no second call)", async () => {
		api.startAccountReconnect.mockResolvedValue({ request: "req_1" });
		const wrapper = await detailsView({ eligible: true });
		await wrapper.vm.onDetailsSubmit();
		await flushPromises();
		expect(api.startAccountReconnect).toHaveBeenCalledTimes(1);
		wrapper.vm.cancelReconnect(); // back to details, clears reconnectRequestId
		await flushPromises();
		await wrapper.vm.onDetailsSubmit(); // same identity -> reuse, no fresh request
		await flushPromises();
		expect(api.startAccountReconnect).toHaveBeenCalledTimes(1);
		expect(wrapper.vm.state.step).toBe("reconnect");
		expect(wrapper.vm.state.reconnectRequestId).toBe("req_1");
	});

	it("C6: needs_company (email under a different company) does NOT gate - advances to plan", async () => {
		const wrapper = await detailsView({
			eligible: false,
			needs_company: true,
			company: "WrongCo",
		});
		await wrapper.vm.onDetailsSubmit();
		await flushPromises();
		expect(api.startAccountReconnect).not.toHaveBeenCalled();
		expect(wrapper.vm.state.step).toBe("plan");
	});

	it("a brand-new (non-eligible) customer advances normally to plan", async () => {
		const wrapper = await detailsView({ eligible: false, company: "NewCo" });
		await wrapper.vm.onDetailsSubmit();
		await flushPromises();
		expect(api.startAccountReconnect).not.toHaveBeenCalled();
		expect(wrapper.vm.state.step).toBe("plan");
	});

	it("a failed startReconnect on Details surfaces the error (no silent dead-end)", async () => {
		api.startAccountReconnect.mockRejectedValue(
			new Error("reconnect requests are rate limited")
		);
		const wrapper = await detailsView({ eligible: true });
		await wrapper.vm.startReconnect();
		await flushPromises();
		// Stays on Details (never reached the reconnect screen)...
		expect(wrapper.vm.state.step).toBe("details");
		// ...and the failure is VISIBLE on the Details error banner, not swallowed.
		expect(wrapper.vm.state.detailsErr).toBeTruthy();
	});

	it("fails closed: an admin error on the eligibility check advances to plan (no gate)", async () => {
		api.reconnectAvailable.mockRejectedValue(new Error("admin down"));
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		wrapper.vm.state.email = "back@corp.test";
		wrapper.vm.state.company = "Corp";
		wrapper.vm.state.identityFromUser = true;
		fillRequiredBilling(wrapper);
		wrapper.vm.state.termsAccepted = true;
		await wrapper.vm.onDetailsSubmit();
		await flushPromises();
		expect(api.startAccountReconnect).not.toHaveBeenCalled();
		expect(wrapper.vm.state.step).toBe("plan");
	});

	// Relies on the Button stub's `label` attr falling through to the root <button>.
	it("renders the Reconnect CTA (not Continue) only when the gate applies", async () => {
		const wrapper = await detailsView({ eligible: true });
		wrapper.vm.state.reconnectEligible = true; // as if the debounce has settled
		await flushPromises();
		expect(wrapper.find('button[label="Reconnect to your workspace"]').exists()).toBe(true);
		expect(wrapper.find('button[label="Continue"]').exists()).toBe(false);
		// A prefill-only (unasserted) identity keeps the normal Continue button.
		wrapper.vm.state.identityFromUser = false;
		await flushPromises();
		expect(wrapper.find('button[label="Reconnect to your workspace"]').exists()).toBe(false);
		expect(wrapper.find('button[label="Continue"]').exists()).toBe(true);
	});

	it("resend keeps the reuse tracker on the fresh request, not the superseded one", async () => {
		api.startAccountReconnect
			.mockResolvedValueOnce({ request: "req_1" })
			.mockResolvedValueOnce({ request: "req_2" });
		const wrapper = await detailsView({ eligible: true });
		vi.useFakeTimers();
		try {
			await wrapper.vm.onDetailsSubmit(); // issues req_1 -> reconnect screen
			await flushPromises();
			await wrapper.vm.resendReconnectCode(); // resend -> req_2 (supersedes req_1)
			await flushPromises();
			expect(wrapper.vm.state.reconnectRequestId).toBe("req_2");
			wrapper.vm.cancelReconnect(); // back to Details (clears reconnectRequestId)
			await flushPromises();
			await wrapper.vm.onDetailsSubmit(); // same identity -> reuse the FRESH request
			await flushPromises();
			expect(wrapper.vm.state.reconnectRequestId).toBe("req_2");
			expect(api.startAccountReconnect).toHaveBeenCalledTimes(2); // req_1 + resend; no 3rd
		} finally {
			vi.useRealTimers();
		}
	});
});

it("keeps col-span-2 out of the Details form", async () => {
	const wrapper = mountView();
	await flushPromises();
	wrapper.vm.state.step = "details";
	await flushPromises();

	expect(wrapper.get(".ob-details-form").findAll(".col-span-2")).toHaveLength(0);
});

describe("lead-capture + T&C (frozen contract)", () => {
	it("captures contact consent after ticking T&C and continuing to Plan", async () => {
		api.reconnectAvailable.mockResolvedValue({ eligible: false, needs_company: false });
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		wrapper.vm.state.email = "lead@example.com";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.identityFromUser = true;
		fillRequiredBilling(wrapper);
		await flushPromises();

		await wrapper.get("#jv-ob-terms").setValue(true);
		await wrapper.get('button[label="Continue"]').trigger("click");
		await flushPromises();

		expect(wrapper.vm.state.step).toBe("plan");
		expect(api.captureOnboardingLead).toHaveBeenCalledTimes(1);
		expect(api.captureOnboardingLead.mock.lastCall[0]).toMatchObject({ contact_consent: 1 });
	});

	it("Back then Continue re-sends consent", async () => {
		api.reconnectAvailable.mockResolvedValue({ eligible: false, needs_company: false });
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		wrapper.vm.state.email = "lead@example.com";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.identityFromUser = true;
		fillRequiredBilling(wrapper);
		await flushPromises();

		await wrapper.get("#jv-ob-terms").setValue(true);
		await wrapper.get('button[label="Continue"]').trigger("click");
		await flushPromises();
		expect(wrapper.vm.state.step).toBe("plan");
		expect(api.captureOnboardingLead).toHaveBeenCalledTimes(1);

		await wrapper.get("button.ob-back").trigger("click");
		expect(wrapper.vm.state.step).toBe("details");
		await wrapper.get('button[label="Continue"]').trigger("click");
		await flushPromises();

		expect(wrapper.vm.state.step).toBe("plan");
		expect(api.captureOnboardingLead).toHaveBeenCalledTimes(2);
		expect(api.captureOnboardingLead.mock.lastCall[0]).toMatchObject({ contact_consent: 1 });
	});

	it("omits contact consent when landing on Plan with T&C unticked", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.email = "lead@example.com";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.termsAccepted = false;
		wrapper.vm.state.step = "plan";
		await flushPromises();
		expect(api.captureOnboardingLead).toHaveBeenCalledWith(
			expect.objectContaining({
				email: "lead@example.com",
				company: "Acme",
				step: "plan",
			})
		);
		expect(api.captureOnboardingLead.mock.lastCall[0]).not.toHaveProperty("contact_consent");
	});

	it("never captures before both email and company exist", async () => {
		const wrapper = mountView();
		await flushPromises();
		api.captureOnboardingLead.mockClear();
		wrapper.vm.state.email = "lead@example.com";
		wrapper.vm.state.company = "";
		wrapper.vm.state.step = "plan";
		await flushPromises();
		expect(api.captureOnboardingLead).not.toHaveBeenCalled();
	});

	it("a capture rejection never breaks the step transition", async () => {
		api.captureOnboardingLead.mockRejectedValueOnce(new Error("network"));
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.email = "lead@example.com";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.step = "plan";
		await flushPromises();
		expect(wrapper.vm.state.step).toBe("plan");
	});

	it("Details renders no separate contact-consent checkbox (consent rides the T&C acceptance)", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		await flushPromises();
		expect(wrapper.text()).not.toContain("okay to contact me");
		expect(wrapper.vm.billing.consent).toBeUndefined();
	});

	it("Details describes the T&C checkbox with the contact note", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		await flushPromises();

		expect(wrapper.get("#jv-ob-terms-note").text()).toBe(
			"We may contact you to help you finish setup."
		);
		expect(wrapper.get("#jv-ob-terms").attributes("aria-describedby").split(" ")).toContain(
			"jv-ob-terms-note"
		);
	});

	it("Details renders the required T&C checkbox; Pay no longer renders it", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		await flushPromises();
		expect(wrapper.find("#jv-ob-terms").exists()).toBe(true);

		wrapper.vm.state.step = "pay";
		await flushPromises();
		expect(wrapper.find("#jv-ob-terms").exists()).toBe(false);
	});

	it("Details' Continue is blocked until the required T&C box is ticked, with a visible inline error (not a toast)", async () => {
		// Not eligible for reconnect - keeps this on the normal Continue path
		// the T&C gate actually guards (item 5: reconnect is exempt).
		api.reconnectAvailable.mockResolvedValue({ eligible: false, needs_company: false });
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		wrapper.vm.state.email = "a@b.com";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.identityFromUser = true;
		fillRequiredBilling(wrapper);
		wrapper.vm.state.termsAccepted = false;
		await flushPromises();

		await wrapper.vm.onDetailsSubmit();
		await flushPromises();
		expect(wrapper.vm.state.step).toBe("details");
		expect(wrapper.vm.detailsFieldErrors.terms).toBeTruthy();
		expect(wrapper.text()).toContain(wrapper.vm.detailsFieldErrors.terms);
		expect(wrapper.get("#jv-ob-terms").attributes("aria-describedby")).toBe(
			"jv-ob-terms-note jv-ob-terms-err"
		);
		expect(toast.error).not.toHaveBeenCalled();

		wrapper.vm.state.termsAccepted = true;
		await flushPromises();
		await wrapper.vm.onDetailsSubmit();
		await flushPromises();
		expect(wrapper.vm.state.step).toBe("plan");
	});

	it("Details' Continue button is faded (disabled) until the T&C box is ticked", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.step = "details";
		await flushPromises();
		wrapper.vm.state.termsAccepted = false;
		await flushPromises();
		expect(wrapper.find('button[label="Continue"]').attributes("disabled")).toBeDefined();
		wrapper.vm.state.termsAccepted = true;
		await flushPromises();
		expect(wrapper.find('button[label="Continue"]').attributes("disabled")).toBeUndefined();
	});

	it("Pay stays disabled until the required T&C box is ticked", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.paymentProvider = "razorpay";
		wrapper.vm.state.termsAccepted = false;
		await flushPromises();
		expect(wrapper.vm.payDisabled).toBe(true);
		wrapper.vm.state.termsAccepted = true;
		await flushPromises();
		expect(wrapper.vm.payDisabled).toBe(false);
	});

	it("onPayClick refuses to start a signup until T&C is ticked, then sends terms_accepted:true", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.email = "a@b.com";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.planName = "pro";
		wrapper.vm.state.paymentProvider = "razorpay";
		wrapper.vm.state.termsAccepted = false;
		fillRequiredBilling(wrapper); // complete billing so this test exercises the T&C gate, not the completeness guard

		await wrapper.vm.onPayClick();
		expect(api.onboardingPaymentApi.startSignup).not.toHaveBeenCalled();

		wrapper.vm.state.termsAccepted = true;
		api.onboardingPaymentApi.startSignup.mockResolvedValue(
			ENVELOPE({
				code: "SIGNUP_VERIFICATION_REQUIRED",
				pending_verification: true,
				attempt_id: "att_1",
				generation: 0,
			})
		);
		await wrapper.vm.onPayClick();
		expect(api.onboardingPaymentApi.startSignup).toHaveBeenCalledWith(
			// contact_consent is granted BY the T&C acceptance (owner decision
			// 2026-08-14): the same click that sends terms_accepted sends it.
			expect.objectContaining({ terms_accepted: true, contact_consent: true }),
			expect.anything()
		);
	});
});

// The recovery/summary card's Reference row and the support-ticket body both show
// attemptId IN FULL now (owner decision), not the old `…`+last-6 mask.
describe("payment intent reference is shown in full, not masked", () => {
	it("intentRef, paySummaryRows and supportContext all carry the full attempt id", async () => {
		const longAttemptId = "att_2f9c8b17e4a1d3509b";
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_AUTHORIZED_PENDING_CONFIRM",
				attempt_id: longAttemptId,
				generation: 1,
			})
		);
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.pay.value).toBe(STATES.CONFIRM_REQUIRED);
		expect(wrapper.vm.pay.attemptId).toBe(longAttemptId);

		// Not truncated, no leading ellipsis - the whole id, unlike the old mask.
		expect(wrapper.vm.intentRef).toBe(longAttemptId);
		expect(wrapper.vm.intentRef).not.toContain("…");

		const refRow = wrapper.vm.paySummaryRows.find((r) => r.label === "Reference");
		expect(refRow?.value).toBe(longAttemptId);

		expect(wrapper.vm.supportContext).toContain(`Reference: ${longAttemptId}`);
	});
});

// jarvis onboarding-return-heal, fix 1: the FRESH-MOUNT return heal. `?pay=` on
// first paint only proves the pay page sent the customer back top-level - the
// passive hydrate (getOnboardingState) reads admin's last-known DB row, never
// asks the gateway. A fresh mount can never be CHECKOUT_OPEN (paymentMachine.js
// always initializes to REVIEW), so the in-memory RETURNED_FROM_CHECKOUT exit
// (usePaymentFlow.hydrate's own frozen-checkout branch) is unreachable here;
// these pin the mount-time active check (check_signup_payment_status) that
// covers this path instead, mirroring BillingPage.vue's run-healer-once shape.
describe("FRESH-MOUNT RETURN HEAL: a genuine top-level ?pay= return converges once", () => {
	function atSearch(search) {
		window.history.pushState(null, "", "/onboarding" + search);
	}
	afterEach(() => {
		window.history.pushState(null, "", "/onboarding");
	});

	it("runs check_signup_payment_status exactly once when a mid-flight signup exists", async () => {
		atSearch("?pay=failed");
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_CONFIRMATION_PENDING", attempt_id: "att_1", generation: 1 })
		);
		mountView();
		await flushPromises();
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalledTimes(1);
	});

	it("does NOT run the active check on an ordinary visit (no ?pay=)", async () => {
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_CONFIRMATION_PENDING", attempt_id: "att_1", generation: 1 })
		);
		mountView();
		await flushPromises();
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).not.toHaveBeenCalled();
	});

	it("does NOT run the active check when there is no mid-flight signup (day one)", async () => {
		atSearch("?pay=done");
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({ code: "BENCH_NO_SIGNUP_CONTEXT" })
		);
		mountView();
		await flushPromises();
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).not.toHaveBeenCalled();
	});

	it("a stale (lower-generation) active answer cannot repaint the newer passive state", async () => {
		atSearch("?pay=failed");
		// The passive hydrate already knows generation 5 for this attempt.
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_AUTHORIZED_PENDING_CONFIRM",
				attempt_id: "att_1",
				generation: 5,
			})
		);
		// A stale active answer carrying an OLDER generation of the same attempt -
		// the generation fence must drop it outright, never repainting backward.
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_DECLINED", attempt_id: "att_1", generation: 2 })
		);
		const wrapper = mountView();
		await flushPromises();
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalledTimes(1);
		expect(wrapper.vm.pay.value).toBe(STATES.CONFIRM_REQUIRED);
	});

	it("PAID stays a floor: no later active answer undoes it", async () => {
		atSearch("?pay=failed");
		// The passive hydrate already found the signup PAID.
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_ALREADY_ACTIVE", attempt_id: "att_1", generation: 2 })
		);
		// An ADVANCED-generation active answer (so the generation fence alone would
		// let it through) that would otherwise walk the machine back to a decline -
		// only the paid floor stops this one.
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_DECLINED", attempt_id: "att_1", generation: 3 })
		);
		const wrapper = mountView();
		await flushPromises();
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalledTimes(1);
		// PAID is a floor: the machine may keep climbing forward off it (the
		// paid->provisioning handoff fires on its own watcher), but the declined
		// answer must never have walked it back to FAILED_RETRYABLE.
		expect([STATES.PAID, STATES.PROVISIONING, STATES.PROVISIONING_DELAYED]).toContain(
			wrapper.vm.pay.value
		);
	});
});

// jarvis onboarding-return-heal, fix 2: PAYMENT_CONFIRMATION_PENDING / UNKNOWN
// used to do nothing on their own - every other wait in the wizard polls itself
// (provisioning 45x2s, readiness 40x3s). These pin the bounded auto-poll: a
// gentle interval, a hard ceiling with an honest stuck note, and a backoff on
// PAYMENT_CHECK_RATE_LIMITED instead of hammering through the server's cooldown.
describe("pending-payment auto-poll", () => {
	afterEach(() => {
		vi.useRealTimers();
	});

	it("auto-polls without a click and offers support within ~2 minutes", async () => {
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_CONFIRMATION_PENDING",
				attempt_id: "att_poll",
				generation: 1,
			})
		);
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_CONFIRMATION_PENDING",
				attempt_id: "att_poll",
				generation: 1,
			})
		);
		vi.useFakeTimers();
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.pay.value).toBe(STATES.UNKNOWN);
		// Nothing fires before the first tick - a fresh mount already ran its own
		// one-shot passive hydrate; the poll adds no immediate second call.
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).not.toHaveBeenCalled();

		// SUPPORT_AFTER_CHECKS is 2 (lowered from 4): two auto-polled ticks, no
		// manual click, and the existing support-offer machinery (noteStatusCheck)
		// picks them up the same way it counts a manual Check.
		await vi.advanceTimersByTimeAsync(15_000);
		await vi.advanceTimersByTimeAsync(15_000);

		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalledTimes(2);
		expect(wrapper.vm.pay.supportOffered).toBe(true);
	});

	it("stops at the ceiling and shows the honest stuck note, never a silent forever-spinner", async () => {
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_CONFIRMATION_PENDING",
				attempt_id: "att_poll",
				generation: 1,
			})
		);
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_CONFIRMATION_PENDING",
				attempt_id: "att_poll",
				generation: 1,
			})
		);
		vi.useFakeTimers();
		const wrapper = mountView();
		await flushPromises();

		await vi.advanceTimersByTimeAsync(8 * 15_000); // PENDING_CHECK_ATTEMPTS x interval

		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalledTimes(8);
		expect(wrapper.vm.pendingPollStuck).toBe(true);

		// The ceiling is a hard stop: more elapsed time fires no 9th check.
		await vi.advanceTimersByTimeAsync(60_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalledTimes(8);
	});

	it("backs off on a rate limit instead of polling straight through the cooldown", async () => {
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_CONFIRMATION_PENDING",
				attempt_id: "att_poll",
				generation: 1,
			})
		);
		api.onboardingPaymentApi.checkSignupPaymentStatus
			.mockResolvedValueOnce({
				status: 429,
				body: {
					message: {
						ok: false,
						error: { code: "PAYMENT_CHECK_RATE_LIMITED", retry_after_seconds: 40 },
						context: {},
					},
				},
			})
			.mockResolvedValue(
				ENVELOPE({
					code: "PAYMENT_CONFIRMATION_PENDING",
					attempt_id: "att_poll",
					generation: 1,
				})
			);
		vi.useFakeTimers();
		mountView();
		await flushPromises();

		// First tick (t=15s): rate-limited.
		await vi.advanceTimersByTimeAsync(15_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalledTimes(1);

		// The ordinary interval alone (t=30s) must NOT be enough - the server's
		// 40s cooldown from the 429 is still running.
		await vi.advanceTimersByTimeAsync(15_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalledTimes(1);

		// Once the cooldown has fully elapsed, the next attempt fires.
		await vi.advanceTimersByTimeAsync(40_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalledTimes(2);
	});

	it("stops when the customer leaves the Pay step - no late tick into a hidden step", async () => {
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_CONFIRMATION_PENDING",
				attempt_id: "att_poll",
				generation: 1,
			})
		);
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_CONFIRMATION_PENDING",
				attempt_id: "att_poll",
				generation: 1,
			})
		);
		vi.useFakeTimers();
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.state.step).toBe("pay");

		wrapper.vm.state.step = "details";
		await flushPromises();

		await vi.advanceTimersByTimeAsync(120_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).not.toHaveBeenCalled();
	});
});

// The panic-page fix: a customer who COMPLETED checkout (?pay=done) and lands on
// the coded PAYMENT_CONFIRMATION_PENDING wait (UNKNOWN) - because Razorpay's
// confirmation webhook lags the browser redirect by seconds - must see the calm
// "Confirming your payment / we're checking automatically" settling hold, NOT the
// alarming "We have not confirmed this payment / Check the status before doing
// anything else" recovery card, while the auto-poll works. The recovery card is
// reached only once the poll gives up (pendingPollStuck). The gate is the completed
// return, never UNKNOWN alone, so a failed/abandoned return still gets recovery.
const SETTLING_TEXT = "You've completed checkout";
const RECOVERY_PENDING_TEXT = "We have not confirmed this payment";
describe("post-checkout settling hold (calm wait, not the panic card)", () => {
	function atSearch(search) {
		window.history.pushState(null, "", "/onboarding" + search);
	}
	afterEach(() => {
		window.history.pushState(null, "", "/onboarding");
		vi.useRealTimers();
	});

	// A completed checkout whose webhook has not landed yet: both the passive
	// hydrate and the mount-time return-heal answer PENDING, so the machine settles
	// on UNKNOWN with proof-of-completion in hand.
	function pendingAfterDoneReturn() {
		atSearch("?pay=done");
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_CONFIRMATION_PENDING", attempt_id: "att_s", generation: 1 })
		);
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_CONFIRMATION_PENDING", attempt_id: "att_s", generation: 1 })
		);
	}

	it("shows the calm settling screen (not the panic card) after a completed checkout", async () => {
		pendingAfterDoneReturn();
		const wrapper = mountView();
		await flushPromises();

		expect(wrapper.vm.pay.value).toBe(STATES.UNKNOWN);
		expect(wrapper.vm.returnedFromCompletedCheckout).toBe(true);
		expect(wrapper.vm.showPaymentSettling).toBe(true);
		expect(wrapper.vm.showRecovery).toBe(false);
		expect(wrapper.text()).toContain(SETTLING_TEXT);
		expect(wrapper.text()).not.toContain(RECOVERY_PENDING_TEXT);
	});

	it("gates on the completed return: a ?pay=failed return still gets the recovery card", async () => {
		atSearch("?pay=failed");
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_CONFIRMATION_PENDING", attempt_id: "att_s", generation: 1 })
		);
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_CONFIRMATION_PENDING", attempt_id: "att_s", generation: 1 })
		);
		const wrapper = mountView();
		await flushPromises();

		expect(wrapper.vm.pay.value).toBe(STATES.UNKNOWN);
		expect(wrapper.vm.returnedFromCompletedCheckout).toBe(false);
		expect(wrapper.vm.showPaymentSettling).toBe(false);
		expect(wrapper.vm.showRecovery).toBe(true);
		expect(wrapper.text()).toContain(RECOVERY_PENDING_TEXT);
		expect(wrapper.text()).not.toContain(SETTLING_TEXT);
	});

	it("escalates to the recovery card once the auto-poll gives up (~2 min)", async () => {
		pendingAfterDoneReturn();
		vi.useFakeTimers();
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.showPaymentSettling).toBe(true);

		// Run the auto-poll to its ceiling: early 4s check + 15s x 7 ≈ 2 min.
		await vi.advanceTimersByTimeAsync(4_000 + 8 * 15_000);
		expect(wrapper.vm.pendingPollStuck).toBe(true);
		expect(wrapper.vm.showPaymentSettling).toBe(false);
		expect(wrapper.vm.showRecovery).toBe(true);
	});

	it("leaves the settling hold the moment the payment confirms (poll answers PAID)", async () => {
		atSearch("?pay=done");
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_CONFIRMATION_PENDING", attempt_id: "att_s", generation: 1 })
		);
		// Mount-time return-heal still pending; the first auto-poll tick finds it PAID.
		api.onboardingPaymentApi.checkSignupPaymentStatus
			.mockResolvedValueOnce(
				ENVELOPE({
					code: "PAYMENT_CONFIRMATION_PENDING",
					attempt_id: "att_s",
					generation: 1,
				})
			)
			.mockResolvedValue(
				ENVELOPE({ code: "PAYMENT_ALREADY_ACTIVE", attempt_id: "att_s", generation: 2 })
			);
		vi.useFakeTimers();
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.showPaymentSettling).toBe(true);

		await vi.advanceTimersByTimeAsync(4_000); // the early first re-check
		await flushPromises();
		expect(wrapper.vm.pay.value).not.toBe(STATES.UNKNOWN);
		expect(wrapper.vm.showPaymentSettling).toBe(false);
	});

	// Finding 3: the early 4s first re-check is scoped to the completed-checkout
	// case (a webhook expected within seconds). An in-app pending wait that never
	// left the page keeps the ordinary 15s first interval and does not hit the
	// rate-limited endpoint any sooner than before.
	it("re-checks early (~4s) on the first auto-poll tick after a completed checkout", async () => {
		pendingAfterDoneReturn();
		vi.useFakeTimers();
		mountView();
		await flushPromises();
		// The mount-time return-heal already fired one check; clear it so we are
		// measuring the auto-poll's own first tick.
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockClear();
		await vi.advanceTimersByTimeAsync(4_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalledTimes(1);
	});

	it("keeps the ordinary 15s first interval for an in-app pending wait (no completed checkout)", async () => {
		// No ?pay= return, so returnedFromCompletedCheckout stays false.
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_CONFIRMATION_PENDING", attempt_id: "att_s", generation: 1 })
		);
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(
			ENVELOPE({ code: "PAYMENT_CONFIRMATION_PENDING", attempt_id: "att_s", generation: 1 })
		);
		vi.useFakeTimers();
		mountView();
		await flushPromises();
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).not.toHaveBeenCalled();
		// 4s must NOT be enough for the first tick here (unlike the checkout-return case).
		await vi.advanceTimersByTimeAsync(4_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).not.toHaveBeenCalled();
		// The ordinary 15s interval fires it.
		await vi.advanceTimersByTimeAsync(11_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalledTimes(1);
	});

	// The primary production path: the ₹0 auto-pay authorization lands on
	// PAYMENT_AUTHORIZED_PENDING_CONFIRM (S.CONFIRM_REQUIRED) while the bank confirms the
	// e-NACH mandate. The calm hold + auto-poll must cover this state too, not just the
	// webhook-lag one - otherwise a customer who just authorized sees the recovery card's
	// "Check payment status / Contact support / nothing has changed yet" chrome.
	const AUTHORIZED_CALM = "we've got it from here";
	const AUTHORIZED_RECOVERY = "We are watching for it";
	// The auto-pay mandate authorization returns ?pay=PENDING, not ?pay=done - the admin
	// pay page (billing/checkout/shell.py outcomeFor) emits `pending` for the "authorized,
	// awaiting confirmation" (next_step poll/contact_support) case. Gating the calm hold on
	// `done` alone silently missed this whole path; these tests pin the pending return.
	function mandatePendingReturn() {
		atSearch("?pay=pending");
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_AUTHORIZED_PENDING_CONFIRM",
				attempt_id: "att_m",
				generation: 1,
			})
		);
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_AUTHORIZED_PENDING_CONFIRM",
				attempt_id: "att_m",
				generation: 1,
			})
		);
	}

	it("shows the calm 'authorized' screen (not the recovery card) for a pending auto-pay mandate", async () => {
		mandatePendingReturn();
		const wrapper = mountView();
		await flushPromises();

		expect(wrapper.vm.pay.value).toBe(STATES.CONFIRM_REQUIRED);
		expect(wrapper.vm.showPaymentSettling).toBe(true);
		expect(wrapper.vm.showRecovery).toBe(false);
		expect(wrapper.text()).toContain("Your payment is authorized");
		expect(wrapper.text()).toContain(AUTHORIZED_CALM);
		// The recovery card's own body / Contact-support chrome must NOT be showing.
		expect(wrapper.text()).not.toContain(AUTHORIZED_RECOVERY);
	});

	it("a pending mandate WITHOUT a completed return still gets the recovery card", async () => {
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_AUTHORIZED_PENDING_CONFIRM",
				attempt_id: "att_m",
				generation: 1,
			})
		);
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(
			ENVELOPE({
				code: "PAYMENT_AUTHORIZED_PENDING_CONFIRM",
				attempt_id: "att_m",
				generation: 1,
			})
		);
		const wrapper = mountView();
		await flushPromises();

		expect(wrapper.vm.pay.value).toBe(STATES.CONFIRM_REQUIRED);
		expect(wrapper.vm.showPaymentSettling).toBe(false);
		expect(wrapper.vm.showRecovery).toBe(true);
		expect(wrapper.text()).toContain(AUTHORIZED_RECOVERY);
		expect(wrapper.text()).not.toContain(AUTHORIZED_CALM);
	});

	it("escalates the mandate wait to the recovery card once the auto-poll gives up", async () => {
		mandatePendingReturn();
		vi.useFakeTimers();
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.showPaymentSettling).toBe(true);

		await vi.advanceTimersByTimeAsync(4_000 + 8 * 15_000);
		expect(wrapper.vm.pendingPollStuck).toBe(true);
		expect(wrapper.vm.showPaymentSettling).toBe(false);
		expect(wrapper.vm.showRecovery).toBe(true);
		expect(wrapper.text()).toContain(AUTHORIZED_RECOVERY);
	});

	// The regression that stranded a customer on the calm spinner for ~15 min: the
	// server rate-limits the status check, so the auto-poll's 8-check ceiling
	// (pendingPollStuck) may never fire in a reasonable time. The calm hold MUST still
	// escalate on a hard ~2 min wall-clock so the customer always gets the manual
	// "Check payment status" button. Here every check is rate-limited with a long
	// cooldown, so the poll makes no progress - pendingPollStuck can NOT be the escape.
	it("escalates on the ~2 min wall-clock even when the auto-poll is stalled by rate-limit cooldowns", async () => {
		mandatePendingReturn();
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue({
			status: 429,
			body: {
				message: {
					ok: false,
					error: { code: "PAYMENT_CHECK_RATE_LIMITED", retry_after_seconds: 300 },
					context: {},
				},
			},
		});
		vi.useFakeTimers();
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.showPaymentSettling).toBe(true);
		expect(wrapper.vm.pendingPollStuck).toBe(false);

		// Just before the ceiling: still the calm hold.
		await vi.advanceTimersByTimeAsync(118_000);
		expect(wrapper.vm.showPaymentSettling).toBe(true);

		// Past the ceiling: escalated to the recovery card WITHOUT pendingPollStuck ever
		// firing - the wall-clock deadline is the escape, exactly as the fix intends.
		await vi.advanceTimersByTimeAsync(4_000);
		expect(wrapper.vm.pendingPollStuck).toBe(false);
		expect(wrapper.vm.showPaymentSettling).toBe(false);
		expect(wrapper.vm.showRecovery).toBe(true);
	});
});

// Review P2: changing Country must clear a state/region entered for the old country.
// stateError accepts any non-empty region for a non-India country, so a leftover Indian
// state (e.g. "United States / Tamil Nadu") would otherwise pass and be invoiced.
describe("changing country clears a stale state/region", () => {
	it("India -> foreign clears the Indian state and its error", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.billing.setUserValue("state", "Tamil Nadu");
		wrapper.vm.detailsFieldErrors.state = "stale error";
		wrapper.vm.onCountryChange("United States");
		expect(wrapper.vm.billing.fields.country.value).toBe("United States");
		expect(wrapper.vm.billing.fields.state.value).toBe("");
		expect(wrapper.vm.detailsFieldErrors.state).toBe("");
	});

	it("re-selecting the same country leaves the state untouched", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.billing.setUserValue("state", "Tamil Nadu");
		wrapper.vm.onCountryChange("India"); // country already defaults to India
		expect(wrapper.vm.billing.fields.state.value).toBe("Tamil Nadu");
	});
});

// Review P2: a resumed session can land directly on Review & Pay with a pre-change saved
// state that never collected address/city/state/pincode. onPayClick must run the same
// completeness guard as onDetailsSubmit and bounce back to Details, not submit.
describe("resumed Pay enforces billing completeness", () => {
	it("onPayClick with incomplete billing bounces to Details with per-field errors", async () => {
		const wrapper = mountView();
		await flushPromises();
		wrapper.vm.state.planName = "standard";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.state.email = "acme@example.com";
		wrapper.vm.state.termsAccepted = true;
		// Only contact present; address / city / state / pincode missing (the pre-change shape).
		wrapper.vm.billing.setUserValue("contact", "+91 98765 43210");
		wrapper.vm.state.step = "pay";
		await wrapper.vm.onPayClick();
		expect(wrapper.vm.state.step).toBe("details");
		expect(wrapper.vm.detailsFieldErrors.address).toBeTruthy();
		expect(wrapper.vm.detailsFieldErrors.city).toBeTruthy();
		expect(wrapper.vm.detailsFieldErrors.state).toBeTruthy();
		expect(wrapper.vm.detailsFieldErrors.pincode).toBeTruthy();
	});
});

// Review P1: countryError must reject a restored/defaulted value that isn't a real Country
// (it never passed through the select), while normalising a known alias.
describe("country validation rejects a non-canonical value", () => {
	it("flags the old literal 'Other' and an unknown country; accepts a real name + alias", async () => {
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.countryError("Other")).toBeTruthy();
		expect(wrapper.vm.countryError("Nowhereland")).toBeTruthy();
		expect(wrapper.vm.countryError("")).toBeTruthy();
		expect(wrapper.vm.countryError("India")).toBe("");
		expect(wrapper.vm.countryError("Turkey")).toBe(""); // alias normalises to Türkiye
	});
});

describe("Address consistency: State <-> Pincode <-> GSTIN (India)", () => {
	it("blocks Continue and flags the pincode when it doesn't match the state", () => {
		const wrapper = mountView();
		fillRequiredBilling(wrapper);
		wrapper.vm.billing.setUserValue("state", "Maharashtra");
		wrapper.vm.billing.setUserValue("pincode", "638108"); // a Tamil Nadu PIN
		expect(wrapper.vm.billingDetailsInvalid()).toBe(true);
		expect(wrapper.vm.detailsFieldErrors.pincode).toMatch(/postal code/i);
	});

	it("clears once the pincode matches the state", () => {
		const wrapper = mountView();
		fillRequiredBilling(wrapper);
		// the address inconsistency must be the ONLY thing blocking, so satisfy email + company too
		wrapper.vm.state.email = "test@acme.com";
		wrapper.vm.state.company = "Acme";
		wrapper.vm.billing.setUserValue("state", "Maharashtra");
		wrapper.vm.billing.setUserValue("pincode", "638108");
		expect(wrapper.vm.billingDetailsInvalid()).toBe(true);
		expect(wrapper.vm.detailsFieldErrors.pincode).toMatch(/postal code/i);
		wrapper.vm.billing.setUserValue("pincode", "400001"); // a Maharashtra PIN
		expect(wrapper.vm.billingDetailsInvalid()).toBe(false);
		expect(wrapper.vm.detailsFieldErrors.pincode).toBe("");
	});

	it("clears the India-only pincode message when the country switches overseas", () => {
		const wrapper = mountView();
		fillRequiredBilling(wrapper);
		wrapper.vm.billing.setUserValue("state", "Maharashtra");
		wrapper.vm.billing.setUserValue("pincode", "638108");
		wrapper.vm.touchPincodeField();
		expect(wrapper.vm.detailsFieldErrors.pincode).toMatch(/postal code/i);
		wrapper.vm.onCountryChange("United States"); // overseas -> the India-specific check no longer applies
		expect(wrapper.vm.detailsFieldErrors.pincode).toBe("");
	});

	it("flags the GSTIN when its state code disagrees with the selected state", () => {
		const wrapper = mountView();
		fillRequiredBilling(wrapper);
		wrapper.vm.billing.setUserValue("state", "Karnataka");
		wrapper.vm.billing.setUserValue("pincode", "560001"); // Karnataka PIN (consistent with the state)
		wrapper.vm.billing.setUserValue("gstin", "33ABCDE1234F1Z7"); // Tamil Nadu GSTIN -> mismatch
		expect(wrapper.vm.billingDetailsInvalid()).toBe(true);
		expect(wrapper.vm.detailsFieldErrors.gstin).toMatch(/GSTIN/i);
	});
});

// ---------------------------------------------------------------------------
// Private network: the Network step (design: private-network-onboarding §3).
// ---------------------------------------------------------------------------
const buttonByLabel = (w, label) =>
	w.findAll("button").find((b) => b.attributes("label") === label);

// What the bench reports once the private setup is done (the saved address is 8.8.8.8).
const privateStatus = (over = {}) => ({
	host_public: false,
	admin_reachable: null,
	network_mode: "private",
	public_address: "https://8.8.8.8",
	test_mode: false,
	...over,
});

const PRIVATE_APIS = () => [
	api.networkStatus,
	api.privateSetupTargets,
	api.checkAdminConnection,
	api.savePublicAddress,
	api.reserveHost,
	api.startConnectionTest,
	api.connectionTestStatus,
];

describe("a public bench is untouched by the private-network code", () => {
	it("mounts on the intro tour and calls no private-network api function", async () => {
		const wrapper = mountView();
		await flushPromises();
		expect(wrapper.vm.state.step).toBe("intro");
		for (const fn of PRIVATE_APIS()) expect(fn).not.toHaveBeenCalled();
		expect(wrapper.vm.RAIL.map((r) => r.label)).toEqual(["Details", "Plan", "Pay", "Connect"]);
	});
});

describe("private network: the Network step replaces the dead-end host block", () => {
	beforeEach(() => {
		window.jarvis_public_host_ok = false;
		delete window.jarvis_network_mode;
	});
	afterEach(() => {
		delete window.jarvis_public_host_ok;
		delete window.jarvis_network_mode;
	});

	it("opens on the Network step with the private-network choice and no admin address", async () => {
		const w = mountView();
		await flushPromises();
		expect(w.vm.state.step).toBe("network");
		expect(w.text()).toContain("This site is on a private network");
		expect(w.text()).not.toContain("Setup isn't available on this address");
		expect(api.networkStatus).toHaveBeenCalledTimes(1);
		// The Jarvis setup server's address stays out until the customer picks the option.
		expect(api.privateSetupTargets).not.toHaveBeenCalled();
		expect(api.checkAdminConnection).not.toHaveBeenCalled();
		expect(w.html()).not.toContain("fleet.klerk.in");
		expect(w.html()).not.toContain("178.104.214.114");
	});

	it("the rail has five segments with Network first and active", async () => {
		const w = mountView();
		await flushPromises();
		expect(w.vm.RAIL.map((r) => r.label)).toEqual([
			"Network",
			"Details",
			"Plan",
			"Pay",
			"Connect",
		]);
		expect(w.vm.railIndex).toBe(0);
	});

	it("says so when Jarvis cannot be reached from this site", async () => {
		api.networkStatus.mockResolvedValueOnce({
			host_public: false,
			admin_reachable: false,
			network_mode: "",
			public_address: "",
			test_mode: false,
		});
		const w = mountView();
		await flushPromises();
		expect(w.text()).toContain("We can't reach Jarvis from this site");
		expect(w.text()).not.toContain("This site is on a private network");
	});

	it("choosing the public option explains it and offers a reload, not Continue", async () => {
		const w = mountView();
		await flushPromises();
		w.vm.net.pickOption("public");
		await flushPromises();
		expect(w.text()).toContain(
			"Ask your administrator to set a public host name for this site"
		);
		expect(buttonByLabel(w, "Reload page")).toBeTruthy();
		expect(buttonByLabel(w, "Continue")).toBeFalsy();
	});

	it("Continue fetches the Jarvis setup server's address and shows the rule", async () => {
		const w = mountView();
		await flushPromises();
		await buttonByLabel(w, "Continue").trigger("click");
		await flushPromises();
		expect(w.vm.net.state.screen).toBe("allow_admin");
		expect(api.privateSetupTargets).toHaveBeenCalledTimes(1);
		expect(w.text()).toContain("Allow the Jarvis setup server");
		expect(w.text()).toContain("178.104.214.114");
		expect(w.text()).toContain("fleet.klerk.in");
		expect(w.text()).toContain("TCP 443 (HTTPS)");
		expect(buttonByLabel(w, "Copy rule")).toBeTruthy();
	});

	it("the setup server rule names the port the bench sent", async () => {
		api.privateSetupTargets.mockResolvedValueOnce({
			admin_host: "fleet.klerk.in",
			admin_ips: ["178.104.214.114"],
			port: 8443,
			scheme: "https",
		});
		const w = mountView();
		await flushPromises();
		await buttonByLabel(w, "Continue").trigger("click");
		await flushPromises();
		expect(w.text()).toContain("TCP 8443 (HTTPS)");
		expect(w.text()).not.toContain("TCP 443");
	});

	it("Check connection, then Continue, lands on the public address screen pre-filled", async () => {
		const w = mountView();
		await flushPromises();
		await buttonByLabel(w, "Continue").trigger("click");
		await flushPromises();
		await buttonByLabel(w, "Check connection").trigger("click");
		await flushPromises();
		expect(api.checkAdminConnection).toHaveBeenCalledTimes(1);
		expect(w.find('banner-stub[title="Connected"]').exists()).toBe(true);
		await buttonByLabel(w, "Continue").trigger("click");
		await flushPromises();
		expect(w.vm.net.state.screen).toBe("address");
		expect(w.vm.net.state.draft).toBe("https://8.8.8.8");
		expect(w.text()).toContain("Your public address");
		expect(w.text()).toContain("Detected from your connection:");
		expect(w.text()).toContain("This address must");
	});

	it("a connection that cannot reach Jarvis keeps the customer here with the retry copy", async () => {
		api.checkAdminConnection.mockResolvedValueOnce({
			reachable: false,
			enabled: false,
			caller_ip: "",
		});
		const w = mountView();
		await flushPromises();
		await buttonByLabel(w, "Continue").trigger("click");
		await flushPromises();
		await buttonByLabel(w, "Check connection").trigger("click");
		await flushPromises();
		expect(
			w.find('banner-stub[title="Still can\'t reach the Jarvis setup server"]').exists()
		).toBe(true);
		expect(buttonByLabel(w, "Check again")).toBeTruthy();
		expect(buttonByLabel(w, "Continue")).toBeFalsy();
	});

	it("private setup switched off says it isn't available yet", async () => {
		api.checkAdminConnection.mockResolvedValueOnce({
			reachable: true,
			enabled: false,
			caller_ip: "",
		});
		const w = mountView();
		await flushPromises();
		await buttonByLabel(w, "Continue").trigger("click");
		await flushPromises();
		await buttonByLabel(w, "Check connection").trigger("click");
		await flushPromises();
		expect(
			w
				.find(
					'banner-stub[message="Private network setup isn\'t available yet. Contact support."]'
				)
				.exists()
		).toBe(true);
	});

	it("saving the address moves on to Details", async () => {
		const w = mountView();
		await flushPromises();
		w.vm.net.openAddress();
		w.vm.net.state.draft = "https://erp.example.com";
		await flushPromises();
		await buttonByLabel(w, "Continue").trigger("click");
		await flushPromises();
		expect(api.savePublicAddress).toHaveBeenCalledWith("https://erp.example.com");
		expect(w.vm.state.step).toBe("details");
		expect(w.vm.privateComplete).toBe(true);
	});

	it("a bad address disables Continue and shows why", async () => {
		const w = mountView();
		await flushPromises();
		w.vm.net.openAddress();
		w.vm.net.state.draft = "http://erp.example.com";
		await flushPromises();
		expect(w.text()).toContain("Use an https:// address. Plain HTTP is not allowed.");
		expect(buttonByLabel(w, "Continue").attributes("disabled")).toBeDefined();
	});

	it("a bench with no usable host cannot be walked past the Network step", async () => {
		const w = mountView();
		await flushPromises();
		w.vm.state.step = "plan";
		await flushPromises();
		expect(w.vm.state.step).toBe("network");
	});
});

describe("private network: a finished setup (reload mid-onboarding)", () => {
	beforeEach(() => {
		window.jarvis_public_host_ok = false;
		window.jarvis_network_mode = "private";
		api.networkStatus.mockResolvedValueOnce(privateStatus());
	});
	afterEach(() => {
		delete window.jarvis_public_host_ok;
		delete window.jarvis_network_mode;
	});

	it("opens on the intro tour with the five-segment rail and knows its address", async () => {
		const w = mountView();
		await flushPromises();
		expect(w.vm.state.step).toBe("intro");
		expect(w.vm.RAIL.length).toBe(5);
		expect(w.vm.net.state.publicAddress).toBe("https://8.8.8.8");
		expect(w.vm.onboardingHostOk).toBe(true);
	});

	it("the tour skips the Network step, and Back from Details reopens the address screen", async () => {
		const w = mountView();
		await flushPromises();
		w.vm.startWizard();
		expect(w.vm.state.step).toBe("details");
		w.vm.goBack();
		expect(w.vm.state.step).toBe("network");
		expect(w.vm.net.state.screen).toBe("address");
		expect(w.vm.net.state.draft).toBe("https://8.8.8.8");
		// Already confirmed: no Back to a screen that no longer applies.
		expect(w.findAll("button.ob-back").length).toBe(0);
	});
});

describe("private network: Review & pay", () => {
	beforeEach(() => {
		window.jarvis_public_host_ok = false;
		window.jarvis_network_mode = "private";
	});
	afterEach(() => {
		delete window.jarvis_public_host_ok;
		delete window.jarvis_network_mode;
	});

	async function atReview() {
		api.networkStatus.mockResolvedValueOnce(privateStatus());
		const w = mountView();
		await flushPromises();
		w.vm.state.step = "pay";
		w.vm.state.planName = "pro";
		w.vm.state.termsAccepted = true;
		await flushPromises();
		return w;
	}

	const signup = { email: "a@b.com", company: "Acme", plan: "pro", provider: "razorpay" };
	const refuseWith = (code, message = "m") =>
		api.onboardingPaymentApi.startSignup.mockResolvedValue({
			status: 417,
			body: { exc_type: "ValidationError", error: { code, message, recovery: "retry" } },
		});

	it("shows the Network row, the one-more-step notice and a Continue button", async () => {
		const w = await atReview();
		expect(w.text()).toContain("Network");
		expect(w.text()).toContain("Private, via https://8.8.8.8");
		expect(w.text()).toContain(
			"Confirm the details below. We'll email you a confirmation link before anything is charged."
		);
		expect(
			w.find('banner-stub[title="One more step before payment"]').attributes("message")
		).toBe(
			"After you confirm your email, we'll show the address of your Jarvis server. Your network team allows it, and we test the connection. You pay only after the test passes."
		);
		expect(
			w.find('banner-stub[title="One more step before payment"]').attributes("type")
		).toBe("info");
		expect(buttonByLabel(w, "Continue")).toBeTruthy();
		expect(buttonByLabel(w, "Continue to payment")).toBeFalsy();
	});

	it("does not flash an empty 'Private, via' row while the saved address is still loading", async () => {
		let release;
		api.networkStatus.mockImplementationOnce(() => new Promise((r) => (release = r)));
		const w = mountView();
		await flushPromises();
		w.vm.state.step = "pay";
		w.vm.state.planName = "pro";
		await flushPromises();
		expect(w.text()).not.toContain("Private, via");
		release(privateStatus());
		await flushPromises();
		expect(w.text()).toContain("Private, via https://8.8.8.8");
	});

	it("accepts a completed private setup where a public host would have been required", async () => {
		const w = await atReview();
		expect(w.vm.onboardingHostOk).toBe(true);
		expect(w.vm.payDisabled).toBe(false);
	});

	it("an incomplete private setup still cannot pay", async () => {
		delete window.jarvis_network_mode; // the default networkStatus answer reports no setup
		const w = mountView();
		await flushPromises();
		expect(w.vm.onboardingHostOk).toBe(false);
		expect(w.vm.payDisabled).toBe(true);
	});

	it("a refusal of the address at signup offers 'Change your address' and walks back to it", async () => {
		refuseWith("PRIVATE_ADDRESS_TAKEN", "That address already belongs to another account.");
		const w = await atReview();
		await w.vm.flow.submitReview(signup);
		expect(w.vm.pay.code).toBe("PRIVATE_ADDRESS_TAKEN");
		expect(w.vm.pay.value).toBe(STATES.FAILED_RETRYABLE);
		await flushPromises();
		expect(buttonByLabel(w, "Change your address")).toBeTruthy();
		expect(w.text()).toContain("That address already belongs to another account.");
		await w.vm.onPayAction(ACTIONS.RESTART);
		await flushPromises();
		expect(w.vm.state.step).toBe("network");
		expect(w.vm.net.state.screen).toBe("address");
		expect(w.vm.net.state.draft).toBe("https://8.8.8.8");
	});

	it("'disabled' offers support only", async () => {
		refuseWith("PRIVATE_NETWORK_DISABLED");
		const w = await atReview();
		await w.vm.flow.submitReview(signup);
		await flushPromises();
		expect(w.vm.pay.value).toBe(STATES.FAILED_TERMINAL);
		expect(w.vm.payCopy.headline).toBe("Private network setup isn't available yet.");
		expect(buttonByLabel(w, "Change your address")).toBeFalsy();
	});

	it("an unreachable or rate-limited gate reads as setup copy, not payment-service copy", async () => {
		for (const [code, headline] of [
			["BENCH_ADMIN_UNREACHABLE", "We can't reach Jarvis right now."],
			["BENCH_RATE_LIMITED", "Too many attempts."],
		]) {
			refuseWith(code);
			const w = await atReview();
			await w.vm.flow.submitReview(signup);
			await flushPromises();
			expect(w.vm.pay.code).toBe(code);
			expect(w.vm.payCopy.headline).toBe(headline);
			expect(w.text()).not.toContain("payment service");
		}
	});

	it("an unknown refusal code still renders the generic copy, never blank", async () => {
		refuseWith("SOMETHING_NEW");
		const w = await atReview();
		await w.vm.flow.submitReview(signup);
		await flushPromises();
		expect(w.vm.payCopy.headline).toBeTruthy();
		expect(w.vm.payCopy.body).toBeTruthy();
	});
});

describe("a public bench's Review & pay is unchanged", () => {
	it("has no Network row, no notice and the original CTA", async () => {
		const w = mountView();
		await flushPromises();
		w.vm.state.step = "pay";
		w.vm.state.planName = "pro";
		await flushPromises();
		expect(w.text()).not.toContain("Private, via");
		expect(w.find('banner-stub[title="One more step before payment"]').exists()).toBe(false);
		expect(buttonByLabel(w, "Continue to payment")).toBeTruthy();
		expect(w.text()).toContain("Confirm the details below. You'll complete payment securely.");
		w.vm.state.termsAccepted = true;
		w.vm.state.paymentProvider = "razorpay";
		await flushPromises();
		expect(w.vm.payDisabled).toBe(false);
	});

	it("onPayClick proceeds to start the signup on a public bench", async () => {
		const w = mountView();
		await flushPromises();
		w.vm.state.email = "a@b.com";
		w.vm.state.company = "Acme";
		w.vm.state.planName = "pro";
		w.vm.state.paymentProvider = "razorpay";
		w.vm.state.termsAccepted = true;
		fillRequiredBilling(w);
		api.onboardingPaymentApi.startSignup.mockResolvedValue(
			ENVELOPE({
				code: "SIGNUP_VERIFICATION_REQUIRED",
				pending_verification: true,
				attempt_id: "att_1",
				generation: 0,
			})
		);
		await w.vm.onPayClick();
		expect(api.onboardingPaymentApi.startSignup).toHaveBeenCalledTimes(1);
	});

	it("a public bench keeps payment-service copy for an unreachable gate", async () => {
		api.onboardingPaymentApi.startSignup.mockResolvedValue({
			status: 417,
			body: {
				exc_type: "ValidationError",
				error: { code: "BENCH_ADMIN_UNREACHABLE", message: "m", recovery: "retry" },
			},
		});
		const w = mountView();
		await flushPromises();
		w.vm.state.step = "pay";
		w.vm.state.planName = "pro";
		await flushPromises();
		await w.vm.flow.submitReview({
			email: "a@b.com",
			company: "Acme",
			plan: "pro",
			provider: "razorpay",
		});
		await flushPromises();
		expect(w.vm.payCopy.headline).toBe("We could not reach the payment service.");
	});
});

describe("private network: Network step plumbing", () => {
	beforeEach(() => {
		window.jarvis_public_host_ok = false;
		delete window.jarvis_network_mode;
	});
	afterEach(() => {
		delete window.jarvis_public_host_ok;
		delete window.jarvis_network_mode;
	});

	it("the address field links its error only when one exists", async () => {
		const w = mountView();
		await flushPromises();
		w.vm.net.openAddress();
		await flushPromises();
		const field = () => w.find('input[placeholder="https://erp.example.com"]');
		w.vm.net.state.draft = "";
		w.vm.net.state.draftTouched = false;
		await flushPromises();
		expect(field().attributes("aria-describedby")).toBeUndefined();
		w.vm.net.state.draft = "http://erp.example.com";
		w.vm.net.state.draftTouched = true;
		await flushPromises();
		expect(field().attributes("aria-describedby")).toBe("jv-ob-addr-err");
	});

	it("disposes the composable when leaving the Network step and on unmount", async () => {
		const w = mountView();
		await flushPromises();
		const spy = vi.spyOn(w.vm.net, "dispose");
		w.vm.state.step = "network";
		await flushPromises();
		expect(spy).not.toHaveBeenCalled();
		w.vm.net.state.mode = "private";
		w.vm.state.step = "details";
		await flushPromises();
		expect(spy).toHaveBeenCalledTimes(1); // the step-leave call, before any unmount
		w.unmount();
	});

	it("a locked address shows the bench sentence with a Contact support action", async () => {
		const sentence = "The address can't be changed after sign-up. Contact support.";
		api.savePublicAddress.mockResolvedValueOnce({
			ok: false,
			code: "PRIVATE_ADDRESS_LOCKED",
			message: sentence,
		});
		const w = mountView();
		await flushPromises();
		w.vm.state.step = "network";
		w.vm.net.openAddress();
		w.vm.net.state.draft = "https://erp.example.com";
		await flushPromises();
		expect(buttonByLabel(w, "Contact support")).toBeFalsy();
		await w.vm.onNetworkContinue();
		await flushPromises();
		expect(w.text()).toContain(sentence);
		expect(buttonByLabel(w, "Contact support")).toBeTruthy();
		await buttonByLabel(w, "Contact support").trigger("click");
		expect(w.vm.supportOpen).toBe(true);
	});

	it("a locally invalid address never calls the API", async () => {
		const w = mountView();
		await flushPromises();
		w.vm.net.state.draft = "http://erp.example.com";
		await w.vm.onNetworkContinue();
		expect(api.savePublicAddress).not.toHaveBeenCalled();
		expect(w.vm.net.state.draftTouched).toBe(true);
	});
});

describe("private network: allow the held server, then test, then pay", () => {
	const PAYABLE = () =>
		ENVELOPE({
			code: "PAYMENT_PAGE_REDIRECT",
			attempt_id: "att_1",
			generation: 1,
			payment_provider: "razorpay",
			pay_page_token: "tok_1",
			pay_origin: "https://fleet.klerk.in",
			pay_origin_attested: true,
			can_check_status: true,
			email: "owner@acme.example.com",
			company: "Acme",
		});
	let assign;
	let realLocation;

	beforeEach(() => {
		window.jarvis_public_host_ok = false;
		window.jarvis_network_mode = "private";
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(PAYABLE());
		assign = vi.fn();
		realLocation = window.location;
		Object.defineProperty(window, "location", {
			configurable: true,
			value: { ...realLocation, assign },
		});
	});
	afterEach(() => {
		Object.defineProperty(window, "location", { configurable: true, value: realLocation });
		delete window.jarvis_public_host_ok;
		delete window.jarvis_network_mode;
		vi.useRealTimers();
	});

	async function atAllowServer() {
		api.networkStatus.mockResolvedValueOnce(privateStatus());
		const w = mountView();
		await flushPromises();
		return w;
	}

	it("replaces the recovery card once the email is confirmed, and reserves the held server", async () => {
		const w = await atAllowServer();
		expect(w.vm.state.step).toBe("pay");
		expect(w.vm.showPrivateServerStep).toBe(true);
		expect(api.reserveHost).toHaveBeenCalledTimes(1);
		const text = w.text();
		expect(text).toContain("Allow your Jarvis server");
		expect(text).toContain("Rules for your network team");
		expect(text).toContain("198.51.100.27");
		expect(text).toContain("8.8.8.8");
		expect(text).toContain("your public address");
		expect(text).toContain(
			"Allow only this address. Don't open port 443 to everyone. We hold this server for you for 3 days."
		);
		expect(buttonByLabel(w, "Test connection")).toBeTruthy();
		expect(buttonByLabel(w, "Continue to payment")).toBeFalsy();
		expect(w.vm.pay.value).not.toBe(STATES.CHECKOUT_OPEN);
		expect(assign).not.toHaveBeenCalled();
	});

	it("the rules and the warning name the ports of the saved address and the reach URL", async () => {
		api.networkStatus.mockResolvedValueOnce(
			privateStatus({ public_address: "https://erp.acme.com:8443" })
		);
		api.reserveHost.mockResolvedValueOnce({
			ok: true,
			host_ip: "198.51.100.27",
			reach_url: "http://127.0.0.1:18810/",
			hold_until: "2026-10-18 10:00:00",
		});
		const w = mountView();
		await flushPromises();
		const text = w.text();
		expect(text).toContain("TCP 8443");
		expect(text).toContain("TCP 18810");
		expect(text).not.toContain("TCP 443");
		expect(text).toContain("Don't open port 8443 to everyone");
	});

	it("a blank saved address shows a retry card, no Test and no dead Continue", async () => {
		api.networkStatus.mockResolvedValueOnce(
			privateStatus({ network_mode: "", public_address: "" })
		);
		const w = mountView();
		await flushPromises();
		expect(w.vm.showPrivateServerStep).toBe(true);
		const card = w.find('banner-stub[title="Contact support"]');
		expect(card.attributes("message")).toBe(
			"We couldn't get your network address. Try again, or contact support."
		);
		expect(buttonByLabel(w, "Test connection")).toBeFalsy();
		expect(buttonByLabel(w, "Continue to payment")).toBeFalsy();
		expect(buttonByLabel(w, "Contact support")).toBeTruthy();
		// Try again re-reads the address and the hold; once the address is back the rules show.
		api.networkStatus.mockResolvedValueOnce(privateStatus());
		const holds = api.reserveHost.mock.calls.length;
		await buttonByLabel(w, "Try again").trigger("click");
		await flushPromises();
		expect(api.reserveHost.mock.calls.length).toBe(holds + 1);
		expect(w.text()).toContain("Rules for your network team");
		expect(buttonByLabel(w, "Test connection")).toBeTruthy();
	});

	it("markCleared with a blank address or hold is a no-op and Continue does not navigate", async () => {
		const w = await atAllowServer();
		w.vm.net.state.publicAddress = "";
		expect(w.vm.net.markCleared()).toBe(false);
		expect(window.sessionStorage.getItem("jvpriv:cleared")).toBeNull();
		w.vm.onPrivateContinue();
		expect(assign).not.toHaveBeenCalled();
	});

	it("does not poll the rate-limited provider check while the customer edits a firewall", async () => {
		vi.useFakeTimers();
		const w = await atAllowServer();
		await vi.advanceTimersByTimeAsync(20_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).not.toHaveBeenCalled();
		expect(w.vm.pendingPollStuck).toBe(false);
	});

	it("both tests passing shows Continue to payment, which clears the hold and leaves for checkout", async () => {
		const w = await atAllowServer();
		await buttonByLabel(w, "Test connection").trigger("click");
		await flushPromises();
		expect(api.startConnectionTest).toHaveBeenCalledTimes(1);
		expect(w.find('banner-stub[title="Connection OK"]').exists()).toBe(true);
		expect(buttonByLabel(w, "Test connection")).toBeFalsy();
		await buttonByLabel(w, "Continue to payment").trigger("click");
		await flushPromises();
		expect(w.vm.net.state.cleared).toBe(true);
		expect(window.sessionStorage.getItem("jvpriv:cleared")).toBe(
			"198.51.100.27|https://8.8.8.8"
		);
		expect(assign).toHaveBeenCalledWith("https://fleet.klerk.in/jarvis-checkout#t=tok_1");
	});

	it("an unreachable public address keeps the customer here with the inbound hint and Test again", async () => {
		api.connectionTestStatus.mockResolvedValueOnce({
			ok: true,
			status: "Unreachable",
			reason: "timeout",
			checked_at: "",
		});
		const w = await atAllowServer();
		await buttonByLabel(w, "Test connection").trigger("click");
		await flushPromises();
		expect(
			w
				.find('banner-stub[title="We couldn’t reach your public address"]')
				.attributes("message")
		).toBe(
			"Check the inbound rule: allow TCP 443 from 198.51.100.27 to 8.8.8.8. New rules can take a few minutes to apply."
		);
		expect(buttonByLabel(w, "Test again")).toBeTruthy();
		expect(buttonByLabel(w, "Continue to payment")).toBeFalsy();
		expect(assign).not.toHaveBeenCalled();
	});

	it("a failed outbound half names the outbound rule even when the inbound half verified", async () => {
		api.startConnectionTest.mockResolvedValueOnce({
			ok: true,
			check: "JCC-000123",
			outbound: { ok: false, reason: "timeout" },
		});
		const w = await atAllowServer();
		await buttonByLabel(w, "Test connection").trigger("click");
		await flushPromises();
		expect(
			w.find('banner-stub[title="Your ERPNext can’t reach the Jarvis server"]').exists()
		).toBe(true);
		expect(buttonByLabel(w, "Continue to payment")).toBeFalsy();
	});

	it("a hold that ended while the customer was away shows the new server and asks for new rules", async () => {
		api.startConnectionTest.mockResolvedValueOnce({
			ok: false,
			code: "PRIVATE_HOLD_UNAVAILABLE",
			message: "x",
		});
		api.reserveHost
			.mockResolvedValueOnce({
				ok: true,
				host_ip: "198.51.100.27",
				reach_url: "https://reach.h3.fleet.example/",
				hold_until: "2026-10-17 09:10:00",
			})
			.mockResolvedValueOnce({
				ok: true,
				host_ip: "198.51.100.45",
				reach_url: "https://reach.h5.fleet.example/",
				hold_until: "2026-10-20 09:10:00",
			});
		const w = await atAllowServer();
		await buttonByLabel(w, "Test connection").trigger("click");
		await flushPromises();
		expect(
			w.find('banner-stub[title="Your server hold has ended"]').attributes("message")
		).toBe(
			"We held 198.51.100.27 for 3 days. We’ve set aside a new server for you: 198.51.100.45. Update both rules, then test again."
		);
		expect(w.text()).toContain("198.51.100.45");
	});

	it("when no server can be held it says so, with a retry, and offers no test", async () => {
		api.reserveHost.mockResolvedValueOnce({
			ok: false,
			code: "PRIVATE_HOLD_UNAVAILABLE",
			message: "No host fits right now.",
		});
		const w = await atAllowServer();
		expect(
			w.find('banner-stub[title="We couldn’t set aside a server right now"]').exists()
		).toBe(true);
		expect(buttonByLabel(w, "Try again")).toBeTruthy();
		expect(buttonByLabel(w, "Test connection").attributes("disabled")).toBeDefined();
	});

	it("a customer who already cleared the hold in this tab is not asked again after the pay-page round trip", async () => {
		window.sessionStorage.setItem("jvpriv:cleared", "198.51.100.27|https://8.8.8.8");
		const w = await atAllowServer();
		expect(w.vm.showPrivateServerStep).toBe(false);
		expect(api.reserveHost).toHaveBeenCalledTimes(1); // re-read, to be sure it is still the same server
		expect(w.text()).not.toContain("Allow your Jarvis server");
		expect(w.text()).not.toContain("Checking your server");
		await buttonByLabel(w, "Continue to payment").trigger("click");
		await flushPromises();
		expect(assign).toHaveBeenCalledWith("https://fleet.klerk.in/jarvis-checkout#t=tok_1");
	});

	it("after a reload a moved hold never reaches checkout: a check first, then the new server with the hold-ended notice", async () => {
		window.sessionStorage.setItem("jvpriv:cleared", "198.51.100.27|https://8.8.8.8");
		let release;
		api.reserveHost.mockImplementationOnce(
			() =>
				new Promise((r) => {
					release = () =>
						r({
							ok: true,
							host_ip: "198.51.100.45",
							reach_url: "https://reach.h5.fleet.example/",
							hold_until: "2026-10-20 09:10:00",
						});
				})
		);
		const w = await atAllowServer();
		expect(w.text()).toContain("Checking your server");
		expect(w.vm.showPrivateServerStep).toBe(false);
		expect(w.vm.flow.navigateToPay()).toBe(false);
		expect(assign).not.toHaveBeenCalled();
		release();
		await flushPromises();
		expect(w.vm.showPrivateServerStep).toBe(true);
		expect(w.text()).toContain("198.51.100.45");
		expect(w.find('banner-stub[title="Your server hold has ended"]').exists()).toBe(true);
		expect(w.vm.net.state.cleared).toBe(false);
		expect(assign).not.toHaveBeenCalled();
	});

	it("a pending check that turns into AllowServer never lets the provider poll run over it", async () => {
		vi.useFakeTimers();
		window.sessionStorage.setItem("jvpriv:cleared", "198.51.100.27|https://8.8.8.8");
		let release;
		api.reserveHost.mockImplementationOnce(
			() =>
				new Promise((r) => {
					release = () =>
						r({
							ok: true,
							host_ip: "198.51.100.45",
							reach_url: "https://r/",
							hold_until: "2026-10-20 09:10:00",
						});
				})
		);
		const w = await atAllowServer();
		expect(w.text()).toContain("Checking your server");
		release();
		await flushPromises();
		expect(w.vm.showPrivateServerStep).toBe(true);
		await vi.advanceTimersByTimeAsync(20_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).not.toHaveBeenCalled();
		await vi.advanceTimersByTimeAsync(150_000);
		expect(w.vm.pendingPollStuck).toBe(false);
	});

	it("the checking-server window itself never starts the provider poll", async () => {
		vi.useFakeTimers();
		window.sessionStorage.setItem("jvpriv:cleared", "198.51.100.27|https://8.8.8.8");
		api.reserveHost.mockImplementationOnce(() => new Promise(() => {}));
		const w = await atAllowServer();
		expect(w.text()).toContain("Checking your server");
		await vi.advanceTimersByTimeAsync(20_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).not.toHaveBeenCalled();
	});

	it("a customer back from checkout (?pay=pending) with a lost flag is never shown the screen", async () => {
		// beforeEach swapped window.location for a plain copy: the pay-page return is read from href.
		window.location.href = "http://localhost:3000/jarvis/onboarding?pay=pending";
		// A pending answer that still carries a live pay token (the reviewer's probe).
		const stillPayable = () =>
			ENVELOPE({ ...PAYABLE().body.message.data, code: "PAYMENT_CONFIRMATION_PENDING" });
		api.onboardingPaymentApi.getOnboardingState.mockResolvedValue(stillPayable());
		api.onboardingPaymentApi.checkSignupPaymentStatus.mockResolvedValue(stillPayable());
		const w = await atAllowServer();
		expect(w.vm.returnedFromCompletedCheckout).toBe(true);
		expect(w.vm.canNavigateToPay(w.vm.pay)).toBe(true);
		expect(w.vm.showPrivateServerStep).toBe(false);
		expect(w.text()).not.toContain("Allow your Jarvis server");
	});

	it("moves focus to the heading when the screen appears after the check", async () => {
		window.sessionStorage.setItem("jvpriv:cleared", "198.51.100.27|https://8.8.8.8");
		let release;
		api.reserveHost.mockImplementationOnce(
			() =>
				new Promise((r) => {
					release = () =>
						r({
							ok: true,
							host_ip: "198.51.100.45",
							reach_url: "https://r/",
							hold_until: "2026-10-20 09:10:00",
						});
				})
		);
		const w = mount(OnboardingView, { global: { stubs: STUBS }, attachTo: document.body });
		await flushPromises();
		release();
		await flushPromises();
		expect(w.vm.showPrivateServerStep).toBe(true);
		expect(document.activeElement && document.activeElement.tagName).toBe("H1");
		expect(document.activeElement.textContent).toContain("Allow your Jarvis server");
		w.unmount();
	});

	it("a lost cleared flag does not show the screen to a customer returning from checkout", async () => {
		window.sessionStorage.setItem("jvpriv:cleared", "");
		const w = await atAllowServer();
		w.vm.confirmingReturn = true;
		await flushPromises();
		expect(w.vm.showPrivateServerStep).toBe(false);
	});

	it("leaving the screen mid-test leaves no stuck Testing state on return", async () => {
		api.connectionTestStatus.mockImplementation(() => new Promise(() => {}));
		const w = await atAllowServer();
		await buttonByLabel(w, "Test connection").trigger("click");
		await flushPromises();
		expect(w.vm.net.state.test.phase).toBe("testing");
		w.vm.confirmingReturn = true;
		await flushPromises();
		w.vm.confirmingReturn = false;
		await flushPromises();
		expect(w.vm.net.state.test.phase).toBe("idle");
	});

	it("counts the wait down, caps it at 60 s, and re-enables Test connection", async () => {
		vi.useFakeTimers();
		api.startConnectionTest.mockResolvedValueOnce({
			ok: false,
			code: "RATE_LIMITED_PRIVATE_NETWORK",
			message: "Slow down.",
			retry_after_seconds: 900,
		});
		const w = await atAllowServer();
		await buttonByLabel(w, "Test connection").trigger("click");
		await flushPromises();
		expect(w.vm.testWait).toBe(60);
		expect(buttonByLabel(w, "Test connection").attributes("disabled")).toBeDefined();
		await vi.advanceTimersByTimeAsync(30_000);
		expect(w.vm.testWait).toBe(30);
		await vi.advanceTimersByTimeAsync(31_000);
		expect(w.vm.testWait).toBe(0);
		expect(buttonByLabel(w, "Test connection").attributes("disabled")).toBeUndefined();
	});

	it("a public bench in the same state is NOT held and keeps polling the provider check", async () => {
		delete window.jarvis_public_host_ok;
		delete window.jarvis_network_mode;
		vi.useFakeTimers();
		const w = mountView();
		await flushPromises();
		expect(w.vm.showPrivateServerStep).toBe(false);
		await vi.advanceTimersByTimeAsync(16_000);
		expect(api.onboardingPaymentApi.checkSignupPaymentStatus).toHaveBeenCalled();
		expect(api.reserveHost).not.toHaveBeenCalled();
	});
});
