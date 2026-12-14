<template>
	<DialogRoot :open="true" @update:open="(open) => !open && close()">
		<DialogPortal>
			<DialogOverlay class="pcal-overlay pcal-list-overlay">
				<DialogContent
					class="pcal-list-dialog"
					aria-modal="true"
					@open-auto-focus.prevent="focusHeading"
					@close-auto-focus.prevent
					@escape-key-down="(event) => event.isComposing && event.preventDefault()"
				>
					<header class="list-head">
						<div class="list-heading">
							<div>
								<DialogTitle as-child
									><h2 ref="heading" tabindex="-1">{{ title }}</h2></DialogTitle
								>
								<DialogDescription class="list-context">{{
									description
								}}</DialogDescription>
							</div>
							<DialogClose
								class="list-close"
								type="button"
								:aria-label="__('Close')"
							>
								<span aria-hidden="true">×</span>
							</DialogClose>
						</div>

						<div
							v-if="tabs.length > 1"
							class="list-segmented"
							role="group"
							:aria-label="__('Side')"
						>
							<button
								v-for="tab in tabs"
								:key="tab.side"
								type="button"
								:aria-pressed="side === tab.side"
								:aria-disabled="tab.disabled || pending || undefined"
								:disabled="tab.disabled"
								@click="!tab.disabled && setSide(tab.side)"
							>
								{{ tab.label }}
							</button>
						</div>

						<div class="list-sort-bar">
							<div class="list-sort-group">
								<strong v-if="list?.total != null">{{ recordCount }}</strong>
								<label>
									{{ __("Sort by") }}
									<select
										:value="list?.sort ?? selection.sort ?? 'outstanding'"
										:disabled="
											!list?.rows &&
											error?.code !== 'party_sort_masked' &&
											!recoveringMaskedSort
										"
										:aria-disabled="recoveringMaskedSort || undefined"
										@change="chooseSort($event.target)"
									>
										<option
											v-for="option in sorts"
											:key="option.value"
											:value="option.value"
											:disabled="option.disabled"
										>
											{{ option.label }}
										</option>
										<option v-if="list?.sort === 'voucher'" value="voucher">
											{{ __("Voucher No") }}
										</option>
									</select>
								</label>
							</div>
							<div class="list-actions">
								<div
									class="list-segmented"
									role="group"
									:aria-label="__('Currency')"
								>
									<button
										v-for="option in currencyOptions"
										:key="option.value"
										type="button"
										:title="option.tip"
										:aria-pressed="
											option.value === (partyMode ? 'party' : 'company')
										"
										@click="$emit('currency', option.value)"
									>
										{{ option.label }}
									</button>
								</div>
								<button
									type="button"
									class="list-button"
									:disabled="!canExport || !list?.total || !list?.rows"
									:aria-disabled="pending || exporting || undefined"
									:aria-describedby="canExport ? undefined : exportReasonId"
									:title="canExport ? undefined : exportReason"
									@click="startExport"
								>
									{{ __("Export CSV") }}
								</button>
							</div>
						</div>
						<p
							v-if="!canExport"
							:id="exportReasonId"
							class="list-context export-reason"
						>
							{{ exportReason }}
						</p>
					</header>

					<ul v-if="warnings.length" class="list-access" role="status">
						<li v-for="warning in warnings" :key="warning">{{ warning }}</li>
					</ul>
					<div v-if="access?.status === 'partial'" class="list-access" role="status">
						{{ __("Incomplete Data") }}
						<button
							type="button"
							class="list-button"
							:aria-disabled="pending"
							@click="!pending && retry()"
						>
							{{ __("Retry") }}
						</button>
					</div>
					<div v-if="refreshFailed" class="list-access" role="status">
						{{ staleText }}
						<button
							type="button"
							class="list-button"
							:aria-disabled="pending || undefined"
							@click="!pending && retry()"
						>
							{{ __("Retry") }}
						</button>
					</div>
					<ListTable
						:list="list"
						:formats="displayFormats"
						:date-field="dateField"
						:party-mode="partyMode"
						:label="__('{0} records, scrolls sideways on small screens', [title])"
						:notice="notice"
						:progress="list?.job?.progress"
						:loading="skeleton"
						:retryable="error?.retryable"
						:error="error?.code"
						@retry="retry"
						@reload="reload"
					/>
					<p v-if="partyMode && list?.currency" class="list-context party-note">
						{{
							__(
								"Amounts in each party's account currency. Sorting uses {0} amounts.",
								[list.currency]
							)
						}}
					</p>

					<footer class="list-foot">
						<span aria-live="polite">{{ range }}</span>
						<div v-if="list?.pages != null" class="list-pager">
							<button
								type="button"
								class="list-button"
								:aria-disabled="pending || !list.prev_cursor"
								:disabled="!list.prev_cursor"
								@click="move(list.prev_cursor)"
							>
								{{ __("Previous") }}
							</button>
							<span>{{
								__("Page {0} of {1}", [
									format.count(list.page),
									format.count(list.pages),
								])
							}}</span>
							<button
								type="button"
								class="list-button"
								:aria-disabled="pending || !list.next_cursor"
								:disabled="!list.next_cursor"
								@click="move(list.next_cursor)"
							>
								{{ __("Next") }}
							</button>
						</div>
					</footer>

					<span class="sr-only" role="status">{{ message }}</span>
					<div
						v-if="message"
						class="list-toast"
						:data-error-code="messageCode || undefined"
					>
						<div>
							<span aria-hidden="true">{{ message }}</span>
							<small v-if="messageCode" class="list-reference">{{
								__("Reference: {0}", [messageCode])
							}}</small>
							<a
								v-if="downloadUrl"
								:href="downloadUrl"
								target="_blank"
								rel="noopener"
							>
								{{ __("Download CSV") }}
							</a>
						</div>
						<button
							type="button"
							:aria-label="__('Dismiss message')"
							@click="dismissToast"
						>
							×
						</button>
					</div>
				</DialogContent>
			</DialogOverlay>
		</DialogPortal>
	</DialogRoot>
