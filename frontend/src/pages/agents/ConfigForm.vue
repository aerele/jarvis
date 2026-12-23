<template>
	<fieldset :disabled="requiresConfiguration && saving" class="min-w-0">
		<p class="text-sm text-ink-gray-6">
			{{
				slaBreachAgeingAuditor
					? "Select one readable Helpdesk team. Each run reads only tickets in that team."
					: operatorReview
					? bankRecon
						? "Bank reconciliation review reads one company bank account for the statement window below and proposes matches for a named reviewer. Manual runs only; nothing is reconciled, allocated or posted."
						: arReview
						? "AR review includes older open receivables, uses the evidence cutoff and prepares unsent reminder text only. Manual runs; no sending, Dunning creation or accounting changes."
						: "AP document review uses the company, fiscal period, evidence cutoff and matching settings below. Manual runs only. Preview creates no review requests; live review never submits or pays an invoice."
					: statutoryPayroll
					? "Select the submitted monthly Payroll Entry. Jarvis fixes the company and period from that record. Complete the statutory mapping in Advanced (JSON)."
					: fefoConfiguration
					? "Expiry compliance needs a named reviewer and a near-expiry window. Save both settings before running an audit."
					: "Settings this agent reads when it runs. Leave a field empty to use the default."
			}}
		</p>
		<div
			v-if="operatorReview"
			class="mt-3 rounded-lg bg-surface-gray-1 p-3 text-sm text-ink-gray-6"
		>
			<p v-if="bankRecon">
				Starter settings: the previous calendar month, a 30-calendar-day voucher lookback
				and proposals only. Choose the bank account with your named reviewer and save.
			</p>
			<p v-else-if="arReview">
				Starter settings: a 3-calendar-day settlement hold and current records only. The
				fiscal year provides review context; older open invoices remain included.
				India-specific context is detected from India Compliance and the company country.
				No accounting framework, tax compliance or policy approval is inferred.
			</p>
			<p v-else>
				Starter settings: 0% net-price tolerance, current records and document matching
				only. Dates come from ERPNext fiscal years and this site's date. These are
				application defaults, not accounting-standard certification or policy approval.
				Existing values are preserved; review the settings with your named reviewer and
				save.
			</p>
			<Button
				class="mt-2"
				label="Fill empty settings"
				:loading="defaultsLoading"
				@click="loadDefaults"
			/>
			<p v-if="defaultsMessage" class="mt-2">{{ defaultsMessage }}</p>
		</div>
		<div
			v-if="requiresConfiguration && Object.keys(shownErrors).length"
			class="mt-3 rounded-lg border border-outline-gray-2 bg-surface-gray-1 p-3 text-sm text-ink-gray-7"
			role="status"
		>
			<p class="font-medium">Complete these settings before running</p>
			<ul class="mt-2 list-disc space-y-1 pl-5">
				<li v-for="(message, key) in shownErrors" :key="key">{{ message }}</li>
			</ul>
			<p class="mt-2">Fill the fields below, then save to check the configuration.</p>
		</div>

		<div class="mt-4 space-y-5">
			<template v-for="f in visibleFields" :key="f.key || f.keys.join('-')">
				<!-- Company / Fiscal year: frappe-ui Autocomplete fed by
				     frappe.desk.search.search_link - the same whitelisted, generic
				     Link-picker call every other Link field in this app uses
				     (FilterValueControl.vue, TriggerDetail.vue). There is no single
				     reusable <LinkField> component to import; this is that same
				     small pattern, applied twice. -->
				<div v-if="f.type === 'link'">
					<label class="mb-1.5 block text-xs text-ink-gray-5">{{ f.label }}</label>
					<div @focusin="linkFields[f.key].prime()" @click="linkFields[f.key].prime()">
						<Autocomplete
							:options="linkFields[f.key].options.value"
							:modelValue="linkValue(f.key)"
							:placeholder="`Search ${f.linkDoctype}…`"
							@update:query="(q) => linkFields[f.key].onQuery(q)"
							@update:modelValue="(opt) => onLinkPick(f.key, opt)"
						/>
					</div>
					<p class="mt-1.5 text-p-xs text-ink-gray-5">{{ f.help }}</p>
				</div>

				<div v-else-if="f.type === 'date-range'">
					<div class="grid grid-cols-2 gap-4">
						<FormControl
							type="date"
							:label="f.labels[0]"
							:modelValue="form[f.keys[0]]"
							@update:modelValue="(v) => (form[f.keys[0]] = v)"
						/>
						<FormControl
							type="date"
							:label="f.labels[1]"
							:modelValue="form[f.keys[1]]"
							@update:modelValue="(v) => (form[f.keys[1]] = v)"
						/>
					</div>
					<p class="mt-1.5 text-p-xs text-ink-gray-5">{{ f.help }}</p>
				</div>

				<div
					v-else-if="f.type === 'deposit-status'"
					class="space-y-4 rounded-lg border border-outline-gray-2 p-4"
				>
					<div>
						<p class="text-sm font-medium text-ink-gray-8">{{ f.label }}</p>
						<p class="mt-1 text-p-xs text-ink-gray-5">{{ f.help }}</p>
						<p class="mt-1 text-p-xs text-ink-gray-5">
							Set Company and Period from/to above to one completed calendar month.
							This agent does not use Fiscal year because it would replace the
							selected period. The cutoff must be on or after the period end.
						</p>
					</div>

					<div>
						<label class="mb-1.5 block text-xs text-ink-gray-5"
							>Liability account group</label
						>
						<div
							@focusin="linkFields.depositAccountGroup.prime()"
							@click="linkFields.depositAccountGroup.prime()"
						>
							<Autocomplete
								:options="linkFields.depositAccountGroup.options.value"
								:modelValue="depositAccountGroupValue()"
								placeholder="Search Account…"
								@update:query="(q) => linkFields.depositAccountGroup.onQuery(q)"
								@update:modelValue="onDepositAccountGroupPick"
							/>
						</div>
						<p class="mt-1.5 text-p-xs text-ink-gray-5">
							Select the readable Account group that contains the declared PF and ESI
							liability accounts. Jarvis does not infer an account group.
						</p>
					</div>

					<FormControl
						type="text"
						label="Named payroll reviewer"
						description="Name the reviewer who owns the result."
						:modelValue="deposit.reviewer"
						@update:modelValue="(value) => (deposit.reviewer = value)"
					/>
					<label class="flex items-start gap-2 text-sm text-ink-gray-7">
						<input
							data-label="Reviewer capacity confirmed"
							type="checkbox"
							:checked="deposit.reviewer_capacity"
							@change="deposit.reviewer_capacity = $event.target.checked"
						/>
						<span>
							I confirm that this reviewer has capacity to review the result.
						</span>
					</label>
					<FormControl
						type="date"
						label="Booking evidence cutoff"
						description="Bookings after this date are not assessed. This date does not prove a deposit or payment."
						:modelValue="deposit.settlement_as_of"
						@update:modelValue="(value) => (deposit.settlement_as_of = value)"
					/>

					<div class="space-y-2">
						<div>
							<p class="text-sm font-medium text-ink-gray-8">
								Liability account mapping
							</p>
							<p class="mt-1 text-p-xs text-ink-gray-5">
								Map each direct liability account to PF or ESI. The evaluator
								checks that each account belongs to the selected group and company.
							</p>
						</div>
						<div
							v-for="(row, index) in deposit.liability_accounts"
							:key="`deposit-account-${index}`"
							class="grid grid-cols-1 gap-2 md:grid-cols-[minmax(0,1fr)_9rem_auto] md:items-end"
						>
							<FormControl
								type="text"
								:label="`Liability account ${index + 1}`"
								:modelValue="row.account"
								@update:modelValue="(value) => (row.account = value)"
							/>
							<FormControl
								type="select"
								:label="`Scheme ${index + 1}`"
								:options="depositSchemeOptions"
								:modelValue="row.scheme"
								@update:modelValue="(value) => (row.scheme = value)"
							/>
							<Button label="Remove account" @click="removeDepositAccount(index)" />
						</div>
						<Button label="Add liability account" @click="addDepositAccount" />
					</div>

					<div class="space-y-2">
						<div>
							<p class="text-sm font-medium text-ink-gray-8">
								Declared source vouchers
							</p>
							<p class="mt-1 text-p-xs text-ink-gray-5">
								Declare the Journal Entry or Payment Entry and its liability month.
								Jarvis does not infer a liability month from a booking date or
								remark.
							</p>
						</div>
						<div
							v-for="(row, index) in deposit.vouchers"
							:key="`deposit-voucher-${index}`"
							class="grid grid-cols-1 gap-2 md:grid-cols-2 md:items-end"
						>
							<FormControl
								type="select"
								:label="`Voucher type ${index + 1}`"
								:options="depositVoucherTypeOptions"
								:modelValue="row.doctype"
								@update:modelValue="(value) => (row.doctype = value)"
							/>
							<FormControl
								type="text"
								:label="`Voucher name ${index + 1}`"
								:modelValue="row.name"
								@update:modelValue="(value) => (row.name = value)"
							/>
							<FormControl
								type="month"
								:label="`Liability month ${index + 1}`"
								:modelValue="row.liability_month"
								@update:modelValue="(value) => (row.liability_month = value)"
							/>
							<Button label="Remove voucher" @click="removeDepositVoucher(index)" />
						</div>
						<Button label="Add source voucher" @click="addDepositVoucher" />
					</div>
					<ErrorMessage v-if="depositError" :message="depositError" />
				</div>

				<FormControl
					v-else-if="['text', 'date'].includes(f.type)"
					:type="f.type"
					:label="f.label"
					:description="f.help"
					:maxlength="f.maxLength"
					:modelValue="form[f.key]"
					@update:modelValue="(value) => onTextInput(f.key, value)"
				/>

				<FormControl
					v-else-if="f.type === 'select'"
					type="select"
					:label="f.label"
					:options="f.options"
					:description="f.help"
					:modelValue="form[f.key]"
					@update:modelValue="(value) => onSelect(f.key, value)"
				/>

				<FormControl
					v-else-if="f.type === 'number'"
					type="number"
					:label="f.label"
					:description="f.help"
					:placeholder="f.placeholder"
					:min="f.min"
					:max="f.max"
					:step="f.integer ? 1 : undefined"
					:modelValue="form[f.key]"
					@update:modelValue="(v) => (form[f.key] = v)"
				>
					<template v-if="f.suffix" #suffix>
						<span class="text-ink-gray-5">{{ f.suffix }}</span>
					</template>
				</FormControl>

				<FormControl
					v-else-if="f.type === 'text-list'"
					type="textarea"
					:rows="2"
					:label="f.label"
					:description="f.help"
					:modelValue="form[f.key]"
					@update:modelValue="(value) => (form[f.key] = value)"
				/>
				<ErrorMessage
					v-for="key in (f.keys || [f.key]).filter((field) => shownErrors[field])"
					:key="key"
					:message="shownErrors[key]"
				/>
			</template>

			<p v-if="!agentSpecificFields.length" class="text-p-xs text-ink-gray-5">
				This agent has no additional settings.
			</p>
		</div>

		<!-- §14 F3: any key outside CONFIG_FIELD_SET (unknown, or an array/object
		     value) lives here only. -->
		<DocSection label="Advanced (JSON)" :opened="false" class="mt-4">
			<FormControl
				type="textarea"
				class="font-mono"
				:rows="6"
				:modelValue="advanced"
				@update:modelValue="onAdvancedInput"
			/>
			<div class="mt-1 text-xs text-ink-gray-5">
				Enter values as JSON, for example {"company": "Acme Ltd", "materiality":
				{"pl_balance": 50000}}. Form fields above win on matching keys - a value this page
				renders a field for (e.g. "materiality": {"benchmark_value": ...}) belongs in that
				field, not here.
			</div>
			<ErrorMessage class="mt-2" :message="advancedError" />
		</DocSection>

		<div class="mt-4">
			<Button label="Save configuration" :loading="saving" @click="save" />
			<ErrorMessage class="mt-2" :message="saveError" />
			<p v-if="requiresConfiguration" class="mt-2 text-p-xs text-ink-gray-5">
				<template v-if="operatorReview">
					You can save unfinished setup. Run Now stays unavailable until all required
					settings are valid and saved. Suggestions are not applied to a run until you
					save.
				</template>
				<template v-else>
					You can save unfinished setup. Run Now stays unavailable until all required
					settings are valid and saved.
				</template>
			</p>
		</div>
	</fieldset>
