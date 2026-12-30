<template>
	<div class="flex h-full flex-col overflow-hidden">
		<LayoutHeader>
			<template #left-header>
				<Breadcrumbs
					:items="[{ label: 'Skills', route: { name: 'SkillsList' } }, { label: crumb }]"
				/>
			</template>
			<template #right-header>
				<Button
					icon="refresh-cw"
					variant="ghost"
					:tooltip="'Refresh'"
					:loading="promo.loading || skillPromo.loading"
					@click="reloadAll"
				/>
			</template>
		</LayoutHeader>

		<div class="min-h-0 flex-1 overflow-y-auto">
			<div class="flex w-full flex-col gap-4 px-5 py-4">
				<!-- ══════════════ LEFT · To review ══════════════ -->
				<section class="flex min-w-0 flex-col gap-4">
					<!-- the one shared-skills push status for every queue (renders
					     nothing while idle); always mounted, so progress and failure
					     survive a queue switch. On its own line under the queue buttons. -->
					<div class="flex empty:hidden">
						<SyncPill ref="syncPill" />
					</div>

					<template v-if="only === 'promotions'">
						<div class="min-w-0">
							<div class="text-base font-semibold text-ink-gray-9">
								Wiki sharing requests
							</div>
						</div>

						<div v-if="promo.loading && !promo.rows.length" class="py-10 text-center">
							<JvSpinner />
						</div>
						<div
							v-else-if="!promo.rows.length"
							class="flex flex-col items-center gap-1 rounded-lg border border-dashed py-14 text-center"
						>
							<FeatherIcon name="git-pull-request" class="size-7 text-ink-gray-5" />
							<span class="mt-1 text-base font-medium text-ink-gray-8">
								No wiki sharing requests
							</span>
							<span class="text-p-base text-ink-gray-6">
								When someone asks to share a personal wiki page with a role or the
								whole company, it appears here for approval.
							</span>
						</div>

						<div v-else class="flex flex-col gap-3">
							<div
								v-for="p in promo.rows"
								:key="`promo-${p.name}`"
								class="rounded-lg border p-4"
							>
								<!-- page title + from→to scope -->
								<div class="flex flex-wrap items-center gap-x-2 gap-y-1.5">
									<span class="text-base font-medium text-ink-gray-9">{{
										p.page_title
									}}</span>
									<span class="flex items-center gap-1.5">
										<Badge
											variant="subtle"
											theme="gray"
											:label="p.from_scope || 'User'"
										/>
										<FeatherIcon
											name="arrow-right"
											class="size-3.5 text-ink-gray-5"
										/>
										<Badge
											variant="subtle"
											theme="blue"
											:label="toScopeLabel(p)"
										/>
									</span>
								</div>

								<!-- requester + when -->
								<div
									class="mt-2 flex flex-wrap items-center gap-2 text-sm text-ink-gray-6"
								>
									<Avatar
										size="sm"
										:label="p.requested_by_name || p.requested_by || '?'"
									/>
									<span>{{ p.requested_by_name || p.requested_by }}</span>
									<template v-if="p.created">
										<span class="text-ink-gray-4">·</span>
										<Tooltip :text="exactDate(p.created)">
											<span>{{ timeAgo(p.created) }}</span>
										</Tooltip>
									</template>
								</div>

								<!-- requester's why -->
								<p v-if="p.note" class="mt-2 text-sm text-ink-gray-7">
									{{ p.note }}
								</p>

								<!-- body excerpt (expandable: un-clamps the excerpt) -->
								<div v-if="p.body_excerpt" class="mt-2">
									<div
										class="whitespace-pre-wrap rounded bg-surface-gray-1 px-3 py-2 text-sm text-ink-gray-7"
										:class="promoExpanded[p.name] ? '' : 'line-clamp-3'"
									>
										{{ p.body_excerpt }}
									</div>
									<button
										v-if="p.body_excerpt.length > 160"
										class="mt-1 text-sm text-ink-gray-6 hover:text-ink-gray-8"
										@click="togglePromoBody(p.name)"
									>
										{{ promoExpanded[p.name] ? "Show less" : "Show more" }}
									</button>
								</div>

								<!-- actions -->
								<div class="mt-3 flex flex-wrap items-center gap-2 border-t pt-3">
									<template v-if="p.status === 'Pending'">
										<Button
											variant="solid"
											theme="green"
											label="Approve"
											:loading="promoActing === p.name"
											:disabled="!!promoActing || isMyPromo(p)"
											@click="approvePromotion(p)"
										/>
										<Button
											variant="subtle"
											theme="red"
											label="Reject"
											:disabled="!!promoActing || isMyPromo(p)"
											@click="openPromoReject(p)"
										/>
										<Button
											variant="subtle"
											label="Ask the user"
											iconLeft="help-circle"
											:disabled="!!promoActing"
											@click="openAsk(p.name)"
										/>
										<Button
											variant="ghost"
											label="Go to chat"
											iconLeft="message-circle"
											:disabled="!!promoActing"
											@click="goToChat('promotion', p.name)"
										/>
										<!-- Four-eyes: a reviewer can't decide their OWN request
										     (the server enforces it); disable + explain up front. -->
										<span
											v-if="isMyPromo(p)"
											class="basis-full text-sm text-ink-gray-5"
										>
											You requested this. Another reviewer must decide it.
										</span>
									</template>
									<template v-else>
										<Badge
											variant="subtle"
											:theme="p.status === 'Approved' ? 'green' : 'red'"
											:label="p.status"
										/>
										<Button
											variant="ghost"
											label="Go to chat"
											iconLeft="message-circle"
											@click="goToChat('promotion', p.name)"
										/>
									</template>
								</div>
							</div>

							<!-- N of M + load more -->
							<div class="flex flex-col items-center gap-2 pt-1">
								<span class="text-sm text-ink-gray-5">
									{{ promo.rows.length }} of {{ promo.total }}
								</span>
								<Button
									v-if="promo.hasMore"
									variant="subtle"
									label="Load more"
									:loading="promo.loading"
									@click="fetchPromotions('more')"
								/>
							</div>
						</div>
					</template>

					<!-- ────────── Skill promotions (User→Role/Org widen requests) ────────── -->
					<template v-else>
						<div class="min-w-0">
							<div class="text-base font-semibold text-ink-gray-9">
								Skill sharing requests
							</div>
						</div>

						<div
							v-if="skillPromo.loading && !skillPromo.rows.length"
							class="py-10 text-center"
						>
							<JvSpinner />
						</div>
						<div
							v-else-if="!skillPromo.rows.length"
							class="flex flex-col items-center gap-1 rounded-lg border border-dashed py-14 text-center"
						>
							<FeatherIcon name="git-pull-request" class="size-7 text-ink-gray-5" />
							<span class="mt-1 text-base font-medium text-ink-gray-8">
								No skill sharing requests
							</span>
							<span class="text-p-base text-ink-gray-6">
								When someone asks to share a personal skill with a role or the
								whole company, it appears here for approval.
							</span>
						</div>

						<div v-else class="flex flex-col gap-3">
							<div
								v-for="p in skillPromo.rows"
								:key="`skillpromo-${p.name}`"
								class="rounded-lg border p-4"
							>
								<!-- skill name + from→to scope -->
								<div class="flex flex-wrap items-center gap-x-2 gap-y-1.5">
									<span class="text-base font-medium text-ink-gray-9">{{
										p.skill_name
									}}</span>
									<span class="flex items-center gap-1.5">
										<Badge
											variant="subtle"
											theme="gray"
											:label="p.from_scope || 'User'"
										/>
										<FeatherIcon
											name="arrow-right"
											class="size-3.5 text-ink-gray-5"
										/>
										<Badge
											variant="subtle"
											theme="blue"
											:label="
												p.to_scope === 'Role'
													? 'Role'
													: p.to_scope || 'Org'
											"
										/>
									</span>
								</div>

								<!-- Multi-role audience. While PENDING the reviewer sees every requested
								     role and may drop some before approving: the KEPT set (chips not struck
								     through) is exactly what gets published, and a dropped role can be added
								     back. Once DECIDED these are the REQUESTED roles shown statically (all
								     solid, no trim styling); the roles actually GRANTED live in the decision
								     note, since the request's role set is kept immutable as the original ask. -->
								<div
									v-if="p.to_scope === 'Role' && promoRolesFor(p).length"
									class="mt-2 flex flex-wrap items-center gap-1.5"
								>
									<span class="text-sm text-ink-gray-5">{{
										p.status === "Pending"
											? "Grant to roles:"
											: "Requested roles:"
									}}</span>
									<span
										v-for="r in promoRolesFor(p)"
										:key="r"
										class="inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-sm"
										:class="
											p.status !== 'Pending' || isRoleKept(p, r)
												? 'border-outline-gray-2 bg-surface-gray-2 text-ink-gray-8'
												: 'border-dashed border-outline-gray-2 text-ink-gray-4 line-through'
										"
									>
										{{ r }}
										<button
											v-if="p.status === 'Pending' && !isMyPromo(p)"
											type="button"
											class="-mr-0.5 text-ink-gray-5 hover:text-ink-gray-8"
											:title="
												isRoleKept(p, r)
													? 'Remove this role from the approval'
													: 'Add this role back'
											"
											@click="toggleRole(p, r)"
										>
											<FeatherIcon
												:name="isRoleKept(p, r) ? 'x' : 'plus'"
												class="size-3.5"
											/>
										</button>
									</span>
									<span
										v-if="p.status === 'Pending' && !keptRolesFor(p).length"
										class="text-sm text-ink-red-4"
									>
										Keep at least one role, or reject.
									</span>
								</div>

								<!-- requester + when -->
								<div
									class="mt-2 flex flex-wrap items-center gap-2 text-sm text-ink-gray-6"
								>
									<Avatar
										size="sm"
										:label="p.requested_by_name || p.requested_by || '?'"
									/>
									<span>{{ p.requested_by_name || p.requested_by }}</span>
									<template v-if="p.created">
										<span class="text-ink-gray-4">·</span>
										<Tooltip :text="exactDate(p.created)">
											<span>{{ timeAgo(p.created) }}</span>
										</Tooltip>
									</template>
								</div>

								<!-- requester's why -->
								<p v-if="p.note" class="mt-2 text-sm text-ink-gray-7">
									{{ p.note }}
								</p>

								<!-- snapshot description + invocation policy + File Box routing:
								     EVERY field the approval publishes, so the reviewer decides on
								     the whole content, not just the body (R2-SP-2). -->
								<div
									v-if="
										p.description_snapshot ||
										p.user_invocable_snapshot != null ||
										promoFileBox(p)
									"
									class="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-ink-gray-7"
								>
									<span v-if="p.description_snapshot">
										<span class="text-ink-gray-5">Description:</span>
										{{ p.description_snapshot }}
									</span>
									<Badge
										v-if="p.user_invocable_snapshot != null"
										variant="subtle"
										:theme="p.user_invocable_snapshot ? 'green' : 'gray'"
										:label="
											p.user_invocable_snapshot
												? 'Slash-invocable'
												: 'Not slash-invocable'
										"
									/>
									<Badge
										v-if="promoFileBox(p)"
										variant="subtle"
										:theme="p.use_in_file_box_snapshot ? 'blue' : 'gray'"
										:label="promoFileBox(p)"
									/>
								</div>

								<!-- skill instructions preview (expandable) -->
								<div v-if="p.body_excerpt" class="mt-2">
									<div
										class="whitespace-pre-wrap rounded bg-surface-gray-1 px-3 py-2 text-sm text-ink-gray-7"
										:class="skillPromoExpanded[p.name] ? '' : 'line-clamp-3'"
									>
										{{ p.body_excerpt }}
									</div>
									<button
										v-if="p.body_excerpt.length > 160"
										class="mt-1 text-sm text-ink-gray-6 hover:text-ink-gray-8"
										@click="toggleSkillPromoBody(p.name)"
									>
										{{
											skillPromoExpanded[p.name] ? "Show less" : "Show more"
										}}
									</button>
								</div>

								<!-- Org push-budget warning (loud, non-blocking): approval is still
								     allowed; the reviewer decides informed (ruling 2). -->
								<div
									v-if="p.status === 'Pending' && budgetWarn(p)"
									class="mt-3 rounded-lg border px-3 py-2 text-sm"
									:class="
										budgetWarn(p).level === 'over'
											? 'border-outline-red-2 bg-surface-red-1 text-ink-red-4'
											: 'border-outline-amber-2 bg-surface-amber-1 text-ink-amber-3'
									"
								>
									{{ budgetWarn(p).message }}
								</div>

								<!-- actions -->
								<div class="mt-3 flex flex-wrap items-center gap-2 border-t pt-3">
									<template v-if="p.status === 'Pending'">
										<Button
											variant="solid"
											theme="green"
											label="Approve"
											:loading="skillPromoActing === p.name"
											:disabled="
												!!skillPromoActing ||
												isMyPromo(p) ||
												(p.to_scope === 'Role' && !keptRolesFor(p).length)
											"
											@click="approveSkillPromotion(p)"
										/>
										<Button
											variant="subtle"
											theme="red"
											label="Reject"
											:disabled="!!skillPromoActing || isMyPromo(p)"
											@click="openSkillPromoReject(p)"
										/>
										<!-- Four-eyes: a reviewer can't decide their OWN request
										     (the server enforces it); disable + explain up front. -->
										<span
											v-if="isMyPromo(p)"
											class="basis-full text-sm text-ink-gray-5"
										>
											You requested this. Another reviewer must decide it.
										</span>
									</template>
									<template v-else>
										<Badge
											variant="subtle"
											:theme="p.status === 'Approved' ? 'green' : 'red'"
											:label="p.status"
										/>
										<!-- 5c: a reviewer maintains the shared copy on its own form. -->
										<Button
											v-if="p.shared_skill"
											class="jv-open-shared-skill"
											variant="subtle"
											label="Open shared skill"
											iconLeft="edit-2"
											@click="openSharedSkill(p)"
										/>
									</template>
								</div>
							</div>

							<!-- N of M + load more -->
							<div class="flex flex-col items-center gap-2 pt-1">
								<span class="text-sm text-ink-gray-5">
									{{ skillPromo.rows.length }} of {{ skillPromo.total }}
								</span>
								<Button
									v-if="skillPromo.hasMore"
									variant="subtle"
									label="Load more"
									:loading="skillPromo.loading"
									@click="fetchSkillPromotions('more')"
								/>
							</div>
						</div>
					</template>
				</section>
			</div>
		</div>

		<!-- "Ask the user" follow-up modal (Skills-area rework): the ask is
		     delivered generically - the user sees an ordinary org question, never
		     the reviewer's name. -->
		<Dialog v-model="askDialog.show" :options="{ title: 'Ask the user', size: 'md' }">
			<template #body-content>
				<p class="text-sm text-ink-gray-6">
					The user will see this as an ordinary question from your organisation, with no
					reviewer name. It lands in their Personalise questions.
				</p>
				<FormControl
					type="textarea"
					class="mt-3"
					label="What would you like to ask?"
					:rows="4"
					placeholder="e.g. Should this also apply to rush orders?"
					:modelValue="askDialog.ask"
					@update:modelValue="(v) => (askDialog.ask = v)"
				/>
			</template>
			<template #actions>
				<div class="flex items-center gap-2">
					<Button
						variant="solid"
						label="Send"
						:loading="askDialog.sending"
						@click="submitAsk"
					/>
					<Button
						label="Cancel"
						:disabled="askDialog.sending"
						@click="askDialog.show = false"
					/>
				</div>
			</template>
		</Dialog>

		<!-- Promotion reject modal. The requester's personal page stays intact; the reason (optional)
		     becomes the decision note they can act on. -->
		<Dialog v-model="promoReject.show" :options="{ title: 'Reject promotion', size: 'md' }">
			<template #body-content>
				<p class="text-sm text-ink-gray-6">
					The requester's personal page stays intact. Let them know why this won't be
					published. They can revise and request again.
				</p>
				<FormControl
					type="textarea"
					class="mt-3"
					label="Reason (optional)"
					placeholder="Why not publish this to the wider audience?"
					:modelValue="promoReject.reason"
					@update:modelValue="(v) => (promoReject.reason = v)"
				/>
			</template>
			<template #actions>
				<div class="flex items-center gap-2">
					<Button
						variant="solid"
						theme="red"
						label="Reject"
						:loading="promoActing === (promoReject.p && promoReject.p.name)"
						@click="submitPromoReject"
					/>
					<Button label="Cancel" @click="promoReject.show = false" />
				</div>
			</template>
		</Dialog>

		<!-- Skill-promotion reject modal (Skills-area promotion surfacing):
		     mirrors the wiki promotion reject modal. The requester's private
		     skill stays intact; the reason (optional) becomes the decision note. -->
		<Dialog
			v-model="skillPromoReject.show"
			:options="{ title: 'Reject skill promotion', size: 'md' }"
		>
			<template #body-content>
				<p class="text-sm text-ink-gray-6">
					The requester's private skill stays intact. Let them know why this won't be
					widened. They can revise and request again.
				</p>
				<FormControl
					type="textarea"
					class="mt-3"
					label="Reason (optional)"
					placeholder="Why not share this more widely?"
					:modelValue="skillPromoReject.reason"
					@update:modelValue="(v) => (skillPromoReject.reason = v)"
				/>
			</template>
			<template #actions>
				<div class="flex items-center gap-2">
					<Button
						variant="solid"
						theme="red"
						label="Reject"
						:loading="
							skillPromoActing === (skillPromoReject.p && skillPromoReject.p.name)
						"
						@click="submitSkillPromoReject"
					/>
					<Button label="Cancel" @click="skillPromoReject.show = false" />
				</div>
			</template>
		</Dialog>
	</div>
