<template>
	<div class="pcal-v2 pcal-root">
		<LayoutHeader>
			<template #left-header>
				<div class="pcal2-crumbs" :title="__('Payment Calendar')">
					<Breadcrumbs :items="breadcrumbs" />
				</div>
			</template>
		</LayoutHeader>
		<main class="pcal2-main" aria-labelledby="pcal-v2-title">
			<div class="pcal2-layout">
				<div v-if="chatConv" class="pcal-back-row">
					<button type="button" class="pcal-text-button pcal-back" @click="backToChat">
						<FeatherIcon name="arrow-left" class="size-4" aria-hidden="true" />{{
							backLabel
						}}
					</button>
				</div>
				<div class="pcal2-page-heading">
					<h1 id="pcal-v2-title" ref="heading" tabindex="-1">
						{{ __("Payment Calendar") }}
					</h1>
					<div class="pcal2-heading-tools">
						<button
							v-if="toggleTheme"
							id="theme-toggle"
							type="button"
							class="pcal2-btn pcal2-theme-toggle"
							:aria-label="themeLabel"
							:title="themeLabel"
							:aria-pressed="String(dark)"
							@click="toggleTheme()"
						>
							<svg
								viewBox="0 0 24 24"
								:data-icon="dark ? 'sun' : 'moon'"
								aria-hidden="true"
							>
								<template v-if="dark">
									<circle cx="12" cy="12" r="4" />
									<path
										d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"
									/>
								</template>
								<path
									v-else
									d="M20.6 13A8.5 8.5 0 0 1 11 3.4 8.5 8.5 0 1 0 20.6 13Z"
								/>
							</svg>
						</button>
						<div
							v-if="!error && (stamp || busy)"
							class="pcal2-updated"
							:class="{ 'pcal2-busy': updating }"
							role="status"
						>
							<i aria-hidden="true"></i>
							<span>{{
								stamp ? __("Last Updated: {0}", [stamp]) : __("loading…")
							}}</span>
							<span v-if="updating">{{ __("· updating…") }}</span>
						</div>
						<button
							type="button"
							class="pcal2-btn"
							:class="{ 'pcal2-spin': model.refreshing }"
							:disabled="model.refreshing || model.booting || terminalError"
							@click="refresh"
						>
							<FeatherIcon name="refresh-cw" aria-hidden="true" />{{ __("Refresh") }}
						</button>
					</div>
				</div>
				<CalendarFilters :model="model" @company="chooseCompany" @filter="setFilter" />
				<p v-if="model.view === 'posting'" class="pcal2-posting-note" role="note">
					{{
						__(
							"Sales and Purchase Invoices by Posting Date. See About This Report for exclusions."
						)
					}}
				</p>
				<div v-if="model.preferenceError" class="pcal2-banner pcal2-warn" role="status">
					<p>{{ __("Your selection could not be saved.") }}</p>
					<button type="button" class="pcal2-btn" @click="saveSelection">
						{{ __("Retry saving") }}
					</button>
				</div>
				<div v-if="refreshFailed && !error" class="pcal2-banner pcal2-warn" role="status">
					<p>{{ staleText }}</p>
					<button type="button" class="pcal2-btn" @click="refresh">
						{{ __("Retry") }}
					</button>
				</div>
				<section
					v-if="error"
					class="pcal2-err-panel"
					role="alert"
					:data-error-code="error.code"
				>
					<FeatherIcon
						v-if="error.code === 'forbidden'"
						name="lock"
						class="mx-auto mb-2 size-8"
						aria-hidden="true"
					/>
					<h2>{{ errorTitle }}</h2>
					<p v-if="errorMessage">{{ errorMessage }}</p>
					<p v-if="error.code !== 'ledger_scope'" class="pcal2-reference">
						{{ __("Reference: {0}", [error.code]) }}
					</p>
					<button
						v-if="error.code === 'page_updated'"
						type="button"
						class="pcal2-btn pcal2-primary"
						@click="reloadPage"
					>
						{{ __("Reload") }}
					</button>
					<button
						v-else-if="error.retryable"
						type="button"
						class="pcal2-btn pcal2-primary"
						@click="refresh"
					>
						{{ __("Retry") }}
					</button>
				</section>
				<section
					v-else-if="!model.company && !model.booting"
					class="pcal2-panel"
					role="status"
				>
					<template v-if="model.companies?.length">
						<h2>{{ __("Choose a company to begin") }}</h2>
						<p>{{ __("Select a permitted company.") }}</p>
					</template>
					<template v-else>
						<h2>{{ __("No companies available") }}</h2>
						<p>{{ __("Ask your administrator for access to a company.") }}</p>
					</template>
				</section>
				<template v-else>
					<CalendarBanners
						:overview="model.overview"
						:books="visibleBooks"
						:context="model.context"
						:format="format"
						:view="model.view"
						:basis="model.amountBasis"
						@retry="refresh"
					/>
					<p
						v-for="book in overdueBooks"
						:key="book.ym"
						class="pcal2-calendar-stamp"
						role="status"
					>
						{{
							__("Calendar for {0} as of {1} · updating…", [
								format.date(book.period.from, { month: "long", year: "numeric" }),
								format.stamp(book.as_of),
							])
						}}
					</p>
					<div
						class="pcal2-calendar-column"
						:class="{ 'pcal2-updating': updating }"
						:data-fade="dataFade"
					>
						<CalendarHeadlines
							:overview="model.overview"
							:book="currentMonth"
							:ym="model.ym"
							:basis="model.amountBasis"
							:format="format"
							@open-list="openList"
							@breakup="openMonth"
						/>
						<CalendarGrid
							:book="currentMonth"
							:books="visibleBooks"
							:ym="model.ym"
							:week="week"
							:selected="model.selectedDate"
							:today="today"
							:first-weekday="model.context?.formats.date.first_weekday"
							:display="model.display"
							:basis="model.amountBasis"
							:format="format"
							:can-prev="!!canMove(-1)"
							:can-next="!!canMove(1)"
							:today-enabled="todayEnabled"
							@move="move"
							@today="goToday"
							@display="setFilter('display', $event)"
							@select="openDay"
							@refused="refuseLedger"
						/>
						<OutstandingPanel
							:overview="model.overview"
							:format="format"
							@open-list="openList"
						/>
						<AboutReport :stamp="stamp" />
					</div>
				</template>
			</div>
		</main>
		<CalendarDetails
			v-if="panel && !listRequest && !sheetHeld"
			v-bind="panel"
			:book="panelBook"
			:basis="model.amountBasis"
			:view="model.view"
			:format="format"
			:focus-invoices="returnToSheet"
			:notice="notice"
			@close="closePanel"
			@open-list="openList"
		/>
		<component
			:is="ListDialog"
			v-if="ListDialog && listRequest"
			:request="listRequest"
			:formats="model.context?.formats"
			:context="listContext"
			@currency="setFilter('currency', $event)"
			@close="closeList"
			@refused="refuseLedger"
		/>
		<Teleport to="body">
			<div v-if="notice && !panel" class="pcal-overlay pcal-v2-list-notice" role="status">
				{{ notice }}
			</div>
		</Teleport>
	</div>