</template>

<script setup>
// ConfigForm - jarvis#1062 owner feedback: the known engagement settings
// (CONFIG_FIELD_SET, @/lib/agentConfigFields) get real, purpose-built fields -
// link pickers, dates, numbers, selects, and short lists - ALWAYS rendered, not a code-key
// reference list. Everything else (an unrecognised key, or any array/object
// value) lives in the collapsed "Advanced (JSON)" editor (mono textarea,
// JSON.parse-validated). Save merges the known fields OVER the advanced JSON
// (form fields win on matching keys) and emits the merged object; the parent
// persists via setAgentConfig. An empty field means the key is ABSENT from
// the saved config, not saved as "" - that is what "leave it to use the
// default" means server-side.
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue";
import { Autocomplete, Button, ErrorMessage, FormControl } from "frappe-ui";
import DocSection from "@/components/doc/DocSection.vue";
import { searchLink } from "@/api";
import {
	getAPReviewDefaults,
	getARReviewDefaults,
	getBankReconReviewDefaults,
} from "@/api/agents";
import { useLinkSearch } from "@/composables/useLinkSearch";
import {
	SCOPE_CONFIG_FIELDS,
	AGENT_SPECIFIC_CONFIG_FIELDS,
	CONFIG_FIELD_LABELS,
	CONFIG_FIELD_MAX_LENGTHS,
	NUMBER_CONFIG_KEYS,
	NUMBER_CONFIG_CONSTRAINTS,
	TEXT_LIST_CONFIG_KEYS,
	KEY_TO_PATH,
	getPath,
	setPath,
	deletePath,
} from "@/lib/agentConfigFields";

