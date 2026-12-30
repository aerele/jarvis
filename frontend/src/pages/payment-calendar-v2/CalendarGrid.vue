<template>
	<span class="sr-only" role="status" aria-live="polite">{{
		loading ? __("Loading the calendar…") : ""
	}}</span>
	<section class="pcal2-cal" :aria-label="__('Calendar')" :aria-busy="loading">
		<div class="pcal2-calendar-toolbar">
			<div class="pcal2-month-nav">
				<button
					type="button"
					class="pcal2-icon-btn"
					:disabled="!canPrev"
					:aria-label="display === 'week' ? __('Previous week') : __('Previous month')"
					@click="$emit('move', -1)"
				>
					<span aria-hidden="true">‹</span>
				</button>
				<h2 :aria-label="headingLabel" aria-live="polite">{{ title }}</h2>
				<button
					type="button"
					class="pcal2-icon-btn"
					:disabled="!canNext"
					:aria-label="display === 'week' ? __('Next week') : __('Next month')"
					@click="$emit('move', 1)"
				>
					<span aria-hidden="true">›</span>
				</button>
				<button
					type="button"
					class="pcal2-btn-sm"
					:disabled="!todayEnabled"
					@click="$emit('today')"
				>
					{{ __("Today") }}
				</button>
			</div>
			<div class="pcal2-segmented" role="group" :aria-label="__('Display')">
				<button
					v-for="[value, label] in displays"
					:key="value"
					type="button"
					:aria-pressed="display === value"
					@click="$emit('display', value)"
				>
					{{ label }}
				</button>
			</div>
		</div>
		<p
			v-if="display === 'month'"
			class="pcal2-month-scroll-hint"
			:style="{ visibility: loading ? 'hidden' : undefined }"
			aria-hidden="true"
		>
			{{ __("Scroll sideways to see all days.") }}
		</p>
		<div
			v-if="display === 'month' || (loading && display !== 'week')"
			ref="scroller"
			class="pcal2-month-scroll"
			:tabindex="loading ? -1 : 0"
			:role="loading ? undefined : 'region'"
			:aria-label="
				loading ? undefined : __('Monthly calendar; scroll horizontally to view all dates')
			"
			:aria-hidden="loading || undefined"
		>
			<div
				class="pcal2-cal-grid"
				:class="{ 'pcal2-skeleton-grid': loading }"
				:role="loading ? undefined : 'group'"
				:aria-label="loading ? undefined : headingLabel"
				@keydown="moveFocus"
			>
				<div
					v-for="date in month.slice(0, 7)"
					:key="date"
					class="pcal2-wd"
					aria-hidden="true"
				>
					<template v-if="showWeekdays">{{ weekdayLabel(date) }}</template>
					<template v-else>&nbsp;</template>
				</div>
				<template v-for="date in month" :key="date">
					<div
						v-if="loading"
						class="pcal2-day pcal2-skeleton-day"
						:class="{ 'pcal2-we': showWeekdays && weekend(date) }"
					>
						<span class="pcal2-skeleton-mark pcal2-dn"></span>
						<span class="pcal2-skeleton-mark pcal2-skeleton-day-bar"></span>
						<span class="pcal2-skeleton-mark pcal2-skeleton-day-bar"></span>
					</div>
					<div
						v-else-if="!date.startsWith(ym)"
						class="pcal2-day pcal2-adj"
						:class="{ 'pcal2-we': weekend(date) }"
						aria-hidden="true"
					>
						<span class="pcal2-dn">{{ dayNumber(date) }}</span>
					</div>
					<CalendarDayCell
						v-else
						:date="date"
						:day="days[date]?.day"
						:book="book"
						:basis="basis"
						:format="format"
						:today="date === today"
						:selected="date === selected"
						:tab-stop="date === focusDate"
						@focus="focusDate = date"
						@open="select(date, $event)"
						@pointerenter="enter($event, date, days[date]?.day, days[date]?.book)"
						@pointerleave="leave"
					/>
				</template>
			</div>
		</div>
		<div
			v-else-if="display === 'week'"
			class="pcal2-week-grid"
			:class="{ 'pcal2-skeleton-grid': loading }"
			:aria-hidden="loading || undefined"
			@keydown="moveFocus"
		>
			<template v-for="date in week" :key="date">
				<div
					v-if="loading"
					class="pcal2-day pcal2-day-week pcal2-skeleton-day"
					:class="{ 'pcal2-we': showWeekdays && weekend(date) }"
				>
					<span class="pcal2-day-heading">
						<span class="pcal2-skeleton-mark pcal2-dn"></span>
						<span class="pcal2-day-weekday" :class="{ invisible: !showWeekdays }">
							{{ weekdayLabel(date) }}
						</span>
					</span>
					<span class="pcal2-skeleton-mark pcal2-skeleton-day-bar"></span>
					<span class="pcal2-skeleton-mark pcal2-skeleton-day-bar"></span>
				</div>
				<CalendarDayCell
					v-else
					variant="week"
					:weekday-label="weekdayLabel(date)"
					:date="date"
					:day="days[date]?.day"
					:book="days[date]?.book"
					:basis="basis"
					:format="format"
					:today="date === today"
					:selected="date === selected"
					:tab-stop="date === focusDate"
					:disabled="!days[date]"
					@focus="focusDate = date"
					@open="select(date, $event)"
					@pointerenter="enter($event, date, days[date]?.day, days[date]?.book)"
					@pointerleave="leave"
				/>
			</template>
		</div>
		<p v-else-if="!list.length" class="pcal2-empty" role="status">{{ emptyText }}</p>
		<div
			v-else
			class="pcal2-table-wrap"
			tabindex="0"
			role="region"
			:aria-label="__('Days with items, scrolls horizontally')"
			@keydown="moveFocus"
		>
			<table class="pcal2-tbl">
				<thead>
					<tr>
						<th
							v-for="(label, index) in columns"
							:key="label"
							scope="col"
							:class="{ 'pcal2-num': index }"
						>
							{{ label }}
						</th>
					</tr>
				</thead>
				<tbody>
					<tr
						v-for="day in list"
						:key="day.date"
						:class="{ 'pcal2-sel': day.date === selected }"
					>
						<td>
							<button
								type="button"
								class="pcal2-linkbtn"
								:data-date="day.date"
								:aria-pressed="day.date === selected"
								aria-haspopup="dialog"
								:aria-label="ariaLabel(day.date)"
								@click="select(day.date, $event.currentTarget)"
							>
								{{ format.date(day.date) }}
							</button>
						</td>
						<td
							v-for="row in Object.values(detailRows(day.date))"
							:key="row.label"
							class="pcal2-num"
							:class="row.className"
						>
							<span :title="row.title">{{ row.text }}</span>
						</td>
					</tr>
				</tbody>
			</table>
		</div>
		<p class="pcal2-legend">
			{{
				__(
					"Grand Total includes taxes. Net = Receive − Pay using {0} ({1}). Grand Total and Outstanding amounts stay unchanged.",
					[basisTitle(basis), basisTax(basis)]
				)
			}}
			{{
				display !== "list"
					? __("Green: positive net · Orange: zero net · Red: negative net.")
					: ""
			}}
			<strong v-if="emptyMonth(book)">{{ __("No invoices in this month.") }}</strong>
			<span class="pcal2-narrow-hint">{{ __("Select a day to see its details.") }}</span>
		</p>
		<CalendarDayPreview
			v-if="shown"
			v-bind="shown"
			:answer-of="answerOf"
			:format="format"
			@keep="keep"
			@leave="leave"
		/>
	</section>