</template>

<script setup>
// ReviewTab - the two sharing-request queues inside the Skills page: wiki sharing
// (`only="promotions"`) and skill sharing (`only="skillpromotions"`). Each is a list
// of request cards with approve / reject, "Discuss in chat" and, for skills, the org
// push-budget warning. Skill candidates and auto-filling live in Behavioural learning
// (components/learning). Both fetchers use the useListPage monotonic-reqId guard so
// reset / load-more races never interleave.
import { ref, reactive, onMounted } from "vue";
import {
	Avatar,
	Badge,
	Breadcrumbs,
	Button,
	Dialog,
	FeatherIcon,
	FormControl,
	Tooltip,
	confirmDialog,
	toast,
} from "frappe-ui";
import { useRouter } from "vue-router";
import LayoutHeader from "@/components/LayoutHeader.vue";
import SyncPill from "./SyncPill.vue";
import { applyCustomSkills } from "@/api";
import JvSpinner from "@/components/JvSpinner.vue";
import { timeAgo, exactDate } from "@/utils/datetime";
import { setChatPrefill } from "@/composables/chatPrefill";
// Reviewer-only bindings: the sharing queues and the server "Go to chat" bundle.
import {
	listPromotionRequestsPage,
	decidePromotion,
	goToChatContext,
	listSkillPromotions,
	decideSkillPromotion,
	triggerFollowupQuestion,
	preflightSkillPromotion,
} from "@/api/review";
// Org push-budget warning formatter (ruling 2 + CDX-SP-2) — a pure, node-tested
// module that RENDERS the server's projection (never a client-side guess).
import { formatPushProjection } from "./promotionBudget";
// HTML-escape for every untrusted value interpolated into a confirm message
// (ConfirmDialog renders `message` via v-html) — SAR-1 client belt.
import { esc } from "./escapeHtml";
import { promoFileBox } from "@/lib/fileboxSkills";
// Session user: a reviewer who is ALSO the requester can't decide their own
// request (four-eyes); we disable + explain up front (SAR-4 / SPX-4).
import { session } from "@/data/session";
import { errHtml } from "@/lib/errors";