const props = defineProps({
	config: { type: Object, default: () => ({}) }, // parsed installation config
	// jarvis#1063 (jarvis-only half): the current agent's Jarvis Agent Listing
	// config_keys (get_agent), already parsed to a plain array by the parent.
	// Gates which AGENT_SPECIFIC_CONFIG_FIELDS render - each field matches its
	// declared configKey or storage path. The universal SCOPE_CONFIG_FIELDS
	// always render regardless.
	configKeys: { type: Array, default: () => [] },
	// The listing identity determines the one record-scoped field whose storage
	// is a `{doctype, name}` object rather than a plain config value.
	agentSlug: { type: String, default: "" },
	validationErrors: { type: Object, default: () => ({}) },
	saving: { type: Boolean, default: false },
});

// The agent-specific fields this agent's config_keys actually names (through
// configKey or storage path), in CONFIG_FIELD_SET's display order.
const agentSpecificFields = computed(() =>
	AGENT_SPECIFIC_CONFIG_FIELDS.filter(
		(f) =>
			(!f.agentSlugs || f.agentSlugs.includes(props.agentSlug)) &&
			(f.paths || [f.path]).some((p) => props.configKeys.includes(f.configKey || p))
	)
);
// Scope fields first (always), then whichever agent-specific fields apply -
// the single list the template's v-for renders.
const operatorReview = computed(() => props.configKeys.includes("review_scope"));
const arReview = computed(() => props.configKeys.includes("settlement_hold_days"));
const bankRecon = computed(() => props.configKeys.includes("voucher_lookback_days"));
const statutoryPayroll = computed(() => props.configKeys.includes("payroll_entry"));
const fefoConfiguration = computed(() => props.configKeys.includes("fefo.reviewer"));
const slaBreachAgeingAuditor = computed(() => props.agentSlug === "sla-breach-ageing-auditor");
const requiresConfiguration = computed(
	() => operatorReview.value || fefoConfiguration.value || slaBreachAgeingAuditor.value
);
const payrollDepositReview = computed(() => props.configKeys.includes("deposit"));
const defaultsData = ref(null);
const defaultsLoading = ref(false);
const defaultsMessage = ref("");
let defaultsRequest = 0;
const visibleFields = computed(() => [
	// Bank reconciliation reads a statement window only; a fiscal year does not apply.
	...(statutoryPayroll.value
		? []
		: SCOPE_CONFIG_FIELDS.filter(
				(field) =>
					!fefoConfiguration.value &&
					!(
						(bankRecon.value || payrollDepositReview.value) &&
						field.key === "fiscal_year"
					)
		  )
	).map((field) => {
		if (!operatorReview.value || field.key === "fiscal_year") return field;
		if (bankRecon.value && field.type === "date-range")
			return { ...field, help: "Statement window. Lines dated inside it are reviewed." };
		return {
			...field,
			help:
				field.key === "company"
					? "Suggested from your readable default company; confirm the company before saving."
					: arReview.value
					? "Fiscal-year review context only: all older open receivables remain included through the evidence cutoff. Choosing a year resets dates through today or year end."
					: "Choosing a fiscal year resets this posting-date window through today or year end. Dates remain editable; clear Fiscal year for a cross-year period. Linked sources may predate it.",
		};
	}),
	...agentSpecificFields.value.map((field) => {
		if (bankRecon.value) {
			if (field.key === "policy_version")
				return {
					...field,
					label: "Bank reconciliation policy reference",
					help: "BANK-RECON-v1 identifies the saved starter settings, not evidence of policy approval.",
				};
			if (field.key === "review_scope")
				return {
					...field,
					options: [
						{ label: "Proposals only, no reconciling", value: "proposals_only" },
					],
				};
			return field;
		}
		if (!arReview.value) return field;
		if (field.key === "policy_version")
			return {
				...field,
				label: "AR review policy reference",
				help: "AR-REVIEW-v1 identifies the saved starter settings, not an accounting standard or evidence of policy approval.",
			};
		if (field.key === "review_scope")
			return {
				...field,
				options: [
					{
						label: "Review and drafts only: no sending",
						value: "review_and_drafts_only",
					},
				],
			};
		return field;
	}),
]);
// jarvis#1063: the key set for THIS agent's rendered fields - not the global
// CONFIG_FIELD_SET. A key this agent's config_keys does not name (e.g. a
// stale benchmark_value on a non-close-auditor installation, saved back when
// every field always rendered) has no control here and must fall through to
// Advanced (JSON) - seed()/save() key off this.
const visibleKeys = computed(() => new Set(visibleFields.value.flatMap((f) => f.keys || [f.key])));

