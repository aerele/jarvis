<template>
	<Teleport to="body">
		<div class="pcal-v2">
			<dialog
				ref="dialog"
				class="pcal2-sheet pcal2-details pcal-overlay"
				:aria-labelledby="titleId"
				:aria-busy="!figures"
				@cancel.prevent="$emit('close')"
				@click.self="closeBackdrop"
				@pointerdown="recordBackdrop"
			>
				<div class="pcal2-grab" aria-hidden="true"></div>
				<div class="pcal2-sheet-head">
					<h2 :id="titleId" ref="heading" class="pcal2-dtitle" tabindex="-1">
						{{ kind === "month" ? __("Monthly Breakup") : __("Day Details") }}
						<span class="pcal2-sub">{{
							__("{0} · {1}", [dateText, dateBasisTitle(view)])
						}}</span>
					</h2>
					<button
						type="button"
						class="pcal2-icon-btn"
						:aria-label="__('Close details')"
						@click="$emit('close')"
					>
						<span aria-hidden="true">×</span>
					</button>
				</div>
				<div class="pcal2-sheet-body">
					<div class="pcal2-sheet-tools">
						<div class="pcal2-dtools">
							<button
								ref="invoices"
								type="button"
								class="pcal2-btn"
								:disabled="!request"
								@click="$emit('open-list', request, $event.currentTarget)"
							>
								{{ __("View Invoices") }}
							</button>
						</div>
						<p v-if="notice" class="pcal2-headline-note" role="status">{{ notice }}</p>
					</div>
					<div v-if="!figures" class="pcal2-cards-stack" aria-hidden="true">
						<div v-for="number in 3" :key="number" class="pcal2-sk pcal2-panel"></div>
					</div>
					<template v-else>
						<p v-if="summary" class="pcal2-day-summary">
							<strong>{{ __("Outstanding:") }}</strong> {{ summary }}
						</p>
						<div class="pcal2-cards-stack">
							<article v-for="card in cards" :key="card.side" class="pcal2-card">
								<div class="pcal2-ch">
									<h3>{{ invoiceTitle(card.side) }}</h3>
									<span class="pcal2-side">{{ sideTitle(card.side) }}</span>
								</div>
								<p v-if="card.reason" class="pcal2-reason">{{ card.reason }}</p>
								<template v-else>
									<dl>
										<div
											v-for="row in card.rows"
											:key="row.label"
											:class="row.className"
										>
											<dt>{{ row.label }}</dt>
											<dd>{{ row.text }}</dd>
										</div>
										<div class="pcal2-openrow">
											<dt>{{ __("Outstanding Amount") }}</dt>
											<dd>
												<span
													:class="{
														'pcal2-updtxt': card.open.updating,
														'pcal2-prep': card.open.preparing,
													}"
													:title="card.open.title"
													>{{ card.open.text }}</span
												>
												<span v-if="card.open.settled" class="pcal2-pos-t">
													{{ __("(No outstanding amount)") }}</span
												>
											</dd>
										</div>
									</dl>
									<p v-if="card.empty" class="pcal2-cnt">{{ emptyText }}</p>
								</template>
							</article>
							<article
								class="pcal2-card pcal2-diffcard"
								:class="{ 'pcal2-pos': polarity > 0, 'pcal2-neg': polarity < 0 }"
							>
								<div class="pcal2-ch">
									<h3>{{ __("Net Difference") }}</h3>
									<span class="pcal2-side">{{ __("Receive − Pay") }}</span>
								</div>
								<p v-if="difference == null" class="pcal2-reason">
									{{ __("Hidden") }}
								</p>
								<template v-else>
									<strong class="pcal2-bigfig">{{ netText }}</strong>
									<p class="pcal2-calc">
										{{
											__("Receive {0} − Pay {1}, {2}.", [
												format.money(figures.receivable?.[basis]),
												format.money(figures.payable?.[basis]),
												basisTax(basis),
											])
										}}
									</p>
								</template>
							</article>
						</div>
					</template>
				</div>
			</dialog>
		</div>
	</Teleport>