const emit = defineEmits(["changed"]);
// `only`: which queue to show ("promotions" = wiki sharing, "skillpromotions" = skill
// sharing); `crumb`: the header label.
const props = defineProps({
	only: { type: String, required: true },
	crumb: { type: String, default: "Review" },
});
const router = useRouter();

// ── state ────────────────────────────────────────────────────────────────────
// The shared-skills push status pill (renders nothing while idle). Skill sharing
// approvals trigger a push, so it is checked after one (see pushSharedSkills).
const syncPill = ref(null);

// Wiki sharing queue: its own reqId-guarded envelope, fetched on mount.
const promo = reactive({ rows: [], total: 0, hasMore: false, loading: false });
const promoLoaded = ref(false);
const promoActing = ref(""); // promotion request name currently deciding
const promoExpanded = reactive({}); // name -> bool (un-clamp the body excerpt)
const promoReject = reactive({ show: false, p: null, reason: "" });
// Skill sharing queue (sibling of the wiki queue): its own reqId-guarded envelope,
// plus the container push-budget context (pushCount/pushBudget) that drives the
// ruling-2 Org-approval warning. Fetched on mount.
const skillPromo = reactive({
	rows: [],
	total: 0,
	hasMore: false,
	loading: false,
	pushCount: 0,
	pushBudget: 0,
});
const skillPromoLoaded = ref(false);
const skillPromoActing = ref(""); // skill promotion request name currently deciding
const skillPromoExpanded = reactive({}); // name -> bool (un-clamp the instructions excerpt)
const skillPromoReject = reactive({ show: false, p: null, reason: "" });
// Multi-role reviewer trim: per-request KEPT role set. Absent key => default to the
// full requested set (no mutation during render). Toggling writes an explicit array
// here; the approve payload sends exactly this (the server refuses any role outside
// the request). Keyed by request name, so it survives the needs_reconfirm re-open.
const skillPromoKept = reactive({});
// The full ordered role set a request targets (child rows, or the legacy scalar).
function promoRolesFor(p) {
	if (p.target_roles && p.target_roles.length) return p.target_roles;
	return p.target_role ? [p.target_role] : [];
}
function keptRolesFor(p) {
	return skillPromoKept[p.name] ?? promoRolesFor(p);
}
function isRoleKept(p, r) {
	return keptRolesFor(p).includes(r);
}
// Toggle a role in/out of the kept set. Re-adding restores the ORIGINAL requested
// order so the published primary (first) is stable regardless of click order.
function toggleRole(p, r) {
	const kept = keptRolesFor(p);
	if (kept.includes(r)) {
		skillPromoKept[p.name] = kept.filter((x) => x !== r);
	} else {
		skillPromoKept[p.name] = promoRolesFor(p).filter((x) => x === r || kept.includes(x));
	}
}
// "Ask the user" follow-up dialog. `name` is the promotion request name.
const askDialog = reactive({ show: false, name: "", ask: "", sending: false });