// Server issues describe the SAVED config. Hide a field's issue once its value
// differs from what is saved (a filled default or an edit) until the next save
// re-checks it; issues without a form field always show.
const localValidationErrors = ref({});
const shownErrors = computed(() => ({
	...Object.fromEntries(
		Object.entries(props.validationErrors || {}).filter(([key]) => {
			if (!(key in form)) return true;
			const path = KEY_TO_PATH[key] || key;
			const field = visibleFields.value.find((entry) =>
				(entry.keys || [entry.key]).includes(key)
			);
			const saved = getPath(props.config || {}, path);
			if (field?.recordScopeDoctype) {
				const savedName =
					saved &&
					saved.doctype === field.recordScopeDoctype &&
					typeof saved.name === "string"
						? saved.name
						: "";
				return String(form[key]) === savedName;
			}
			return String(form[key]) === String(saved == null ? "" : saved);
		})
	),
	...localValidationErrors.value,
}));

const emit = defineEmits(["save", "dirty"]);

// One string per known key - every control (link/date/number/select) binds
// here as plain text; numbers are validated/coerced only on save.
const form = reactive({
	report_date: "",
	policy_version: "",
	bank_account: "",
	voucher_lookback_days: "",
	price_tolerance_percent: "",
	settlement_hold_days: "",
	basis: "",
	review_scope: "",
	depr_run_posted: "",
	enable_capex_signal: "",
	payroll_entry: "",
	company: "",
	fiscal_year: "",
	from_date: "",
	to_date: "",
	sla_team: "",
	benchmark_value: "",
	percentage: "",
	engagement_risk_level: "",
	rounding_step: "",
	baseline_hrms_reviewer: "",
	baseline_hrms_reviewer_capacity: "",
	baseline_hrms_history_from: "",
	baseline_hrms_test_declaration: "",
	fefo_reviewer: "",
	fefo_near_expiry_days: "",
	fefo_test_declaration: "",
	grn_hygiene_reviewer: "",
	grn_hygiene_test_declaration: "",
	annual_aggregate_turnover: "",
	same_hsn_rate_allowlist: "",
});

