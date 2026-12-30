<template>
	<Teleport to="body">
		<div class="pcal-v2">
			<!-- A mouse-only extra: the same invoices are in the day's dialog, which every user can open. -->
			<div
				ref="card"
				class="pcal2-preview pcal-overlay"
				:style="position"
				aria-hidden="true"
				@pointerenter="$emit('keep')"
				@pointerleave="$emit('leave')"
			>
				<h3 class="pcal2-preview-title">
					{{ format.date(date) }}
					<span class="pcal2-sub">{{ dateBasisTitle(book.view) }}</span>
				</h3>
				<section
					v-for="section in sections"
					:key="section.side"
					class="pcal2-preview-side"
					:data-side="section.side"
				>
					<div class="pcal2-preview-head">
						<strong>{{ section.title }}</strong>
						<span>{{ section.count }}</span>
					</div>
					<p class="pcal2-preview-totals">
						<span>{{ __("Grand Total {0}", [section.grand]) }}</span>
						<span :title="section.open.title">{{
							__("Outstanding {0}", [section.open.text])
						}}</span>
					</p>
					<div v-if="section.loading" class="pcal2-preview-loading">
						<span v-for="line in section.lines" :key="line" class="pcal2-sk"></span>
					</div>
					<p v-else-if="section.failed" class="pcal2-preview-note">
						{{ __("Select the day to see its invoices.") }}
					</p>
					<template v-else>
						<ul>
							<li v-for="row in section.rows" :key="row.key">
								<span class="pcal2-preview-party">{{ row.party }}</span>
								<b>{{ row.total }}</b>
								<span class="pcal2-preview-voucher">{{ row.voucher }}</span>
								<span>{{ __("Outstanding {0}", [row.outstanding]) }}</span>
							</li>
						</ul>
						<p v-if="section.more" class="pcal2-preview-note">
							{{ __("+{0} more. Select the day to see all.", [section.more]) }}
						</p>
					</template>
				</section>
			</div>
		</div>
	</Teleport>
</template>

<script setup>
import { computed, nextTick, ref, watch } from "vue";
import { __ } from "@/lib/i18n";
import { amountState, amountText } from "@/components/payment-calendar-v2/listDisplay.js";
import { dateBasisTitle, invoiceTitle, openFigure } from "./figures";
import { PREVIEW_ROWS } from "./useDayPreview";

const GAP = 8;

const props = defineProps({
	date: String,
	day: Object,
	book: Object,
	anchor: Object,
	sides: Array,
	answerOf: Function,
	format: Object,
});
defineEmits(["keep", "leave"]);
const card = ref(null);
const position = ref({ visibility: "hidden" });
const sections = computed(() => props.sides.map(makeSection));

watch([() => props.anchor, sections], place, { immediate: true });

function makeSection(side) {
	const { day, book, format } = props;
	const figures = day[side];
	const { list, loading, failed } = props.answerOf(side) ?? { loading: true };
	const rows = (list?.rows ?? []).map((row) => makeRow(list, row));
	return {
		side,
		title: invoiceTitle(side),
		count: format.count(list?.total ?? figures.count),
		grand: format.money(figures.grand),
		open: openFigure(figures, book, side, format),
		loading,
		failed,
		lines: Math.min(figures.count, PREVIEW_ROWS),
		rows,
		more: list?.total > rows.length ? format.count(list.total - rows.length) : "",
	};
}

function makeRow(list, row) {
	const amount = (field) =>
		amountText(
			amountState(list, row.company, field, { row }),
			row.company?.[field],
			props.format
		);
	return {
		key: [row.voucher_type, row.voucher_no, row.term?.idx].join("|"),
		voucher: row.voucher_no,
		party: row.party_name ?? row.party ?? __("Hidden"),
		total: amount("total"),
		outstanding: amount("outstanding"),
	};
}

// Beside the day, on the side that has room. With no room on either side, below or above the day.
// Always inside the window.
async function place() {
	await nextTick();
	if (!card.value) return;
	const day = props.anchor.getBoundingClientRect();
	const { offsetWidth: width, offsetHeight: height } = card.value;
	const right = day.right + GAP;
	const before = day.left - GAP - width;
	let left = right + width + GAP <= window.innerWidth ? right : before;
	let top = day.top;
	if (left < GAP) {
		left = Math.min(day.left, window.innerWidth - width - GAP);
		const below = day.bottom + GAP;
		top = below + height + GAP <= window.innerHeight ? below : day.top - GAP - height;
	}
	top = Math.min(top, window.innerHeight - height - GAP);
	position.value = { left: `${Math.max(GAP, left)}px`, top: `${Math.max(GAP, top)}px` };
}
</script>