</template>

<script setup>
import { computed, nextTick, onMounted, onScopeDispose, ref, shallowRef, watch } from "vue";
import { useRouter } from "vue-router";
import { Breadcrumbs, FeatherIcon } from "frappe-ui";
import LayoutHeader from "@/components/LayoutHeader.vue";
import { usePaymentCalendarV2 } from "@/composables/usePaymentCalendarV2";
import { report } from "@/lib/errorReporter";
import { __ } from "@/lib/i18n";
import { useJarvisTheme } from "@/theme";
import AboutReport from "./AboutReport.vue";
import CalendarBanners from "./CalendarBanners.vue";
import CalendarDetails from "./CalendarDetails.vue";
import CalendarFilters from "./CalendarFilters.vue";
import CalendarGrid from "./CalendarGrid.vue";
import CalendarHeadlines from "./CalendarHeadlines.vue";
import OutstandingPanel from "./OutstandingPanel.vue";
import { withinMonth } from "./calendarDates";
import { paymentFormatter } from "./format";
import "./tokens.css";
import "./paymentCalendarV2.css";

const {
	model,
	today,
	week,
	currentMonth,
	visibleBooks,
	listContext,
	error,
	refreshFailed,
	chooseCompany,
	setFilter,
	selectDate,
	canMove,
	move,
	goToday,
	refresh,
	refuseLedger,
	saveSelection,
} = usePaymentCalendarV2();