</template>

<script setup>
import { computed, inject, nextTick, onBeforeUnmount, onUnmounted, ref, useId, watch } from "vue";
import { routerKey } from "vue-router";
import {
	DialogClose,
	DialogContent,
	DialogDescription,
	DialogOverlay,
	DialogPortal,
	DialogRoot,
	DialogTitle,
} from "reka-ui";
import { __ } from "@/lib/i18n";
import { paymentFormatter } from "@/pages/payment-calendar-v2/format";
import { pushToast } from "@/notify/globalNotifier";
import ListTable from "./ListTable.vue";
import { listDateField, sortOptions } from "./listDisplay.js";
import {
	dialogDescription,
	dialogTitle,
	exportReasonText,
	listErrorText,
	listNotice,
	listRange,
	listTabs,
	maskMessages,
} from "./listCopy.js";
import { useListExport } from "./listExport.js";
import { useListDialog } from "./useListDialog.js";
import "@/pages/payment-calendar-v2/tokens.css";
import "./ListDialog.css";

const props = defineProps({
	request: { type: Object, required: true },
	formats: { type: Object, default: undefined },
	context: { type: Object, required: true },
});
const emit = defineEmits(["close", "currency", "refused"]);
const heading = ref(null);
const opener = document.activeElement;
const exportReasonId = useId();
const router = inject(routerKey, null);
const message = ref("");
const messageCode = ref("");
const downloadUrl = ref(null);
const { exporting, run: runExport, stop: stopExport } = useListExport(router, showToast, refuse);
let toastTimer;
let closed = false;

