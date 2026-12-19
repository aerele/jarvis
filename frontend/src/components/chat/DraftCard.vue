<script setup>
// The one card both apps draw for a draft the server has stored. It only draws
// draftCardView(card, ctx): no API calls, no router, no store. The host maps the three events:
// create (also "Save changes"), review (the one panel that shows the draft and edits it) and cancel.
//
// ROUTING: hosts must check `view.state === "S11"` (or `useLegacyCard`, or isSensitiveCard)
// and mount their existing PendingCard for a sensitive card instead. This component draws no
// button for it, so a host that mounts it by mistake cannot confirm a change blind.
//
// Real frappe-ui Badge and Button (the phone's Tailwind config scans the frappe-ui files it imports,
// see pwa/tailwind.config.js). The rest is plain elements with its own --dc-* tokens, so the card
// needs nothing else from either app's stylesheet.
import { computed } from "vue";
import { Badge, Button } from "frappe-ui";
import { draftCardView } from "../../lib/draftCardView.js";

const props = defineProps({
	card: { type: Object, required: true },
	ctx: { type: Object, default: () => ({}) },
});
const emit = defineEmits(["create", "review", "cancel"]);

const view = computed(() => draftCardView(props.card, props.ctx));
// "Save changes" is the primary of an update: the host confirms it exactly like Create.
const EVENT = {
	create: "create",
	save: "create",
	review: "review",
	cancel: "cancel",
};
const phone = computed(() => props.ctx.surface === "phone");
// primary: solid; Review: subtle; Cancel: ghost
const variantOf = (b) => (b.primary ? "solid" : b.id === "cancel" ? "ghost" : "subtle");

// "+N more" rows and "N more columns" under a table.
function notes(t) {
	return [t.more ? `+${t.more} more` : "", t.moreColumns ? `${t.moreColumns} more columns` : ""]
		.filter(Boolean)
		.join(", ");
}

function press(button) {
	if (button.disabled || button.loading) return;
	emit(EVENT[button.id]);
}
</script>