</template>

<script setup>
import { computed, onMounted, ref, useId } from "vue";
import { __ } from "@/lib/i18n";
import { sign } from "@/lib/paymentCalendar/format";
import {
	basisMasked,
	basisTax,
	canOpenList,
	dateBasisTitle,
	differenceText,
	directionTitle,
	forbidden,
	invoiceTitle,
	openFigure,
	sideReason,
	sideTitle,
	SIDES,
} from "./figures";

const props = defineProps({
	kind: String,
	date: String,
	ym: String,
	book: Object,
	basis: String,
	view: String,
	format: Object,
	focusInvoices: Boolean,
	notice: String,
});
const emit = defineEmits(["close", "open-list"]);
const titleId = useId();
const dialog = ref(null);
const heading = ref(null);
const invoices = ref(null);
let pressedBackdrop = false;

const figures = computed(() =>
	props.kind === "month"
		? props.book?.month
		: props.book?.days?.find((day) => day.date === props.date)
);
const dateText = computed(() =>
	props.kind === "month"
		? props.format.date(props.ym + "-01", { month: "long", year: "numeric" })
		: props.format.date(props.date)
);
const difference = computed(() => figures.value?.difference?.[props.basis]);
const polarity = computed(() => sign(difference.value));
const netText = computed(() => differenceText(difference.value, props.format, { signed: true }));
const cards = computed(() => SIDES.map(makeCard));
const summary = computed(() => {
	const entries = [...cards.value]
		.reverse()
		.filter((card) => !card.reason)
		.map((card) => __("{0} {1}", [directionTitle(card.side), card.open.text]));
	return entries.join(" · ");
});
const request = computed(() => {
	if (!figures.value) return null;
	const { kind, view } = props;
	const target = kind === "month" ? { ym: props.ym } : { date: props.date };
	const allowed = SIDES.filter((side) => canOpenList({ kind, side }, props.book));
	const side = allowed.find((side) => figures.value[side]?.count > 0);
	return side ? { kind, side, view, ...target } : null;
});
const emptyText = computed(() => {
	if (props.kind === "month")
		return props.view === "posting"
			? __("No invoices posted this month.")
			: __("No invoices due this month.");
	return props.view === "posting"
		? __("No invoices posted on this date.")
		: __("No invoices due on this date.");
});

onMounted(() => {
	if (dialog.value.showModal) dialog.value.showModal();
	else dialog.value.setAttribute("open", "");
	const target =
		props.focusInvoices && !invoices.value.disabled ? invoices.value : heading.value;
	target.focus({ preventScroll: true });
});

function makeCard(side) {
	const { book, view, format } = props;
	const data = figures.value?.[side];
	let reason;
	if (forbidden(book?.access, side)) reason = sideReason(side);
	else if (basisMasked(book, side)) {
		reason =
			view === "posting"
				? __("You do not have permission to view Posting Date")
				: __("You do not have permission to view Due Date");
	}
	const rows = [
		{ label: __("Net Total"), text: format.money(data?.net) },
		{ label: __("Taxes and Charges"), text: format.money(data?.tax) },
		{ label: __("Total Amount"), text: format.money(data?.total), className: "pcal2-total" },
	];
	if (sign(data?.rounding)) {
		rows.splice(2, 0, {
			label: __("Rounding Adjustment"),
			text: format.money(data.rounding, { signed: true }),
			className: "pcal2-round",
		});
	}
	return {
		side,
		reason,
		rows,
		empty: data?.count === 0,
		open: openFigure(data, book, side, format),
	};
}

function recordBackdrop(event) {
	pressedBackdrop = outside(event);
}

function closeBackdrop(event) {
	if (pressedBackdrop && outside(event)) emit("close");
	pressedBackdrop = false;
}

function outside(event) {
	const bounds = dialog.value.getBoundingClientRect();
	return (
		event.target === dialog.value &&
		(event.clientX < bounds.left ||
			event.clientX > bounds.right ||
			event.clientY < bounds.top ||
			event.clientY > bounds.bottom)
	);
}
</script>