const depositSchemeOptions = [
	{ label: "Select scheme", value: "" },
	{ label: "PF", value: "pf" },
	{ label: "ESI", value: "esi" },
];
const depositVoucherTypeOptions = [
	{ label: "Select voucher type", value: "" },
	{ label: "Journal Entry", value: "Journal Entry" },
	{ label: "Payment Entry", value: "Payment Entry" },
];

function emptyDeposit() {
	return {
		account_group: "",
		reviewer: "",
		reviewer_capacity: false,
		settlement_as_of: "",
		liability_accounts: [],
		vouchers: [],
	};
}

const deposit = reactive(emptyDeposit());
const depositError = ref("");

function replaceDeposit(value) {
	const next = emptyDeposit();
	if (value && typeof value === "object" && !Array.isArray(value)) {
		next.account_group = typeof value.account_group === "string" ? value.account_group : "";
		next.reviewer = typeof value.reviewer === "string" ? value.reviewer : "";
		next.reviewer_capacity = value.reviewer_capacity === true;
		next.settlement_as_of =
			typeof value.settlement_as_of === "string" ? value.settlement_as_of : "";
		if (value.liability_accounts && typeof value.liability_accounts === "object") {
			next.liability_accounts = Object.entries(value.liability_accounts)
				.filter(
					([account, scheme]) =>
						typeof account === "string" && typeof scheme === "string"
				)
				.map(([account, scheme]) => ({ account, scheme }));
		}
		if (Array.isArray(value.vouchers)) {
			next.vouchers = value.vouchers
				.filter((row) => row && typeof row === "object" && !Array.isArray(row))
				.map((row) => ({
					doctype: typeof row.doctype === "string" ? row.doctype : "",
					name: typeof row.name === "string" ? row.name : "",
					liability_month:
						typeof row.liability_month === "string" ? row.liability_month : "",
				}));
		}
	}
	Object.assign(deposit, next);
	depositError.value = "";
}

function addDepositAccount() {
	deposit.liability_accounts.push({ account: "", scheme: "" });
}

function removeDepositAccount(index) {
	deposit.liability_accounts.splice(index, 1);
}

function addDepositVoucher() {
	deposit.vouchers.push({ doctype: "", name: "", liability_month: "" });
}

function removeDepositVoucher(index) {
	deposit.vouchers.splice(index, 1);
}

function depositAccountGroupValue() {
	return deposit.account_group
		? { label: deposit.account_group, value: deposit.account_group }
		: null;
}

function onDepositAccountGroupPick(opt) {
	deposit.account_group = opt && opt.value ? String(opt.value) : "";
}

function isIsoDate(value) {
	if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
	const parsed = new Date(`${value}T00:00:00Z`);
	return !Number.isNaN(parsed.valueOf()) && parsed.toISOString().slice(0, 10) === value;
}

function isLiabilityMonth(value) {
	return /^\d{4}-(0[1-9]|1[0-2])$/.test(value);
}

function depositScopeError(cutoff) {
	const company = String(form.company || "").trim();
	const fiscalYear = String(form.fiscal_year || "").trim();
	const fromDate = String(form.from_date || "").trim();
	const toDate = String(form.to_date || "").trim();
	if (!company) return "Select the company for this payroll deposit review.";
	if (fiscalYear)
		return "Clear Fiscal year and enter one full liability month in Period from/to.";
	if (!isIsoDate(fromDate) || !isIsoDate(toDate))
		return "Enter Period from and Period to for one full liability month.";
	const start = new Date(`${fromDate}T00:00:00Z`);
	const monthEnd = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0))
		.toISOString()
		.slice(0, 10);
	if (start.getUTCDate() !== 1 || toDate !== monthEnd)
		return "Period from/to must be one full liability month.";
	if (cutoff < toDate) return "Booking evidence cutoff must be on or after Period to.";
	return null;
}