// ── display helpers ──────────────────────────────────────────────────────────
function excerpt(s, n = 220) {
	const t = String(s || "").trim();
	return t.length > n ? t.slice(0, n - 1).trimEnd() + "…" : t;
}
// ── wiki sharing queue ────────────────────────────────────
// Own monotonic reqId guard: a reset racing a load-more never interleaves.
// Fetched on mount; refreshed after every decide.
let promoReq = 0;
async function fetchPromotions(mode = "reset") {
	const id = ++promoReq;
	const append = mode === "more";
	promo.loading = true;
	try {
		const res = await listPromotionRequestsPage({
			status: "Pending",
			start: append ? promo.rows.length : 0,
			page_length: 20,
		});
		if (id !== promoReq) return; // stale - a newer request superseded this one
		promo.rows = mergeRows(promo.rows, res.rows || [], append);
		promo.total = res.total || 0;
		promo.hasMore = !!res.has_more;
		promoLoaded.value = true;
	} catch (e) {
		if (id !== promoReq) return;
		toast.error(errHtml(e));
	} finally {
		if (id === promoReq) promo.loading = false;
	}
}
function togglePromoBody(name) {
	promoExpanded[name] = !promoExpanded[name];
}
function toScopeLabel(p) {
	return p.to_scope === "Role" ? `Role: ${p.target_role || "-"}` : p.to_scope || "Org";
}
// Four-eyes cue (shared by the wiki + skill queues): the viewing reviewer
// authored this request, so the server will reject their own decide. Disable
// Approve/Reject and say so up front rather than letting the doomed click 403.
// Four-eyes: a reviewer cannot decide their OWN request. This MIRRORS the server
// rule (wiki.py::_decide_promotion, custom_skills_api.py::decide_skill_promotion)
// and must mirror its Administrator carve-out too. Both servers read
// `reviewer == req.owner and reviewer != "Administrator"`, so Administrator may
// decide its own request; without the same carve-out here the UI was STRICTER
// than the server and sat Approve/Reject disabled on a request the server would
// have accepted, leaving an Administrator-owned pending request undecidable from
// the page. Keep the two in sync: a gate that over-refuses is as broken as one
// that under-refuses, it just fails silently instead of with an error.
function isMyPromo(p) {
	if (session.user === "Administrator") return false;
	return !!p && !!p.requested_by && p.requested_by === session.user;
}
// The decision is irreversible from the user's side, so Approve confirms with
// the concrete visibility implication (who can now read the page). Every
// untrusted value is HTML-escaped — the message renders through v-html (SAR-1).
function approvePromotion(p) {
	const target = p.to_scope === "Role" ? `Role: ${esc(p.target_role || "-")}` : "Org";
	const who = p.to_scope === "Role" ? "that role" : "everyone";
	confirmDialog({
		title: "Approve promotion?",
		message:
			`This publishes “${esc(p.page_title)}” to ${target}, visible to ${who}. ` +
			"The requester's personal page stays intact.",
		onConfirm: async ({ hideDialog }) => {
			hideDialog();
			await decidePromo(p, 1, "");
		},
	});
}
function openPromoReject(p) {
	promoReject.p = p;
	promoReject.reason = "";
	promoReject.show = true;
}
async function submitPromoReject() {
	if (!promoReject.p) return;
	const ok = await decidePromo(promoReject.p, 0, (promoReject.reason || "").trim());
	if (ok) promoReject.show = false;
}
async function decidePromo(p, approve, note) {
	promoActing.value = p.name;
	try {
		const r = await decidePromotion(p.name, approve, note);
		if (r && r.ok === false) {
			// stale / already-decided (TOCTOU-safe server re-read): also refresh so
			// the stale card leaves the Pending list immediately, not just toast.
			toast.error(
				r.reason ||
					"This promotion was not decided. Check the reloaded list, then try again."
			);
			fetchPromotions("reset");
			emit("changed");
			return false;
		}
		toast.success(approve ? "Promotion approved" : "Promotion rejected");
		fetchPromotions("reset");
		emit("changed");
		return true;
	} catch (e) {
		toast.error(errHtml(e));
		return false;
	} finally {
		promoActing.value = "";
	}
}

