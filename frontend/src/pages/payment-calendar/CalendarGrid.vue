<template>
	<section
		ref="root"
		class="pcal-cal"
		aria-label="Payment Calendar"
		:aria-busy="loading"
		@click.capture="onClickCapture"
		@focusin="onFocusIn"
		@focusout="onFocusOut"
		@keydown="onKeydown"
	>
		<div class="calendar-toolbar">
			<div class="month-nav">
				<button
					id="previous-month"
					class="icon-btn"
					aria-label="Previous month"
					:disabled="atStart"
					:title="atStart ? OUT_OF_RANGE : undefined"
					@click="browse(-1)"
				>
					‹
				</button>
				<h2 id="month-heading">{{ monthLabel(month) }}</h2>
				<button
					id="next-month"
					class="icon-btn"
					aria-label="Next month"
					:disabled="atEnd"
					:title="atEnd ? OUT_OF_RANGE : undefined"
					@click="browse(1)"
				>
					›
				</button>
				<button id="today-button" class="btn" @click="$emit('today')">Today</button>
			</div>
			<div class="view-controls">
				<span class="currency">{{ snapshot.currency }}</span>
				<div class="segmented" role="group" aria-label="Calendar display">
					<button
						v-for="choice in choices"
						:id="`${choice}-button`"
						:key="choice"
						:class="{ active: mode === choice }"
						:aria-pressed="mode === choice"
						@click="choose(choice)"
					>
						{{ choice[0].toUpperCase() + choice.slice(1) }}
					</button>
				</div>
			</div>
		</div>
		<p v-if="stateText || loadError" class="pcal-cal-state" role="status">
			<template v-if="loadError"
				>Couldn’t load this month.
				<template v-if="issue">{{ explain(issue.code) }} </template
				><button v-if="issue?.code !== 'forbidden'" @click="$emit('retry')">
					Retry
				</button></template
			>
			<template v-else>{{ stateText }}</template>
		</p>
		<CalendarWeekStrip
			v-if="narrow && mode !== 'month'"
			:selected="selected"
			:days="snapshot.projection.days"
			:scope="snapshot.scope"
			:trough-date="troughDate"
			@select="onSelect"
		/>
		<p v-if="mode === 'week'" class="week-help">
			Select a day. Swipe the week to move forward or back.
		</p>
		<template v-else-if="mode === 'month'">
			<p v-if="phoneMonth" class="phone-caption">{{ caption }}</p>
			<div class="grid" role="grid" :aria-label="monthLabel(month)">
				<div class="weekdays" role="row">
					<span v-for="name in WEEKDAYS" :key="name" role="columnheader">{{
						name
					}}</span>
				</div>
				<div v-for="(week, index) in weeks" :key="index" class="week" role="row">
					<div v-for="date in week" :key="date" role="gridcell">
						<CalendarDayCell
							:view="views.get(date)"
							:selected="date === selected"
							:tabbable="date === focusDate"
							:phone="phoneMonth"
							:trough="date === troughDate"
							@select="onSelect"
						/>
					</div>
				</div>
			</div>
			<section
				v-if="phoneMonth"
				ref="summaryLine"
				class="day-summary"
				aria-label="Selected day"
			>
				<template v-if="selectedView">
					<h3 class="day-summary-heading">{{ selectedView.summary.heading }}</h3>
					<p v-if="selectedView.summary.text" class="day-summary-text">
						{{ selectedView.summary.text }}
					</p>
					<template v-else>
						<div class="day-summary-amounts">
							<button
								v-for="side in selectedView.summary.sides"
								:key="side.side"
								type="button"
								class="amount-line"
								:class="{ incoming: side.side === 'Receivable' }"
								:aria-label="side.name"
								@click="onSelect(selectedView.date, side.side)"
							>
								<span class="label">{{ side.label }}</span
								><b>{{ side.amount }}</b>
							</button>
						</div>
						<p class="day-summary-net">{{ selectedView.summary.net }}</p>
					</template>
				</template>
				<p v-else class="day-summary-text">Select a day</p>
			</section>
		</template>
		<CalendarListView
			v-else
			ref="listView"
			:views="listDates.map((date) => views.get(date))"
			:selected="selected"
			:focus-date="focusDate"
			@select="onSelect"
		/>
		<p v-if="showNoData" class="calendar-unavailable">
			No payment or forecast data is available for {{ monthLabel(month) }}.
		</p>
		<footer class="calendar-footer">
			<div
				v-if="phoneMonth"
				class="phone-key"
				role="group"
				aria-label="Key to the month cells"
			>
				<span><i class="mark settled"></i>Settled</span>
				<span><i class="mark partial"></i>Partial</span>
				<span><i class="mark unpaid"></i>Unpaid</span>
				<span><i class="dot"></i>No dues</span>
				<span><b aria-hidden="true">★</b>Single invoice &gt;50%</span>
				<span>n/a net not available</span>
				<span>&mdash; no amounts or no data</span>
				<span><b aria-hidden="true">▲▼</b>{{ capLegend }}</span>
				<span
					>Net = scheduled receipts minus scheduled payments, not the closing
					balance</span
				>
			</div>
			<div v-else class="legend" role="group" aria-label="Supplier payment status">
				<span class="legend-title">Supplier status</span>
				<span><i class="green"></i>Settled</span>
				<span><i class="amber"></i>Partial</span>
				<span><i class="red"></i>Unpaid</span>
				<span><i></i>No dues</span>
				<span class="hotspot-legend"
					><b aria-hidden="true">★</b> Single invoice &gt;50%</span
				>
			</div>
		</footer>
	</section>