function normaliseDeposit() {
	const accountRows = deposit.liability_accounts
		.map((row) => ({
			account: String(row.account || "").trim(),
			scheme: String(row.scheme || "").trim(),
		}))
		.filter((row) => row.account || row.scheme);
	const voucherRows = deposit.vouchers
		.map((row) => ({
			doctype: String(row.doctype || "").trim(),
			name: String(row.name || "").trim(),
			liability_month: String(row.liability_month || "").trim(),
		}))
		.filter((row) => row.doctype || row.name || row.liability_month);
	const accountGroup = String(deposit.account_group || "").trim();
	const reviewer = String(deposit.reviewer || "").trim();
	const cutoff = String(deposit.settlement_as_of || "").trim();
	if (
		!accountGroup &&
		!reviewer &&
		!deposit.reviewer_capacity &&
		!cutoff &&
		!accountRows.length &&
		!voucherRows.length
	)
		return "Complete the payroll deposit-status setup before saving.";
	if (!accountGroup) return "Select the liability account group.";
	if (!reviewer) return "Enter the named payroll reviewer.";
	if (!deposit.reviewer_capacity) return "Confirm the reviewer has capacity.";
	if (!isIsoDate(cutoff)) return "Enter a valid booking evidence cutoff.";
	const scopeError = depositScopeError(cutoff);
	if (scopeError) return scopeError;
	if (!accountRows.length) return "Add at least one liability account mapping.";
	if (!voucherRows.length) return "Add at least one declared source voucher.";

	const liabilityAccounts = {};
	for (const row of accountRows) {
		if (!row.account || !["pf", "esi"].includes(row.scheme))
			return "Each liability account mapping needs an account and PF or ESI.";
		if (liabilityAccounts[row.account]) return "Each liability account can appear only once.";
		liabilityAccounts[row.account] = row.scheme;
	}

	const voucherKeys = new Set();
	const vouchers = [];
	for (const row of voucherRows) {
		if (!row.name || !["Journal Entry", "Payment Entry"].includes(row.doctype))
			return "Each declared source voucher needs a Journal Entry or Payment Entry and a name.";
		if (!isLiabilityMonth(row.liability_month))
			return "Each declared source voucher needs a liability month in YYYY-MM format.";
		const key = `${row.doctype}:${row.name}`;
		if (voucherKeys.has(key)) return "Each declared source voucher can appear only once.";
		voucherKeys.add(key);
		vouchers.push(row);
	}

	return {
		account_group: accountGroup,
		reviewer,
		reviewer_capacity: true,
		settlement_as_of: cutoff,
		liability_accounts: liabilityAccounts,
		vouchers,
	};
}

const advanced = ref("{}");
const advancedError = ref("");
const saveError = ref("");
const initialState = ref("");

// Only rendered fields count: a default filled into a field this agent never
// shows or saves (e.g. report_date) must not leave the form looking unsaved.
function formState() {
	const shown = Object.fromEntries(
		[...visibleKeys.value].sort().map((key) => [key, key === "deposit" ? deposit : form[key]])
	);
	return JSON.stringify({ form: shown, advanced: advanced.value });
}

function seed(cfg) {
	const c = cfg || {};
	for (const key of Object.keys(form)) {
		if (!visibleKeys.value.has(key)) {
			// no rendered control here - leave it out of `form` entirely so
			// save() (which only reads visibleKeys) never touches it; it stays
			// visible and editable in Advanced (JSON) below instead of silently
			// vanishing.
			form[key] = "";
			continue;
		}
		const path = KEY_TO_PATH[key] || key;
		const field = visibleFields.value.find((entry) =>
			(entry.keys || [entry.key]).includes(key)
		);
		if (field?.recordScopeDoctype) {
			const record = getPath(c, path);
			form[key] =
				record &&
				record.doctype === field.recordScopeDoctype &&
				typeof record.name === "string"
					? record.name
					: "";
			continue;
		}
		// jarvis#1063 CRITICAL fix: the nested path (e.g.
		// "materiality.benchmark_value") is the source of truth. A flat
		// top-level key of the same name (pre-nesting saves) is a MIGRATION
		// fallback, read only when the nested value is absent - never the
		// other way round.
		let v = getPath(c, path);
		if (v == null && path !== key) v = c[key];
		form[key] =
			v == null
				? ""
				: TEXT_LIST_CONFIG_KEYS.includes(key) && Array.isArray(v)
				? v.join(", ")
				: String(v);
	}
	if (visibleKeys.value.has("deposit")) replaceDeposit(getPath(c, KEY_TO_PATH.deposit));
	else replaceDeposit(null);
	// Advanced (JSON) holds everything NOT covered by a visible field's path -
	// a deep clone with each visible path (and its flat legacy counterpart,
	// now migrated into `form` above) removed. deletePath also drops a
	// now-empty intermediate object (e.g. `materiality`), so an installation
	// whose only materiality keys are all rendered here does not leave a
	// stray `{"materiality": {}}` in Advanced.
	const rest = JSON.parse(JSON.stringify(c));
	for (const key of visibleKeys.value) {
		const path = KEY_TO_PATH[key] || key;
		deletePath(rest, path);
		if (path !== key) delete rest[key];
	}
	if (payrollDepositReview.value) delete rest.fiscal_year;
	advanced.value = JSON.stringify(rest, null, 2);
	advancedError.value = "";
	localValidationErrors.value = {};
	initialState.value = formState();
}