// ── skill sharing queue ─────────────────
// The sibling of the wiki promotions queue, its own reqId guard. Envelope also
// carries push_count/push_budget so the Org approve affordance can warn near the
// container cap (ruling 2). Fetched lazily on first open; refreshed after decide.
let skillPromoReq = 0;
async function fetchSkillPromotions(mode = "reset") {
	const id = ++skillPromoReq;
	const append = mode === "more";
	skillPromo.loading = true;
	try {
		const res = await listSkillPromotions({
			status: "Pending",
			start: append ? skillPromo.rows.length : 0,
			page_length: 20,
		});
		if (id !== skillPromoReq) return; // stale - a newer request superseded this one
		skillPromo.rows = mergeRows(skillPromo.rows, res.rows || [], append);
		skillPromo.total = res.total || 0;
		skillPromo.hasMore = !!res.has_more;
		skillPromo.pushCount = res.push_count || 0;
		skillPromo.pushBudget = res.push_budget || 0;
		skillPromoLoaded.value = true;
	} catch (e) {
		if (id !== skillPromoReq) return;
		toast.error(errHtml(e));
	} finally {
		if (id === skillPromoReq) skillPromo.loading = false;
	}
}
function toggleSkillPromoBody(name) {
	skillPromoExpanded[name] = !skillPromoExpanded[name];
}
// Loud, non-blocking Org push-budget warning (ruling 2 + CDX-SP-2): renders the
// SERVER's per-row push_projection (which shares build_push_payload's exact logic)
// — never a client-side count guess. Null for Role/User targets or when there's
// room; the approval is ALWAYS allowed - the reviewer decides informed.
function budgetWarn(p) {
	return formatPushProjection(p.push_projection);
}
// Approve confirms with the concrete visibility implication + a FRESH server
// projection recomputed at the moment of decision (CDX-SP-2): the on-card banner
// uses the list-load projection, but a concurrent promotion/edit could have moved
// the budget since, so we re-preflight before the reviewer commits. The reviewer
// then confirms against THAT fresh projection, which is passed to the decide call
// as their acknowledgement — the server rebinds it under the decision transaction
// and refuses to publish (asking for a fresh confirm) if the catalog moved again
// (R2-SP-5). Publishing the snapshot is irreversible from the requester's side.
async function approveSkillPromotion(p) {
	// Confirm + publish the KEPT roles (the reviewer may have trimmed the request),
	// not the original ask. keptRolesFor reads the live per-request selection.
	const kept = keptRolesFor(p);
	// Recompute the budget truth fresh; fall back to the list-load projection if the
	// preflight call fails (never block the decision on a warning fetch). The server
	// re-checks at decide time and asks for a fresh confirm if the catalog moved.
	let ackProjection = p.push_projection || null;
	try {
		const pre = await preflightSkillPromotion(p.name);
		ackProjection = (pre && pre.push_projection) || null;
	} catch (e) {
		// keep the list-load projection
	}
	// Short on purpose: the card behind this dialog already shows the reviewed
	// description, slash flag and instructions, and the full budget banner. The
	// message renders through v-html (SAR-1), so role names are escaped.
	let message =
		p.to_scope === "Role"
			? `People with ${esc(kept.join(", ") || "-")} can use it.`
			: "Everyone in your org can use it. Your assistant picks it up in a few seconds.";
	// File Box routing is published with the skill too.
	if (promoFileBox(p)) message += ` ${esc(promoFileBox(p))}.`;
	const warn = formatPushProjection(ackProjection);
	if (warn) {
		const limit = warn.projection.budget;
		message +=
			warn.level === "over"
				? ` It goes over the ${limit}-skill limit, so your assistant cannot load it until a shared skill is removed.`
				: ` It takes the last of the ${limit} shared-skill slots.`;
	}
	confirmDialog({
		title: `Approve “${p.skill_name}”?`,
		message,
		onConfirm: async ({ hideDialog }) => {
			hideDialog();
			// Re-read the kept set at confirm time; send only for Role scope.
			const approved = p.to_scope === "Role" ? keptRolesFor(p) : null;
			await decideSkillPromo(p, 1, "", ackProjection, approved);
		},
	});
}
function openSkillPromoReject(p) {
	skillPromoReject.p = p;
	skillPromoReject.reason = "";
	skillPromoReject.show = true;
}
async function submitSkillPromoReject() {
	if (!skillPromoReject.p) return;
	const ok = await decideSkillPromo(
		skillPromoReject.p,
		0,
		(skillPromoReject.reason || "").trim()
	);
	if (ok) skillPromoReject.show = false;
}
async function decideSkillPromo(p, approve, note, ackProjection = null, approvedRoles = null) {
	skillPromoActing.value = p.name;
	try {
		const r = await decideSkillPromotion(p.name, approve, note, ackProjection, approvedRoles);
		if (r && r.needs_reconfirm) {
			// R2-SP-5: the shared catalog moved since the reviewer's ack, so the
			// server published NOTHING. Refresh the row's projection and re-open the
			// approve confirm with the NEW impact — a fresh preflight + ack.
			toast.error(r.reason || "The push impact changed. Please confirm again.");
			const merged = { ...p, push_projection: r.push_projection || p.push_projection };
			const i = skillPromo.rows.findIndex((x) => x.name === p.name);
			if (i !== -1) skillPromo.rows[i] = merged;
			approveSkillPromotion(merged);
			return false;
		}
		if (r && r.ok === false) {
			// stale / already-decided request (TOCTOU-safe server re-read): also
			// refresh so the stale card leaves the Pending list immediately.
			toast.error(
				r.reason ||
					"This promotion was not decided. Check the reloaded list, then try again."
			);
			fetchSkillPromotions("reset");
			emit("changed");
			return false;
		}
		// On a successful APPROVE the server returns the FINAL projection — which
		// skill (if any) the push actually drops — so we name it instead of a generic
		// toast (R2-SP-5). A clean approval / any reject shows the plain success.
		const done = formatPushProjection(r && r.push_projection);
		if (approve && done) toast.success(`Skill promotion approved. ${done.message}`);
		else toast.success(approve ? "Skill promotion approved" : "Skill promotion rejected");
		// An approval that lands the skill in the shared push set is pushed now:
		// nothing else would, until an unrelated container restart.
		if (approve && r && r.needs_apply) pushSharedSkills();
		fetchSkillPromotions("reset");
		emit("changed");
		return true;
	} catch (e) {
		// Four-eyes (a reviewer cannot approve their OWN request) + reviewer-gate
		// come back as a PermissionError - surface the honest server message.
		toast.error(errHtml(e));
		return false;
	} finally {
		skillPromoActing.value = "";
	}
}