</template>
<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { addDays, isSelectable, monthGrid, monthLabel } from "@/lib/paymentCalendar/dates";
import { currencySymbol, topUnit, unitKey } from "@/lib/paymentCalendar/format";
import CalendarDayCell from "./CalendarDayCell.vue";
import CalendarListView from "./CalendarListView.vue";
import CalendarWeekStrip from "./CalendarWeekStrip.vue";
import { DayViews } from "./calendarDay";
import { explain } from "./messages";
import { useFigureFit } from "./useFigureFit";
import "./tokens.css";
import "./CalendarGrid.css";

const OUT_OF_RANGE = "Outside the calendar range";
// Sunday first, like monthGrid() in lib/paymentCalendar/dates.js: keep in sync with it.
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
// The phone layout starts at this container width (the template's 540 px breakpoint).
const PHONE_MAX_WIDTH = 540;

const props = defineProps({
	snapshot: { type: Object, required: true },
	selected: { type: String, required: true },
	month: { type: String, required: true },
	mode: { type: String, default: undefined },
	loading: { type: Boolean, default: false },
	waiting: { type: Boolean, default: false },
	loadError: { type: Boolean, default: false },
	// The core's refreshIssue ({ code }): explains a failed load; forbidden has no Retry.
	issue: { type: Object, default: null },
});
const emit = defineEmits(["select", "browse", "today", "retry", "update:mode"]);

const root = ref(null);
const listView = ref(null);
const scope = computed(() => props.snapshot.scope);

// Layout width: week mode follows the container, like the CSS.
const width = ref(0);
const narrow = computed(() => width.value > 0 && width.value <= PHONE_MAX_WIDTH);
let observer;
function watchLayoutWidth() {
	const layout = root.value?.closest(".pcal-layout");
	if (!layout) return;
	width.value = layout.clientWidth;
	if (typeof ResizeObserver === "undefined") return;
	observer = new ResizeObserver((entries) => (width.value = entries[0].contentRect.width));
	observer.observe(layout);
}
onMounted(() => {
	watchLayoutWidth();
	listView.value?.revealSelection();
});
onBeforeUnmount(() => observer?.disconnect());

const chosen = ref(props.mode ?? null);
watch(
	() => props.mode,
	(value) => (chosen.value = value ?? null)
);
const choices = computed(() => (narrow.value ? ["week", "month", "list"] : ["month", "list"]));
const mode = computed(() => {
	const wanted = chosen.value || (narrow.value ? "week" : "month");
	return choices.value.includes(wanted) ? wanted : "month";
});
function choose(choice) {
	clearTrough();
	chosen.value = choice;
	emit("update:mode", choice);
}

const atStart = computed(() => props.month <= scope.value.selectable_start.slice(0, 7));
const atEnd = computed(() => props.month >= scope.value.selectable_end.slice(0, 7));
const stateText = computed(() =>
	props.waiting ? "Waiting to load this month…" : props.loading ? "Loading values…" : ""
);