</template>

<script setup>
import { computed, nextTick, ref, watch } from "vue";
import { __ } from "@/lib/i18n";
import { addDays } from "@/lib/paymentCalendar/dates";
import { dayAriaLabel } from "./dayAriaLabel";
import { monthDates, weekDates, weekday } from "./calendarDates";
import CalendarDayCell from "./CalendarDayCell.vue";
import CalendarDayPreview from "./CalendarDayPreview.vue";
import { useDayPreview } from "./useDayPreview";
import {
	balance,
	basisMasked,
	basisTax,
	basisTitle,
	differenceText,
	emptyMonth,
	forbidden,
	hasInvoices,
	openFigure,
	SIDES,
} from "./figures";

const props = defineProps({
	book: Object,
	books: Array,
	selected: String,
	today: String,
	ym: String,
	week: Array,
	display: String,
	basis: String,
	format: Object,
	firstWeekday: String,
	canPrev: Boolean,
	canNext: Boolean,
	todayEnabled: Boolean,
});
const emit = defineEmits(["move", "today", "display", "select", "refused"]);
const { shown, answerOf, enter, keep, leave, close } = useDayPreview((code) =>
	emit("refused", code)
);
const scroller = ref(null);
const focusDate = ref(props.selected);
const displays = [
	["month", __("Month")],
	["week", __("Week")],
	["list", __("List")],
];
const month = computed(() => {
	const ym = props.ym || new Date().toISOString().slice(0, 7);
	const dates = monthDates(ym, props.firstWeekday);
	// Keep the five-row minimum when February fills exactly four weeks.
	if (dates.length !== 28) return dates;
	return [...dates, ...weekDates(addDays(dates.at(-1), 1), props.firstWeekday)];
});
const loading = computed(
	() =>
		!props.book?.days || (props.display === "week" && props.books.some((book) => !book?.days))
);
const showWeekdays = computed(() => !loading.value || !!props.firstWeekday);
const days = computed(() =>
	Object.fromEntries(
		props.books.flatMap((book) => (book?.days ?? []).map((day) => [day.date, { day, book }]))
	)
);
const list = computed(() => (props.book?.days ?? []).filter(hasInvoices));
const monthTitle = computed(() =>
	props.format.date(props.ym && props.ym + "-01", { month: "long", year: "numeric" })
);
const title = computed(() => {
	if (props.display !== "week" || !props.week.length) return monthTitle.value;
	const from = props.format.reportDate(
		props.week[0],
		props.week[0].slice(0, 4) !== props.week.at(-1).slice(0, 4)
	);
	const to = props.format.reportDate(props.week.at(-1));
	return __("{0} – {1}", [from, to]);
});
const headingLabel = computed(() =>
	props.display === "week" ? __("Week of {0}", [title.value]) : title.value
);
const columns = computed(() => [
	__("Date"),
	__("Sales {0}", [basisTitle(props.basis)]),
	__("Purchase {0}", [basisTitle(props.basis)]),
	__("Net Difference"),
	__("Outstanding Receivable"),
	__("Outstanding Payable"),
]);
const emptyText = computed(() => {
	const { book } = props;
	if (emptyMonth(book)) return __("No invoices in this month.");
	if (SIDES.some((side) => basisMasked(book, side))) {
		return book?.view === "due"
			? __("You do not have permission to view Due Date")
			: __("You do not have permission to view Posting Date");
	}
	// A side that is allowed but sends no count is not an empty side: fail closed.
	const unknown = SIDES.some(
		(side) => !forbidden(book?.access, side) && book?.month?.[side]?.count == null
	);
	return unknown ? __("Hidden") : __("No invoices.");
});