const {
	list,
	error,
	pending,
	refreshFailed,
	recoveringMaskedSort,
	selection,
	side,
	tabsResult,
	rejectedSorts,
	retry,
	setSide,
	setSort,
	move,
} = useListDialog(() => props.request, refuse);
const displayFormats = computed(() => props.formats ?? props.context.formats);
const effective = computed(() => list.value ?? selection.value);
const partyMode = computed(() => props.context.currency === "party");
const currencyOptions = computed(() => {
	const companyCurrency = props.context.company?.currency;
	return [
		{
			value: "company",
			label: __("Company Currency"),
			tip: companyCurrency ? __("All amounts in {0}", [companyCurrency]) : undefined,
		},
		{
			value: "party",
			label: __("Party Currency"),
			tip: __("Invoice lists and CSV in each party's account currency"),
		},
	];
});
const dateField = computed(() => list.value?.date_field ?? listDateField(effective.value));
const title = computed(() => dialogTitle(effective.value, format.value));
const format = computed(() =>
	paymentFormatter(
		displayFormats.value,
		effective.value.currency ?? props.context.company?.currency,
		list.value?.formats
	)
);
const access = computed(() => (list.value?.access ?? props.context.access)?.[side.value]);
const sorts = computed(() =>
	sortOptions(list.value, access.value, dateField.value, rejectedSorts.value)
);
const warnings = computed(() => maskMessages(access.value, effective.value.view));
const canExport = computed(() => props.context.can_export?.[side.value] === true);
const exportReason = computed(() => exportReasonText(side.value));
const skeleton = computed(
	() => !error.value && (!list.value || list.value.state === "calculating")
);

const tabs = computed(() => {
	const data = tabsResult.value ?? list.value;
	return listTabs(effective.value, data, data?.access ?? props.context.access, format.value);
});

const description = computed(() =>
	dialogDescription(
		effective.value,
		dateField.value,
		error.value ? null : list.value?.as_of ?? props.context.as_of,
		list.value?.state,
		format.value
	)
);

const recordCount = computed(() => {
	const count = list.value.total;
	return count === 1
		? __("View all {0} record", [format.value.count(count)])
		: __("View all {0} records", [format.value.count(count)]);
});

const range = computed(() => listRange(list.value, format.value));
const staleText = computed(() =>
	__("Could not refresh. Showing data as of {0}.", [format.value.stamp(list.value?.as_of)])
);
const notice = computed(() => listNotice(list.value, error.value));

onBeforeUnmount(() => {
	closed = true;
	stopExport();
	clearTimeout(toastTimer);
});
onUnmounted(() => nextTick(() => opener?.isConnected && opener.focus()));
watch(list, (_, previous) => {
	// A pager button can disappear or become disabled when its request completes.
	const active = document.activeElement;
	if (!previous || !active?.closest(".pcal-list-dialog")) return;
	nextTick(() => {
		if (
			!closed &&
			(!active.isConnected || active.disabled) &&
			document.activeElement === document.body
		) {
			focusHeading();
		}
	});
});

function refuse(code) {
	if (closed) return;
	if (code === "ledger_scope") {
		emit("refused", code);
	} else {
		showToast(listErrorText(code), null, code);
	}
}

function close() {
	if (closed) return;
	closed = true;
	stopExport();
	emit("close");
}

function focusHeading() {
	heading.value?.focus({ preventScroll: true });
}

function chooseSort(select) {
	const sort = select.value;
	select.value = list.value?.sort ?? selection.value.sort ?? "outstanding";
	setSort(sort);
}

function reload() {
	window.location.reload();
}

function startExport() {
	if (pending.value || !canExport.value || !list.value?.total || !list.value?.rows) return;
	const { sort, order } = list.value;
	const args = sort === "voucher" ? selection.value : { ...selection.value, sort, order };
	const currency = partyMode.value ? "party" : "company";
	void runExport({ ...args, currency });
}

function showToast(text, url = null, code = null) {
	if (closed) {
		const title = code ? __("{0} Reference: {1}", [text, code]) : text;
		pushToast({
			title,
			onClick: url ? () => window.open(url, "_blank", "noopener") : undefined,
		});
		return;
	}
	clearTimeout(toastTimer);
	message.value = text;
	messageCode.value = code ?? "";
	downloadUrl.value = url;
	// A toast with a download link stays until it is dismissed, so a keyboard user can reach the link.
	if (!url) toastTimer = setTimeout(dismissToast, 7000);
}

function dismissToast() {
	clearTimeout(toastTimer);
	if (document.activeElement?.closest(".list-toast")) focusHeading();
	message.value = "";
	messageCode.value = "";
	downloadUrl.value = null;
}
</script>
