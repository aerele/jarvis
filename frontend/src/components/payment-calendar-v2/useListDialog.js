import { computed, onBeforeUnmount, ref, shallowRef, watch } from "vue";
import { getList, PAGE_SIZE } from "@/api/paymentCalendarV2";
import { pollPaymentCalendar } from "@/composables/paymentCalendarV2Polling";
import { defaultOrder } from "./listDisplay.js";

const TOAST_ERRORS = ["side_forbidden", "hidden_by_mask"];
// A list still waits for a job while it calculates or while its open figures prepare.
const isListJob = (data) => data.state === "calculating" || data.open_state === "preparing";

export function useListDialog(request, onRefused) {
	const list = shallowRef(null);
	const error = shallowRef(null);
	const pending = ref(true);
	// A refresh failed while the list was on the screen. The rows stay and a line says so.
	const refreshFailed = ref(false);
	const recoveringMaskedSort = ref(false);
	const selection = shallowRef(null);
	const rejectedSorts = ref([]);
	const tabsResult = shallowRef(null);
	let revision = 0;
	let stopPoll;

	watch(
		request,
		(args) => {
			const { company, kind, side, view, date, ym, bucket, sort, cursor } = args;
			tabsResult.value = null;
			replace(
				{
					company,
					kind,
					side,
					view,
					date,
					ym,
					bucket,
					sort,
					order: args.order ?? (sort && defaultOrder(sort)),
					cursor,
					page_size: args.page_size ?? PAGE_SIZE,
				},
				true
			);
		},
		{ immediate: true, deep: true }
	);
	onBeforeUnmount(stop);

	return {
		list,
		error,
		pending,
		refreshFailed,
		recoveringMaskedSort,
		rejectedSorts,
		selection,
		tabsResult,
		side: computed(() => list.value?.side ?? selection.value.side),
		retry: () => replace(selection.value),
		setSide,
		setSort,
		move,
	};

	function stop() {
		revision += 1;
		stopPoll?.();
	}

	function replace(args, reset = false) {
		stop();
		selection.value = Object.fromEntries(
			Object.entries(args).filter(([, value]) => value != null)
		);
		if (reset) {
			list.value = null;
			rejectedSorts.value = [];
		}
		recoveringMaskedSort.value = !reset && error.value?.code === "party_sort_masked";
		error.value = null;
		refreshFailed.value = false;
		pending.value = true;
		start(selection.value, revision);
	}

	function setSide(side) {
		if (side === selection.value.side || pending.value) return;
		const { sort, order } = list.value ?? selection.value;
		replace(
			{
				...selection.value,
				side,
				sort: sort === "voucher" ? selection.value.sort : sort,
				order: sort === "voucher" ? selection.value.order : order,
				cursor: null,
			},
			true
		);
	}

	function setSort(sort) {
		if (!pending.value && !recoveringMaskedSort.value)
			replace({ ...selection.value, sort, order: defaultOrder(sort), cursor: null });
	}

	function move(cursor) {
		if (!pending.value && cursor) {
			replace({ ...selection.value, cursor, page_size: list.value.page_size });
		}
	}

	// One read chain per selection: the first answer, then the polls of a job or of a refresh.
	function start(args, token) {
		let answered = false;
		stopPoll = pollPaymentCalendar(
			() => getList(args),
			(data, issue, kept) => {
				if (kept) {
					refreshFailed.value = true;
					return;
				}
				if (issue) return refuse(args, issue);
				answered = true;
				show(data, args);
			},
			() => token === revision,
			{ holdsData: () => answered && list.value?.rows != null, isJob: isListJob }
		);
	}

	function refuse(args, issue) {
		if (issue.code === "ledger_scope") stop();
		if (issue.code === "cursor_stale" && args.cursor) {
			replace({ ...args, cursor: null });
			return;
		}
		if (issue.code === "ledger_scope" || TOAST_ERRORS.includes(issue.code))
			onRefused(issue.code);
		if (issue.code === "party_sort_masked" && !rejectedSorts.value.includes("party"))
			rejectedSorts.value = [...rejectedSorts.value, "party"];
		list.value = null;
		error.value = issue;
		refreshFailed.value = false;
		recoveringMaskedSort.value = false;
		pending.value = false;
	}

	function show(data, args) {
		const asked = args.sort ?? "outstanding";
		if (
			data.sort !== asked &&
			data.open_state !== "preparing" &&
			data.state !== "calculating" &&
			Object.keys(data.access?.[data.side]?.hidden ?? {}).length &&
			!rejectedSorts.value.includes(asked)
		) {
			rejectedSorts.value = [...rejectedSorts.value, asked];
		}
		list.value = data;
		if (data.counts) tabsResult.value = data;
		error.value = null;
		refreshFailed.value = false;
		if (data.rows != null || !isListJob(data)) recoveringMaskedSort.value = false;
		pending.value = false;
	}
}