<template>
	<section
		class="dc"
		:class="{ 'dc-phone': ctx.surface === 'phone' }"
		:data-state="view.state"
		:aria-label="view.title || undefined"
	>
		<p v-if="view.useLegacyCard" class="dc-message">This change needs your confirmation.</p>
		<p v-else-if="view.message" class="dc-message" role="status">{{ view.message }}</p>
		<template v-else>
			<header class="dc-head">
				<h3 class="dc-title">{{ view.title }}</h3>
				<Badge v-if="view.badge" theme="gray" variant="subtle" :label="view.badge" />
				<!-- A DocType made on this site. -->
				<Badge
					v-if="view.custom"
					data-custom
					theme="gray"
					variant="outline"
					label="Custom"
				/>
				<Badge v-if="view.tag" theme="gray" variant="outline" :label="view.tag" />
				<!-- A card in a stack: the number a typed "confirm N" selects it by. -->
				<Badge
					v-if="view.number"
					class="dc-num"
					theme="gray"
					variant="outline"
					:label="view.number"
				/>
			</header>
			<div class="dc-body">
				<p v-if="view.summary" class="dc-summary">{{ view.summary }}</p>

				<dl v-if="view.rows.length" class="dc-fields">
					<div v-for="(r, i) in view.rows" :key="'r' + i" class="dc-field">
						<dt>{{ r.label }}</dt>
						<dd>
							<a
								v-if="r.href"
								:href="r.href"
								target="_blank"
								rel="noopener"
								class="dc-link"
								>{{ r.value }}</a
							>
							<template v-else>{{ r.value }}</template>
						</dd>
					</div>
				</dl>

				<ul v-if="view.diff.length" class="dc-diff" aria-label="Changes">
					<li v-for="(d, i) in view.diff" :key="'d' + i">
						<span class="dc-diff-label">{{ d.label }}</span>
						<span v-if="d.rowChanges" class="dc-changes-summary">{{
							d.rowChanges.summary
						}}</span>
						<div v-else-if="d.multiline && (d.old || d.new)" class="dc-lines">
							<p v-if="d.old" class="dc-block dc-block-old">
								<span class="dc-block-label">Was</span>{{ d.old }}
							</p>
							<p v-if="d.new" class="dc-block">
								<span class="dc-block-label">Now</span>{{ d.new }}
							</p>
						</div>
						<template v-else>
							<span class="dc-old">{{ d.old }}</span>
							<span class="dc-arrow" aria-hidden="true">&rarr;</span>
							<span class="dc-new">{{ d.new }}</span>
						</template>
						<p v-if="d.verifyNote" class="dc-line dc-warning" role="note">
							{{ d.verifyNote }}
						</p>
						<p v-if="d.rowChanges && d.rowChanges.reordered" class="dc-more dc-line">
							The rows are saved in the order shown.
						</p>
						<div v-if="d.rowChanges" class="dc-table dc-diff-table dc-changes">
							<div
								class="dc-scroll"
								:class="{ 'dc-tall': d.rowChanges.rows.length > 12 }"
								:role="d.rowChanges.rows.length > 12 ? 'region' : undefined"
								:tabindex="d.rowChanges.rows.length > 12 ? 0 : undefined"
								:aria-label="
									d.rowChanges.rows.length > 12
										? 'Rows this update changes'
										: undefined
								"
							>
								<table>
									<thead>
										<tr>
											<th scope="col" class="dc-status-col">Status</th>
											<th
												v-for="(c, ci) in d.rowChanges.columns"
												:key="'rc' + ci"
												scope="col"
											>
												{{ c }}
											</th>
										</tr>
									</thead>
									<tbody>
										<template
											v-for="(r, ri) in d.rowChanges.rows"
											:key="'rr' + ri"
										>
											<tr
												:class="[
													'dc-row-' + r.status,
													{ 'dc-has-note': r.note },
												]"
											>
												<td class="dc-status-col">
													<span v-if="r.statusLabel" class="dc-status">{{
														r.statusLabel
													}}</span>
													<span v-else class="dc-unchanged">{{
														d.rowChanges.keptLabel
													}}</span>
												</td>
												<td v-for="(c, ci) in r.cells" :key="'rd' + ci">
													<template v-if="c.was">
														<s class="dc-was"
															><span class="dc-sr">was </span
															>{{ c.was }}</s
														>
														<span class="dc-now"
															><span class="dc-sr">now </span
															>{{ c.text }}</span
														>
													</template>
													<template v-else>{{ c.text }}</template>
												</td>
											</tr>
											<tr v-if="r.note" class="dc-note-row">
												<td :colspan="d.rowChanges.columns.length + 1">
													{{ r.note }}
												</td>
											</tr>
										</template>
									</tbody>
								</table>
							</div>
							<div v-if="d.rowChanges.removed.length" class="dc-removed">
								<h4 class="dc-removed-title">Will be removed</h4>
								<div class="dc-scroll">
									<table>
										<thead>
											<tr>
												<th
													v-for="(c, ci) in d.rowChanges.columns"
													:key="'xc' + ci"
													scope="col"
												>
													{{ c }}
												</th>
											</tr>
										</thead>
										<tbody>
											<tr
												v-for="(r, ri) in d.rowChanges.removed"
												:key="'xr' + ri"
											>
												<td v-for="(c, ci) in r.cells" :key="'xd' + ci">
													{{ c }}
												</td>
											</tr>
										</tbody>
									</table>
								</div>
							</div>
							<p v-if="d.rowChanges.more" class="dc-more">{{ d.rowChanges.more }}</p>
							<p v-if="d.rowChanges.notShown" class="dc-more">
								{{ d.rowChanges.notShown }}
							</p>
						</div>
						<div v-if="d.table" class="dc-table dc-diff-table">
							<div class="dc-scroll">
								<table>
									<caption v-if="d.table.label">
										{{
											d.table.label
										}}
									</caption>
									<thead v-if="d.table.columns.length">
										<tr>
											<th
												v-for="(c, ci) in d.table.columns"
												:key="'dc' + ci"
												scope="col"
											>
												{{ c }}
											</th>
										</tr>
									</thead>
									<tbody>
										<tr v-for="(r, ri) in d.table.rows" :key="'dr' + ri">
											<td v-for="(c, ci) in r" :key="'dd' + ci">{{ c }}</td>
										</tr>
									</tbody>
								</table>
							</div>
							<p v-if="notes(d.table)" class="dc-more">{{ notes(d.table) }}</p>
						</div>
					</li>
				</ul>

				<div v-for="(t, ti) in view.tables" :key="'t' + ti" class="dc-table">
					<div class="dc-scroll">
						<table>
							<caption v-if="t.label">
								{{
									t.label
								}}
							</caption>
							<thead v-if="t.columns.length">
								<tr>
									<th
										v-for="(c, ci) in t.columns"
										:key="'c' + ci"
										scope="col"
										:class="{ 'dc-right': t.numeric[ci] }"
									>
										{{ c }}
									</th>
								</tr>
							</thead>
							<tbody>
								<tr v-for="(r, ri) in t.rows" :key="'tr' + ri">
									<td
										v-for="(c, ci) in r"
										:key="'td' + ci"
										:class="{ 'dc-right': t.numeric[ci] }"
									>
										{{ c }}
									</td>
								</tr>
							</tbody>
						</table>
					</div>
					<p v-if="notes(t) && !t.showAll" class="dc-more">{{ notes(t) }}</p>
					<!-- More rows than the card draws: "Show all 10 items" opens Review; the total is the
				     server's number, never added up here. -->
					<div v-if="t.showAll" class="dc-showall">
						<Button
							variant="ghost"
							size="sm"
							:label="t.showAll"
							@click="emit('review')"
						/>
						<span v-if="view.total" class="dc-total">{{ view.total }}</span>
					</div>
				</div>

				<p v-if="view.ignoredNote" class="dc-note">{{ view.ignoredNote }}</p>
				<p v-if="view.warning" class="dc-note dc-warning" role="note">
					{{ view.warning }}
				</p>
			</div>
		</template>

		<div v-if="view.buttons.length" class="dc-buttons">
			<Button
				v-for="b in view.buttons"
				:key="b.id"
				:variant="variantOf(b)"
				:size="phone ? 'lg' : 'sm'"
				:label="b.label"
				:disabled="b.disabled"
				:loading="b.loading"
				:aria-busy="b.loading ? 'true' : undefined"
				@click="press(b)"
			/>
			<span v-if="!view.footer && view.hint" class="dc-hint">{{ view.hint }}</span>
		</div>
		<!-- Always one line tall, so the card does not change height between states. The live
		     region is always in the DOM; only its text changes, so it is announced. -->
		<p v-if="!view.useLegacyCard" class="dc-foot">
			<span aria-live="polite">{{ view.footer }}</span>
			<template v-if="!view.footer && !view.buttons.length">{{
				view.hint || "\u00a0"
			}}</template>
		</p>
	</section>