const { effectiveDark: dark, toggleTheme } =
	typeof window.matchMedia === "function" ? useJarvisTheme() : {};
const themeLabel = computed(() => (dark?.value ? __("Light mode") : __("Dark mode")));
const breadcrumbs = [
	{ label: __("Dashboards"), route: { name: "DashboardsPage", hash: "#saved" } },
	{ label: __("Payment Calendar") },
];
const format = computed(() =>
	paymentFormatter(model.context?.formats, model.context?.company.currency)
);
const stamp = computed(() => format.value.stamp(model.overview?.as_of));
const busy = computed(() => model.booting || (model.company && !model.overview));
const updating = computed(
	() =>
		model.refreshing ||
		model.overview?.state === "refreshing" ||
		visibleBooks.value.some((book) => book?.state === "refreshing")
);
const dataFade = ref(null);
const overdueBooks = computed(() => visibleBooks.value.filter((book) => book?.refresh_overdue));
const terminalError = computed(() =>
	["forbidden", "ledger_scope", "page_updated"].includes(error.value?.code)
);
const todayEnabled = computed(() => withinMonth(today.value.slice(0, 7), model.context?.nav));
const staleText = computed(() =>
	stamp.value
		? __("Could not refresh. Showing data as of {0}.", [stamp.value])
		: __("Could not refresh. Showing the last data.")
);
const errorTitle = computed(() => {
	switch (error.value?.code) {
		case "forbidden":
			return __("No access to the Payment Calendar");
		case "page_updated":
			return __("Page updated.");
		case "temporarily_unavailable":
			return __("Payment Calendar is temporarily unavailable");
		default:
			return __("Payment Calendar is unavailable");
	}
});
const errorMessage = computed(() => {
	switch (error.value?.code) {
		case "ledger_scope":
			return __(
				"Your User Permissions limit the ledger entries that you can see. The Payment Calendar cannot show correct totals for these permissions. Use the Accounts Receivable and Accounts Payable reports."
			);
		case "forbidden":
			return __(
				"You do not have access to this calendar. It needs report access, read access to invoices, Payment Entry and Journal Entry, and access to this company. Ask your administrator."
			);
		case "page_updated":
			return __("Reload the page to continue.");
		case "invalid_request":
			return __(
				"The payment data request was invalid. Reload the page. If this continues, contact support."
			);
		case "rate_limited":
			return __("Try again in a few minutes.");
		default:
			return __("Unable to load payment data. Please try again.");
	}
});

const heading = ref(null);
const router = useRouter();
const handedConv = window.history.state?.chatConv;
const chatConv = typeof handedConv === "string" ? handedConv : "";
const backLabel = __("Back to chat");
const CONVERSATION_ROUTE = "Conversation";

onMounted(() => {
	if (window.history.state?.fromChat === true) {
		heading.value?.focus();
		window.history.replaceState({ ...window.history.state, fromChat: undefined }, "");
	}
});

function backToChat() {
	const target = { name: CONVERSATION_ROUTE, params: { id: chatConv } };
	if (window.history.state?.back === router.resolve(target).fullPath) router.back();
	else router.push(target);
}