watch([() => props.config, () => [...visibleKeys.value].join(",")], () => seed(props.config), {
	immediate: true,
});
watch(
	[form, deposit, advanced, initialState],
	() => emit("dirty", formState() !== initialState.value),
	{
		deep: true,
		immediate: true,
	}
);

function onAdvancedInput(v) {
	advanced.value = v;
	advancedError.value = "";
}

function clearLocalValidationError(key) {
	if (!(key in localValidationErrors.value)) return;
	const remaining = { ...localValidationErrors.value };
	delete remaining[key];
	localValidationErrors.value = remaining;
}

function onTextInput(key, value) {
	form[key] = value;
	const maxLength = CONFIG_FIELD_MAX_LENGTHS[key];
	if (!maxLength || String(value ?? "").trim().length <= maxLength)
		clearLocalValidationError(key);
}

// ── Company / Fiscal year: debounced + fenced Link search, primed on open ───
// (mirrors AgentAccessEditor.vue's people picker and FilterValueControl.vue's
// generic Link control - all three now share useLinkSearch, jarvis#1062.)
function makeLinkField(doctype) {
	return useLinkSearch(
		(query) => {
			if (operatorReview.value && doctype === "Fiscal Year") {
				const data = defaultsData.value;
				if (data?.defaults.company !== form.company) return [];
				return data.fiscal_years
					.filter((fiscal) =>
						fiscal.name.toLowerCase().includes(query.trim().toLowerCase())
					)
					.map((fiscal) => ({ value: fiscal.name }));
			}
			if (bankRecon.value && doctype === "Bank Account") {
				const data = defaultsData.value;
				if (data?.defaults.company !== form.company) return [];
				return (data.bank_accounts || [])
					.filter((row) =>
						`${row.name} ${row.account || ""}`
							.toLowerCase()
							.includes(query.trim().toLowerCase())
					)
					.map((row) => ({ value: row.name }));
			}
			return searchLink(doctype, query);
		},
		{ mapper: (rows) => rows.map((row) => ({ label: row.value, value: row.value })) }
	);
}

const linkFields = {
	company: makeLinkField("Company"),
	fiscal_year: makeLinkField("Fiscal Year"),
	bank_account: makeLinkField("Bank Account"),
	payroll_entry: makeLinkField("Payroll Entry"),
	sla_team: makeLinkField("HD Team"),
	depositAccountGroup: makeLinkField("Account"),
};
watch([operatorReview, defaultsData], () => {
	linkFields.fiscal_year.reprime();
	linkFields.bank_account.reprime();
	if (operatorReview.value && defaultsData.value) linkFields.fiscal_year.prime();
});
function linkValue(key) {
	return form[key] ? { label: form[key], value: form[key] } : null;
}
function onLinkPick(key, opt) {
	const value = opt && opt.value ? String(opt.value) : "";
	if (form[key] === value) return;
	if (operatorReview.value && key === "company") {
		form.fiscal_year = "";
		form.bank_account = "";
	}
	onSelect(key, value);
}

function fiscalDates(fiscal) {
	if (!fiscal || !defaultsData.value?.site_date) return null;
	const cutoff = [fiscal.to_date, defaultsData.value.site_date].sort()[0];
	if (cutoff < fiscal.from_date) return null;
	return { from_date: fiscal.from_date, to_date: cutoff, report_date: cutoff };
}

function onSelect(key, value) {
	form[key] = value;
	if (
		operatorReview.value &&
		key === "fiscal_year" &&
		value &&
		defaultsData.value?.defaults.company === form.company
	) {
		const fiscal = defaultsData.value?.fiscal_years.find((entry) => entry.name === value);
		const dates = fiscalDates(fiscal);
		if (dates) {
			Object.assign(form, dates);
			defaultsMessage.value = "";
		} else
			defaultsMessage.value =
				"This fiscal year is unavailable or has not started. Enter a period on or before today's site date.";
	}
}

function fillEmptySettings() {
	const data = defaultsData.value;
	if (!data || (form.company && data.defaults.company !== form.company)) return;
	for (const [key, value] of Object.entries(data.defaults)) {
		if (visibleKeys.value.has(key) && form[key] === "") form[key] = String(value);
	}
	const anchor = form.from_date || form.to_date || form.report_date || data.site_date;
	const candidates = data.fiscal_years.filter((fiscal) => {
		if (form.fiscal_year) return fiscal.name === form.fiscal_year;
		return [anchor, form.from_date, form.to_date]
			.filter(Boolean)
			.every((value) => fiscal.from_date <= value && value <= fiscal.to_date);
	});
	const fiscal = candidates.length === 1 ? candidates[0] : null;
	const dates = fiscalDates(fiscal);
	if (dates) {
		if (!form.fiscal_year && visibleKeys.value.has("fiscal_year"))
			form.fiscal_year = fiscal.name;
		if (!form.from_date) form.from_date = dates.from_date;
		if (!form.to_date)
			form.to_date = [dates.to_date, form.report_date || data.site_date].sort()[0];
	}
	if (!form.report_date && visibleKeys.value.has("report_date"))
		form.report_date = [form.to_date || data.site_date, data.site_date].sort()[0];
}