</template>

<style scoped>
/* Own tokens. First fallback: the desktop's; second: the phone's; last: a neutral literal.
   A host that wants other colours sets --dc-* on the card or an ancestor. */
.dc {
	--dc-bg: var(--surface, var(--card, #ffffff));
	--dc-bg-soft: var(--surface-1, var(--card2, #f7f7f8));
	/* The grey band of the header: the shade of the chat table's header row. */
	--dc-band: color-mix(in srgb, var(--surface-2, var(--card2, #f1f1f3)) 50%, var(--dc-bg));
	--dc-border: var(--border-2, var(--border2, #e2e2e6));
	--dc-text: var(--text, var(--ink9, #171717));
	--dc-muted: var(--text-2, var(--ink7, #4a4a4f));
	--dc-link: var(--cta, var(--accent-solid, #171717));
	--dc-focus: var(--link, var(--accent, #2563eb));
	--dc-warn: var(--amber, #d97706);

	margin: 12px 0;
	border: 1px solid var(--dc-border);
	border-radius: 14px;
	background: var(--dc-bg);
	color: var(--dc-text);
	font-size: 14px;
	line-height: 1.45;
	overflow-wrap: anywhere;
	overflow: hidden;
	min-width: 0;
}
.dc-body {
	padding: 12px 14px 4px;
}
.dc-warning {
	color: color-mix(in srgb, var(--dc-warn) 70%, var(--dc-text));
}
.dc-head {
	display: flex;
	align-items: center;
	gap: 8px;
	padding: 10px 14px;
	background: var(--dc-band);
	border-bottom: 1px solid var(--dc-border);
}
.dc-title {
	margin: 0;
	font-size: 15px;
	font-weight: 600;
	min-width: 0;
}
.dc-num {
	margin-left: auto;
	white-space: nowrap;
}
.dc-summary {
	margin: 0;
	color: var(--dc-muted);
}
.dc-message {
	margin: 0;
	padding: 14px;
	color: var(--dc-text);
}
.dc-field dd,
.dc-old,
.dc-new,
.dc td {
	white-space: pre-line;
}
.dc-fields {
	display: grid;
	grid-template-columns: repeat(2, minmax(0, 1fr));
	gap: 10px 20px;
	margin: 12px 0 0;
}
.dc-field {
	min-width: 0;
}
.dc-field dt {
	font-size: 12px;
	color: var(--dc-muted);
}
.dc-field dd {
	margin: 1px 0 0;
	font-size: 14px;
}
/* One record-link style (the same as a record link in a reply). */
.dc-link {
	color: var(--dc-link);
	font-weight: 500;
	text-decoration: none;
	border-bottom: 1px dashed color-mix(in srgb, var(--dc-link) 40%, transparent);
}
.dc-link:hover {
	border-bottom-color: var(--dc-link);
}
.dc-diff {
	list-style: none;
	margin: 12px 0 0;
	padding: 0;
	display: grid;
	gap: 6px;
}
.dc-diff li {
	display: flex;
	flex-wrap: wrap;
	gap: 4px 8px;
	align-items: baseline;
}
.dc-diff-label {
	color: var(--dc-muted);
}
.dc-old {
	color: var(--dc-muted);
	text-decoration: line-through;
}
.dc-table {
	margin-top: 12px;
}
/* A table inside a diff entry fills its own line and may shrink, so a long unbroken cell
   scrolls inside the card instead of widening it. */
.dc-diff-table,
.dc-removed {
	flex: 1 1 100%;
	min-width: 0;
}
.dc-sr {
	position: absolute;
	width: 1px;
	height: 1px;
	overflow: hidden;
	clip: rect(0 0 0 0);
	clip-path: inset(50%);
	white-space: nowrap;
}
.dc-changes-summary {
	color: var(--dc-text);
}
.dc-lines {
	flex: 1 1 100%;
	min-width: 0;
	display: grid;
	gap: 4px;
}
.dc-block {
	margin: 0;
	white-space: pre-line;
	display: grid;
	gap: 0;
}
.dc-block-old {
	color: var(--dc-muted);
}
.dc-block-label {
	font-size: 11.5px;
	color: var(--dc-muted);
	display: block;
}
.dc-status-col {
	width: 1%;
	min-width: 0;
}
.dc th.dc-status-col,
.dc td.dc-status-col {
	padding-right: 4px;
}
.dc-status {
	display: inline-block;
	white-space: nowrap;
	font-size: 11.5px;
	padding: 0 8px;
	border: 1px solid var(--dc-border);
	border-radius: 999px;
	background: var(--dc-bg-soft);
	color: var(--dc-text);
}
/* A long list of changes scrolls inside the card so the buttons stay reachable. */
.dc-tall {
	max-height: 22rem;
	overflow-y: auto;
}
.dc-unchanged {
	font-size: 11.5px;
	color: var(--dc-muted);
}
.dc-was {
	display: block;
	color: var(--dc-muted);
}
.dc-row-kept td {
	color: var(--dc-muted);
}
.dc-line {
	flex: 1 1 100%;
	margin: 0;
}
.dc-has-note td {
	border-bottom-color: transparent;
}
.dc-note-row td {
	font-size: 12px;
	color: var(--dc-muted);
	padding-top: 0;
}
.dc-removed {
	margin-top: 10px;
	padding-left: 10px;
	border-left: 3px solid var(--dc-warn);
}
.dc-removed-title {
	margin: 0 0 2px;
	font-size: 12.5px;
	font-weight: 600;
	color: color-mix(in srgb, var(--dc-warn) 70%, var(--dc-text));
}
/* The same bordered box as a table in a chat reply (Message.vue .jv-md-tablewrap): a grey header
   row, hairlines between rows, rounded corners. */
.dc-scroll {
	overflow-x: auto;
	border: 1px solid var(--dc-border);
	border-radius: 10px;
}
.dc-scroll thead th {
	background: var(--dc-band);
	border-bottom: 1px solid var(--dc-border);
}
.dc-scroll tbody tr:last-child td {
	border-bottom: 0;
}
.dc th.dc-right,
.dc td.dc-right {
	text-align: right;
}
.dc table {
	border-collapse: collapse;
	width: 100%;
	font-size: 12.5px;
}
.dc caption {
	text-align: left;
	font-size: 12px;
	color: var(--dc-muted);
	padding-bottom: 4px;
}
.dc th,
.dc td {
	text-align: left;
	padding: 4px 8px;
	border-bottom: 1px solid var(--dc-border);
	overflow-wrap: break-word;
	min-width: 6ch;
}
.dc th {
	color: var(--dc-muted);
	font-weight: 500;
}
.dc td {
	font-variant-numeric: tabular-nums;
}
.dc-more {
	margin: 4px 0 0;
	font-size: 12px;
	color: var(--dc-muted);
}
.dc-note {
	margin: 12px 0 0;
	font-size: 12.5px;
	color: var(--dc-muted);
}
.dc-buttons {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 8px;
	padding: 12px 14px 0;
}
.dc-hint {
	margin-left: auto;
	font-size: 12.5px;
	color: var(--dc-muted);
}
.dc-showall {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	padding: 4px 0 0;
}
.dc-total {
	font-weight: 600;
	font-variant-numeric: tabular-nums;
}
.dc-foot {
	margin: 0;
	padding: 6px 14px 10px;
	min-height: 2em;
	font-size: 12.5px;
	color: var(--dc-muted);
}
@media (max-width: 420px) {
	.dc-fields {
		grid-template-columns: minmax(0, 1fr);
	}
}
/* The phone: the buttons share the row, a touch-size tall (Button size lg). */
.dc-phone .dc-buttons > button {
	flex: 1 1 auto;
}
.dc-phone .dc-hint {
	flex: 1 1 100%;
	margin-left: 0;
}
/* A table wider than the card scrolls inside it: a fade on the edge that has more, gone at the end of
   the scroll (the cover gradients scroll with the content, the shades stay at the edges). */
.dc-phone {
	--dc-shade: color-mix(in srgb, var(--dc-text) 20%, transparent);
}
.dc-phone .dc-scroll {
	background: linear-gradient(to right, var(--dc-bg) 30%, transparent) 0 0 / 28px 100% no-repeat
			local,
		linear-gradient(to left, var(--dc-bg) 30%, transparent) 100% 0 / 28px 100% no-repeat local,
		linear-gradient(to right, var(--dc-shade), transparent) 0 0 / 14px 100% no-repeat scroll,
		linear-gradient(to left, var(--dc-shade), transparent) 100% 0 / 14px 100% no-repeat scroll;
}
</style>