// ── "Ask the user" follow-up ─────────────────────────────────────────────────
// Opens the shared dialog for a promotion request name. The
// server rephrases the ask into a generic-tone question inserted into that user's
// bank - no reviewer attribution ever shown to the user (DESIGN.md §6).
function openAsk(name) {
	askDialog.name = name;
	askDialog.ask = "";
	askDialog.show = true;
}
async function submitAsk() {
	const ask = (askDialog.ask || "").trim();
	if (!ask) {
		toast.error("Enter what you would like to ask the user.");
		return;
	}
	askDialog.sending = true;
	try {
		await triggerFollowupQuestion(askDialog.name, ask);
		toast.success("Added to their questions");
		askDialog.show = false;
	} catch (e) {
		toast.error(errHtml(e));
	} finally {
		askDialog.sending = false;
	}
}
// The live shared copy an approved promotion published, on its own form, where a
// skill reviewer may edit it (5c).
function openSharedSkill(p) {
	if (!p.shared_skill) return;
	router.push({ name: "SkillDetail", params: { id: p.shared_skill } });
}

// append dedupes by name so a reset racing a load-more can never mint duplicate
// v-for keys even if a stale page slips through (belt to the reqId braces)
function mergeRows(prev, next, append) {
	if (!append) return next;
	const seen = new Set(prev.map((r) => r.name));
	return [...prev, ...next.filter((r) => !seen.has(r.name))];
}

// "Go to chat": prefer the server-assembled background
// bundle (go_to_chat_context - richer: origin, the linked question + the user's
// answer, who the user is + roles, the approval implication, a unified diff).
// A failure surfaces an error toast (there is no client-side fallback).
async function goToChat(kind, name) {
	try {
		const res = await goToChatContext(kind, name);
		const text = (res && res.prompt) || "";
		if (!text) throw new Error("empty bundle");
		setChatPrefill({ text, autoSend: true });
		router.push("/");
	} catch (e) {
		toast.error(errHtml(e));
	}
}

// Push the shared skills now, after an approval that changed one. The
// API call never depends on the pill being mounted, so a queue switch or leaving
// the page mid-request cannot drop the push; the pill then shows progress and any
// failure.
async function pushSharedSkills() {
	try {
		await applyCustomSkills();
	} catch (e) {
		toast.error(errHtml(e));
		return;
	}
	syncPill.value && syncPill.value.checkNow();
}

// ── init ─────────────────────────────────────────────────────────────────────
function reloadAll() {
	if (props.only === "promotions") fetchPromotions("reset");
	else fetchSkillPromotions("reset");
}
onMounted(reloadAll);
</script>
