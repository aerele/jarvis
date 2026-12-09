import { computed, onMounted, onScopeDispose, reactive, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import * as api from "@/api/paymentCalendarV2";
import { addDays, addMonths, msUntilSiteMidnight, siteToday } from "@/lib/paymentCalendar/dates";
import { isJobState, safeError } from "@/lib/paymentCalendar/polling";
import {
	clampMonth,
	DISPLAYS,
	isMonth,
	weekDates,
	withinMonth,
} from "@/pages/payment-calendar-v2/calendarDates";
import { pollPaymentCalendar } from "./paymentCalendarV2Polling";

const ACTIVE = ["calculating", "preparing", "refreshing"];
const holds = (data) => !!data && !isJobState(data);

export function usePaymentCalendarV2() {
	const route = useRoute();
	const router = useRouter();
	const model = reactive({
		companies: [],
		companyCursor: null,
		companiesBusy: false,
		companiesError: false,
		companyQuery: "",
		company: "",
		context: null,
		overview: null,
		calendars: {},
		calendarErrors: {},
		overviewStale: false,
		calendarStale: {},
		booting: true,
		error: null,
		overviewError: null,
		refreshing: false,
		preferenceError: false,
		view: "due",
		amountBasis: "grand",
		currency: "company",
		display: "month",
		ym: "",
		selectedDate: "",
	});
	let stored;
	let companyRun = 0;
	let companiesRun = 0;
	let preparingRetried = "";
	let bootstrapRun = 0;
	let overviewStop;
	let calendarKey;
	let midnightTimer;
	let queuedPreference;
	let saving = false;
	let disposed = false;
	const calendarStops = new Map();

	const today = computed(() => model.overview?.today || model.context?.today || "");
	const week = computed(() =>
		weekDates(model.selectedDate, model.context?.formats.date.first_weekday)
	);
	const months = computed(() => {
		if (!model.ym) return [];
		if (model.display !== "week") return [model.ym];
		const neighbors = week.value.map((date) => date.slice(0, 7));
		return [...new Set([model.ym, ...neighbors])].filter((month) =>
			withinMonth(month, model.context?.nav)
		);
	});
	const monthKey = computed(() => [...months.value].sort().join(","));
	const error = computed(
		() => model.error || model.overviewError || Object.values(model.calendarErrors)[0]
	);
	// A refresh failed while figures were on the screen. The figures stay and a line says so.
	const refreshFailed = computed(
		() => model.overviewStale || Object.keys(model.calendarStale).length > 0
	);
	// The picker keeps the chosen company even when a search does not list it.
	const companyOptions = computed(() => {
		const names = model.companies.map((row) => row.name);
		if (!model.company || names.includes(model.company)) return model.companies;
		return [{ name: model.company }, ...model.companies];
	});
	const currentMonth = computed(() => model.calendars[model.ym]);
	const visibleBooks = computed(() => months.value.map((month) => model.calendars[month]));
	const listContext = computed(
		() =>
			model.context && {
				...model.context,
				view: model.view,
				currency: model.currency,
				amount_basis: model.amountBasis,
				ym: model.ym,
			}
	);

	onMounted(initialize);
	onScopeDispose(() => {
		disposed = true;
		stopReads();
		clearTimeout(midnightTimer);
	});
	watch(
		() => route.query,
		() => {
			if (!model.booting && model.context) applyQuery();
		}
	);
	watch([() => model.view, monthKey], () => {
		if (!model.context || !model.ym || calendarKey === readKey()) return;
		const restartOverview =
			!model.overview || ACTIVE.includes(model.overview.state) || model.refreshing;
		if (restartOverview) startOverview();
		startCalendars();
	});

	async function initialize() {
		const run = ++bootstrapRun;
		model.booting = true;
		model.error = null;
		const [companies, preferences] = await Promise.all([
			api.listCompanies(),
			api.getPreferences(),
		]);
		if (disposed || run !== bootstrapRun) return;
		model.booting = false;
		if (!companies?.ok) {
			model.error = safeError(companies);
			return;
		}
		model.companies = companies.data.rows;
		model.companyCursor = companies.data.next_cursor;
		stored = preferences?.ok ? preferences.data : null;
		if (stored?.company || model.companies[0]) {
			await chooseCompany(stored?.company || model.companies[0].name, { initial: true });
		}
	}

	async function moreCompanies() {
		if (model.companiesBusy || !model.companyCursor) return;
		const run = ++companiesRun;
		model.companiesBusy = true;
		model.companiesError = false;
		const result = await api.listCompanies({
			txt: model.companyQuery,
			cursor: model.companyCursor,
		});
		if (disposed || run !== companiesRun) return;
		model.companiesBusy = false;
		// A stale cursor restarts the company list only. The page figures stay.
		if (result?.code === "cursor_stale") return searchCompanies(model.companyQuery);
		model.companiesError = !result?.ok;
		if (!result?.ok) return;
		const names = new Set(model.companies.map((row) => row.name));
		model.companies.push(...result.data.rows.filter((row) => !names.has(row.name)));
		model.companyCursor = result.data.next_cursor;
	}

	// The first page of the companies that match the text (list_companies takes `txt`).
	async function searchCompanies(txt = "") {
		const run = ++companiesRun;
		model.companyQuery = txt;
		model.companiesBusy = true;
		model.companiesError = false;
		const result = await api.listCompanies({ txt });
		if (disposed || run !== companiesRun) return;
		model.companiesBusy = false;
		model.companiesError = !result?.ok;
		if (!result?.ok) return;
		model.companies = result.data.rows;
		model.companyCursor = result.data.next_cursor;
	}

	function refuseLedger() {
		companyRun += 1;
		stopReads();
		clearTimeout(midnightTimer);
		queuedPreference = null;
		Object.assign(model, {
			context: null,
			overview: null,
			calendars: {},
			calendarErrors: {},
			calendarStale: {},
			overviewError: null,
			overviewStale: false,
			refreshing: false,
			preferenceError: false,
			error: { code: "ledger_scope", state: "forbidden", retryable: false },
		});
	}

	async function chooseCompany(company, { initial = false } = {}) {
		const run = ++companyRun;
		stopReads();
		clearTimeout(midnightTimer);
		Object.assign(model, {
			company,
			context: null,
			overview: null,
			calendars: {},
			calendarErrors: {},
			error: null,
			overviewError: null,
			refreshing: false,
		});
		const result = await api.getContext({ company });
		if (disposed || run !== companyRun) return;
		if (!result?.ok) {
			if (result?.code === "ledger_scope") return refuseLedger();
			model.error = safeError(result);
			return;
		}
		if (!model.companies.some((row) => row.name === company))
			model.companies.unshift(result.data.company);
		model.context = result.data;
		applyQuery();
		void syncQuery();
		startOverview(1);
		startCalendars();
		scheduleMidnight();
		if (!initial) saveSelection();
	}

	function applyQuery() {
		const { query } = route;
		model.view = option(api.VIEWS, [query.view, query.basis, stored?.view], "due");
		model.amountBasis = option(
			api.AMOUNT_BASES,
			[query.amount_basis, query.amountBasis, stored?.amount_basis],
			"grand"
		);
		model.currency = option(api.CURRENCY_MODES, [query.currency, stored?.currency], "company");
		model.display = option(DISPLAYS, [query.display], "month");
		const ym = clampMonth(
			isMonth(query.ym) ? query.ym : today.value.slice(0, 7),
			model.context?.nav
		);
		const day = addDays(query.day, 0);
		if (day && day.slice(0, 7) === ym) model.selectedDate = day;
		else if (ym !== model.ym || !model.selectedDate) model.selectedDate = defaultDate(ym);
		model.ym = ym;
	}

	function syncQuery({ clearDay = false } = {}) {
		const { basis, amountBasis, ...query } = route.query;
		const next = {
			...query,
			view: model.view,
			amount_basis: model.amountBasis,
			currency: model.currency,
			ym: model.ym,
			display: model.display,
		};
		if (clearDay && query.day !== undefined) next.day = undefined;
		if (
			basis === undefined &&
			amountBasis === undefined &&
			Object.keys(next).every((key) => next[key] === query[key])
		)
			return;
		return router.replace({ query: next, hash: route.hash });
	}

	function setFilter(field, value) {
		if (model[field] === value) return;
		model[field] = value;
		void syncQuery();
		if (field !== "display") saveSelection();
	}

	function selectDate(date) {
		if (!withinMonth(date.slice(0, 7), model.context?.nav)) return;
		model.selectedDate = date;
		model.ym = date.slice(0, 7);
		void syncQuery({ clearDay: true });
	}

	function defaultDate(ym) {
		return today.value.startsWith(ym + "-") ? today.value : ym + "-01";
	}

	function nextDate(step) {
		if (model.display !== "week") return defaultDate(addMonths(model.ym, step));
		const date = addDays(model.selectedDate, step * 7);
		const nav = model.context?.nav;
		if (withinMonth(date.slice(0, 7), nav)) return date;
		return (
			weekDates(date, model.context?.formats.date.first_weekday).find((day) =>
				withinMonth(day.slice(0, 7), nav)
			) || ""
		);
	}

	function canMove(step) {
		const date = nextDate(step);
		return (
			!!date && withinMonth(date.slice(0, 7), model.context?.nav) && !weekEdgeBlocked(step)
		);
	}

	function weekEdgeBlocked(step) {
		if (model.display !== "week") return false;
		const edge = step < 0 ? week.value[0] : week.value.at(-1);
		return !edge || !withinMonth(addDays(edge, step).slice(0, 7), model.context?.nav);
	}

	function startOverview(refresh = 0) {
		overviewStop?.();
		const company = model.company;
		const run = companyRun;
		model.overviewError = null;
		model.overviewStale = false;
		model.refreshing = !!refresh && !!model.overview;
		overviewStop = pollPaymentCalendar(
			(first) => api.getOverview({ company, refresh: first ? refresh : 0 }),
			(data, issue, kept) => {
				if (issue?.code === "ledger_scope") return refuseLedger();
				// A refresh the user asked for lasts until an answer that is no longer "refreshing".
				model.refreshing = !kept && model.refreshing && data?.state === "refreshing";
				if (kept) {
					model.overviewStale = true;
					return;
				}
				const previous = model.overview;
				model.overview = data;
				model.overviewError = issue;
				model.overviewStale = false;
				if (data && calendarsAreOld(previous, data)) startCalendars();
			},
			() => !disposed && run === companyRun,
			{ holdsData: () => holds(model.overview) }
		);
	}

	// The month books were read next to an older overview. Read them again when the overview has moved
	// on: its preparation or refresh ended, its stamp changed, or a book still waits for the open figures.
	function calendarsAreOld(previous, overview) {
		if (isJobState(overview)) return false;
		if (!previous) {
			return (
				months.value.some((ym) => model.calendars[ym]?.open_state === "preparing") &&
				retryOnce()
			);
		}
		if (previous.state === "preparing") return true;
		if (previous.state === "refreshing" && overview.state !== "refreshing") return true;
		return !!overview.as_of?.at && previous.as_of?.at !== overview.as_of.at;
	}

	// One re-read per selection for a book that is "preparing" next to an overview that is ready.
	function retryOnce() {
		const key = readKey();
		if (preparingRetried === key) return false;
		preparingRetried = key;
		return true;
	}

	function readKey() {
		return JSON.stringify([model.company, model.view, monthKey.value]);
	}

	function startCalendars() {
		calendarKey = readKey();
		const company = model.company;
		const view = model.view;
		const run = companyRun;
		for (const stop of calendarStops.values()) stop();
		calendarStops.clear();
		model.calendarErrors = {};
		model.calendarStale = {};
		model.calendars = Object.fromEntries(
			months.value
				.filter((month) => model.calendars[month]?.view === view)
				.map((month) => [month, model.calendars[month]])
		);
		for (const ym of months.value) {
			const stop = pollPaymentCalendar(
				() => api.getCalendar({ company, view, ym }),
				(data, issue, kept) => {
					if (issue?.code === "ledger_scope") return refuseLedger();
					if (kept) {
						model.calendarStale[ym] = true;
						return;
					}
					delete model.calendarStale[ym];
					if (issue) model.calendarErrors[ym] = issue;
					model.calendars[ym] = data;
					if (data?.open_state === "preparing" && holds(model.overview) && retryOnce()) {
						startCalendars();
					}
				},
				() =>
					!disposed &&
					run === companyRun &&
					model.view === view &&
					months.value.includes(ym),
				{ holdsData: () => holds(model.calendars[ym]) }
			);
			calendarStops.set(ym, stop);
		}
	}

	function refresh() {
		if (!model.context)
			return model.company ? chooseCompany(model.company, { initial: true }) : initialize();
		startOverview(1);
		startCalendars();
	}

	function scheduleMidnight() {
		clearTimeout(midnightTimer);
		if (!model.context) return;
		const zone = model.context.formats.date.time_zone;
		// A zone that Intl rejects has no midnight to wait for.
		if (!siteToday(zone)) return;
		midnightTimer = setTimeout(() => {
			startOverview();
			startCalendars();
			scheduleMidnight();
		}, msUntilSiteMidnight(zone) + 20);
	}

	function stopReads() {
		overviewStop?.();
		for (const stop of calendarStops.values()) stop();
		calendarStops.clear();
	}

	async function saveSelection() {
		if (!model.context || disposed) return;
		queuedPreference = {
			company: model.company,
			view: model.view,
			amount_basis: model.amountBasis,
			currency: model.currency,
		};
		if (saving) return;
		saving = true;
		while (queuedPreference && !disposed) {
			const selection = queuedPreference;
			queuedPreference = null;
			const result = await api.setPreferences(selection);
			if (disposed || queuedPreference || model.company !== selection.company) continue;
			model.preferenceError = !result?.ok;
			if (result?.ok) stored = selection;
		}
		saving = false;
	}

	return {
		model,
		today,
		week,
		currentMonth,
		refreshFailed,
		companyOptions,
		searchCompanies,
		visibleBooks,
		listContext,
		error,
		chooseCompany,
		moreCompanies,
		setFilter,
		selectDate,
		canMove,
		refresh,
		refuseLedger,
		saveSelection,
		move: (step) => canMove(step) && selectDate(nextDate(step)),
		goToday: () => selectDate(today.value),
	};
}

function option(allowed, candidates, fallback) {
	return candidates.find((candidate) => allowed.includes(candidate)) ?? fallback;
}