// The popup belongs to the figures it opened on.
watch([() => props.books, () => props.display, () => props.ym], close);
watch([() => props.selected, () => props.display], ([date]) => {
	focusDate.value = date;
});
watch([scroller, loading, () => props.selected], async () => {
	await nextTick();
	const scroll = scroller.value;
	const cell = scroll?.querySelector(".pcal2-day.pcal2-sel");
	if (!cell || scroll.scrollWidth <= scroll.clientWidth) return;
	const offset =
		cell.getBoundingClientRect().left -
		scroll.getBoundingClientRect().left +
		scroll.scrollLeft;
	scroll.scrollLeft = Math.max(0, offset - (scroll.clientWidth - cell.offsetWidth) / 2);
});

function select(date, opener) {
	close();
	emit("select", date, opener);
}

function weekdayLabel(date) {
	return props.format.date(date, { weekday: "short" });
}

function dayNumber(date) {
	return props.format.count(Number(date.slice(-2)));
}

function weekend(date) {
	// Fixed Sat/Sun tint. Deferred (EDG-m9): it will follow the site holiday list.
	return [0, 6].includes(weekday(date));
}

function ariaLabel(date) {
	return dayAriaLabel(
		date,
		days.value[date]?.day,
		days.value[date]?.book,
		props.basis,
		props.format
	);
}

function toneClass(value) {
	const polarity = balance(value);
	if (polarity === "positive") return "pcal2-pos-t";
	return polarity === "negative" ? "pcal2-neg-t" : undefined;
}

// The five figures of one day, by name: Sales, Purchase, Net Difference and the two open amounts.
function detailRows(date) {
	const { day, book } = days.value[date];
	const { format, basis } = props;
	const value = day.difference?.[basis];
	const open = (side, label) => {
		const figure = openFigure(day[side], book, side, format);
		return { label, ...figure, className: figure.updating ? "pcal2-updtxt" : undefined };
	};
	return {
		sales: { label: columns.value[1], text: format.money(day.receivable?.[basis]) },
		purchase: { label: columns.value[2], text: format.money(day.payable?.[basis]) },
		net: {
			label: columns.value[3],
			text: differenceText(value, format),
			className: toneClass(value),
		},
		receivable: open("receivable", columns.value[4]),
		payable: open("payable", columns.value[5]),
	};
}

function moveFocus(event) {
	const button = event.target.closest("button[data-date]");
	if (!button) return;
	const keys = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -1, ArrowDown: 1 };
	const buttons = [...event.currentTarget.querySelectorAll("button[data-date]:not(:disabled)")];
	const index = buttons.indexOf(button);
	let next = index + keys[event.key];
	if (props.display === "month") {
		const column = month.value.indexOf(button.dataset.date) % 7;
		const steps = { ...keys, ArrowUp: -7, ArrowDown: 7, Home: -column, End: 6 - column };
		if (!(event.key in steps)) return;
		next = Math.max(0, Math.min(buttons.length - 1, index + steps[event.key]));
	}
	const target = buttons[next];
	if (!target) return;
	event.preventDefault();
	target.focus();
	target.scrollIntoView?.({ block: "nearest", inline: "nearest" });
}
</script>