const grid = computed(() => monthGrid(props.month));
const weeks = computed(() =>
	Array.from({ length: grid.value.length / 7 }, (_, i) => grid.value.slice(i * 7, i * 7 + 7))
);
const listDates = computed(() => grid.value.filter((date) => date.startsWith(props.month)));
const visibleDates = computed(() =>
	mode.value === "month" ? grid.value : mode.value === "list" ? listDates.value : []
);
const views = computed(() => {
	const model = new DayViews(props);
	return new Map(grid.value.map((date) => [date, model.view(date)]));
});
const selectedView = computed(() => views.value.get(props.selected));
// The phone month view: compact net cells, the selected-day line, the caption and the key.
const phoneMonth = computed(() => narrow.value && mode.value === "month");
const caption = computed(() => {
	const { currency } = props.snapshot;
	return `Net per day in ${currencySymbol(currency)} \u00B7 ${unitKey(currency)}`;
});
const capLegend = computed(
	() => ` 1,000 ${topUnit(props.snapshot.currency)} or more, or does not fit; tap the day`
);
const summaryLine = ref(null);
useFigureFit(root, () => phoneMonth.value, [
	views,
	mode,
	narrow,
	() => props.month,
	() => props.selected,
]);
const showNoData = computed(
	() =>
		!props.loading &&
		!props.waiting &&
		!props.loadError &&
		!Object.keys(props.snapshot.projection.days).some((date) => date.startsWith(props.month))
);

const focusDate = ref(props.selected);
watch([() => props.month, () => props.selected, mode], () => {
	focusDate.value = visibleDates.value.includes(props.selected)
		? props.selected
		: visibleDates.value.find((date) => isSelectable(date, scope.value));
});
const onFocusIn = (event) => {
	const date = event.target.closest?.("[data-date]")?.dataset.date;
	if (date) focusDate.value = date;
};

// Trough jump: the date a "View {date}" jump landed on keeps its outline until its first
// blur. One reactive date means one target; a jump to a date not drawn yet waits (pending).
const troughDate = ref("");
let pendingTrough = "";
const clearTrough = () => {
	troughDate.value = "";
	pendingTrough = "";
};
async function revealTrough(date) {
	troughDate.value = "";
	pendingTrough = date;
	chosen.value = null; // default view: week on a phone, else month (leaves the list)
	await nextTick();
	await landTrough();
}
async function landTrough() {
	const date = pendingTrough;
	const target = date && root.value?.querySelector(troughSelector(date));
	if (!target) return; // the month is not drawn yet; retried when the view changes
	pendingTrough = "";
	troughDate.value = date;
	await nextTick();
	target.focus({ preventScroll: true });
	(narrow.value ? root.value : target)?.scrollIntoView?.({
		block: narrow.value ? "start" : "center",
	});
}
const troughSelector = (date) =>
	mode.value === "week" ? `[data-week-date="${date}"]` : `[data-date="${date}"]`;
const onFocusOut = (event) => {
	if (event.target.classList?.contains("trough-target")) troughDate.value = "";
};
watch([() => props.month, mode], () => (troughDate.value = ""));
// Choosing any other date ends a jump, landed or still waiting for its month.
watch(
	() => props.selected,
	(date) => {
		if (date !== troughDate.value) troughDate.value = "";
		if (date !== pendingTrough) pendingTrough = "";
	}
);
watch([() => props.month, () => props.selected, mode], landTrough, { flush: "post" });

function browse(offset) {
	clearTrough();
	emit("browse", offset);
}

// A pointer tap (a click with detail > 0) on a phone date button may need the selected-day line
// scrolled into view; a keyboard Enter or Space (detail 0) never scrolls, so the focused cell
// stays in view.
let pointerTap = false;
function onClickCapture(event) {
	pointerTap = event.detail > 0 && !!event.target.closest?.(".day-trigger");
}
async function revealSummary() {
	await nextTick();
	summaryLine.value?.scrollIntoView?.({ block: "nearest", behavior: "auto" });
}

// A date button selects the date and keeps the side; an amount line also picks the side.
function onSelect(date, side) {
	clearTrough();
	const reveal = pointerTap && phoneMonth.value;
	pointerTap = false;
	if (side) emit("select", date, side);
	else emit("select", date);
	if (reveal) revealSummary();
}

// Arrows move focus only. They stay inside the drawn dates and the selectable range.
function onKeydown(event) {
	const date = event.target.closest?.("[data-date]")?.dataset.date;
	if (!date) return;
	const step = arrowStep(event.key);
	if (!step) return;
	event.preventDefault();
	const next = addDays(date, step);
	if (visibleDates.value.includes(next) && isSelectable(next, scope.value)) moveFocus(next);
}
function arrowStep(key) {
	const down = mode.value === "list" ? 1 : 7;
	return { ArrowRight: 1, ArrowLeft: -1, ArrowDown: down, ArrowUp: -down }[key];
}
function moveFocus(date) {
	clearTrough();
	focusDate.value = date;
	root.value.querySelector(`[data-date="${date}"]`)?.focus();
}

watch([mode, () => props.month, () => props.selected], () => listView.value?.revealSelection(), {
	flush: "post",
});
defineExpose({ revealTrough });
</script>