async function loadDefaults() {
	const request = ++defaultsRequest;
	defaultsData.value = null;
	defaultsMessage.value = "";
	defaultsLoading.value = false;
	if (!operatorReview.value || props.saving) return;
	const state = formState();
	defaultsLoading.value = true;
	try {
		const data = await (bankRecon.value
			? getBankReconReviewDefaults
			: arReview.value
			? getARReviewDefaults
			: getAPReviewDefaults)(form.company || undefined);
		if (request !== defaultsRequest) return;
		defaultsData.value = data;
		defaultsMessage.value = data.message || "";
		if (!props.saving && state === formState()) fillEmptySettings();
	} catch {
		if (request === defaultsRequest) {
			defaultsMessage.value =
				"Could not load suggested settings. Check company and fiscal-year read access, then retry, or enter settings manually.";
		}
	} finally {
		if (request === defaultsRequest) defaultsLoading.value = false;
	}
}

watch([() => props.config, operatorReview, () => form.company, () => props.saving], loadDefaults, {
	immediate: true,
});
onBeforeUnmount(() => {
	defaultsRequest += 1;
	for (const link of Object.values(linkFields)) link.cleanup();
});

function save() {
	saveError.value = "";
	// 1) advanced JSON must parse to an object
	let base = {};
	depositError.value = "";
	const raw = advanced.value.trim();
	if (raw) {
		try {
			base = JSON.parse(raw);
		} catch (e) {
			advancedError.value = `The advanced settings text has a mistake: ${e.message}. Fix it, then save.`;
			return;
		}
		if (!base || typeof base !== "object" || Array.isArray(base)) {
			advancedError.value =
				"The advanced settings text must be inside curly brackets ({...}). Fix it, then save.";
			return;
		}
	}
	// 2) the known fields merge OVER the JSON, WRITTEN THROUGH EACH FIELD'S
	// PATH (jarvis#1063 CRITICAL fix - a flat save of a key the bundle reads
	// nested, e.g. close-auditor's materiality.*, never reaches the
	// evaluator). setPath merges into an existing object at that path rather
	// than replacing it (an existing `materiality.pl_balance` from Advanced
	// survives a benchmark_value edit); an empty field deletes its path
	// rather than saving "" (§14 F3 / round-2 parity), pruning `materiality`
	// entirely once every field under it is cleared. Either way, the
	// migration is one-directional: a flat legacy key of the same name is
	// always removed, since the nested path is now the source of truth.
	const merged = JSON.parse(JSON.stringify(base));
	for (const key of visibleKeys.value) {
		const path = KEY_TO_PATH[key] || key;
		const field = visibleFields.value.find((entry) =>
			(entry.keys || [entry.key]).includes(key)
		);
		if (field?.type === "deposit-status") {
			const normalised = normaliseDeposit();
			if (typeof normalised === "string") {
				depositError.value = normalised;
				return;
			}
			delete merged.fiscal_year;
			setPath(merged, path, normalised);
			continue;
		}
		const v = String(form[key] ?? "").trim();
		if (path !== key) delete merged[key];
		if (v === "") {
			deletePath(merged, path);
			continue;
		}
		const maxLength = CONFIG_FIELD_MAX_LENGTHS[key];
		if (maxLength && v.length > maxLength) {
			localValidationErrors.value = {
				...localValidationErrors.value,
				[key]: `"${CONFIG_FIELD_LABELS[key]}" must be at most ${maxLength} characters.`,
			};
			return;
		}
		if (field?.recordScopeDoctype) {
			setPath(merged, path, { doctype: field.recordScopeDoctype, name: v });
			continue;
		}
		if (NUMBER_CONFIG_KEYS.includes(key)) {
			const n = Number(v);
			if (isNaN(n)) {
				saveError.value = `"${CONFIG_FIELD_LABELS[key]}" must be a number.`;
				return;
			}
			const constraints = NUMBER_CONFIG_CONSTRAINTS[key];
			if (
				constraints &&
				((constraints.integer && !/^\d+$/.test(v)) ||
					(constraints.min != null && n < constraints.min) ||
					(constraints.max != null && n > constraints.max))
			) {
				saveError.value = `"${CONFIG_FIELD_LABELS[key]}" must be a whole number from ${constraints.min} to ${constraints.max}.`;
				return;
			}
			setPath(merged, path, n);
		} else if (TEXT_LIST_CONFIG_KEYS.includes(key)) {
			setPath(
				merged,
				path,
				v
					.split(",")
					.map((item) => item.trim())
					.filter(Boolean)
			);
		} else {
			setPath(merged, path, v);
		}
	}
	advancedError.value = "";
	localValidationErrors.value = {};
	defaultsRequest += 1;
	defaultsLoading.value = false;
	emit("save", merged);
}
</script>