const panel = shallowRef(null);
const panelBook = computed(() => panel.value && model.calendars[panel.value.ym]);
const listRequest = shallowRef(null);
const ListDialog = shallowRef(null);
const returnToSheet = ref(false);
const notice = ref("");
// The sheet comes back one task after the list closes. Chrome applies the default action of the
// Escape key that closed the list after the keydown handlers and their microtasks have run. A sheet
// that opened inside that window would take the same keypress and close at once.
const sheetHeld = ref(false);
let panelOpener;
let listOpener;
let noticeTimer;
let heldTimer;
let showedData = false;

watch(
	[visibleBooks, () => model.overview, () => model.amountBasis],
	([books, overview], [, previousOverview]) => {
		const hasCalendar = books.some((book) => book?.days);
		const hasHeadlines = !!overview && overview.state !== "calculating";
		if (!showedData) {
			showedData = hasCalendar && hasHeadlines;
			return;
		}
		if (hasCalendar || (hasHeadlines && overview !== previousOverview)) {
			dataFade.value = dataFade.value === "first" ? "second" : "first";
		}
	}
);
watch([() => model.company, () => model.view, error], () => {
	if (listRequest.value) closeList();
	if (panel.value) closePanel();
});
// A Refresh the user asked for says when it finished, for a reader who cannot see the stamp change.
// A failed Refresh also ends `refreshing`, but then the stale line already says the data is old.
watch(
	() => model.refreshing,
	(now, before) => {
		if (!before || now || !stamp.value || refreshFailed.value || error.value) return;
		showNotice(__("Updated: as of {0}", [stamp.value]));
	}
);
onScopeDispose(() => {
	clearTimeout(noticeTimer);
	clearTimeout(heldTimer);
});

function openDay(date, opener) {
	selectDate(date);
	openPanel({ kind: "day", date, ym: date.slice(0, 7) }, opener);
}

function openMonth(opener) {
	openPanel({ kind: "month", ym: model.ym }, opener);
}

function openPanel(selection, opener) {
	notice.value = "";
	panelOpener = opener;
	returnToSheet.value = false;
	panel.value = selection;
}

function closePanel() {
	notice.value = "";
	panel.value = null;
	const target = panelOpener;
	panelOpener = null;
	restoreFocus(target);
}

// The list dialog loads on the first click. A failed load shows a notice, and the next click tries again.
async function openList(selection, opener) {
	const request = { company: model.company, ...selection };
	listOpener = opener;
	if (!ListDialog.value) {
		showNotice(__("Loading the invoice list…"), 0);
		try {
			ListDialog.value = (
				await import("@/components/payment-calendar-v2/ListDialog.vue")
			).default;
		} catch (failure) {
			report({
				error_code: "chunk_load",
				error_class: "PaymentCalendarListChunk",
				message: `ListDialog did not load: ${failure?.name}`,
			});
			showNotice(__("Invoice list is unavailable. Try again."));
			return;
		}
		notice.value = "";
	}
	if (request.company === model.company && !error.value) listRequest.value = request;
}

function closeList() {
	returnToSheet.value = !!panel.value;
	listRequest.value = null;
	if (panel.value) {
		sheetHeld.value = true;
		clearTimeout(heldTimer);
		heldTimer = setTimeout(() => {
			sheetHeld.value = false;
		}, 0);
	}
	const target = listOpener;
	listOpener = null;
	if (!panel.value) restoreFocus(target);
}

function restoreFocus(target) {
	void nextTick(() =>
		(target?.isConnected ? target : heading.value)?.focus({ preventScroll: true })
	);
}

// A short message in the status area. A wait of 0 keeps it until the next message.
function showNotice(text, wait = 4000) {
	clearTimeout(noticeTimer);
	notice.value = text;
	if (!wait) return;
	noticeTimer = setTimeout(() => {
		notice.value = "";
	}, wait);
}

function reloadPage() {
	window.location.reload();
}
</script>
