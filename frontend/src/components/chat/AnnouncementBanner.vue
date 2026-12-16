<template>
	<!-- Soft, dismissible operator announcement: top-of-chat, coloured by severity
	     (Info -> blue, Warning -> amber). The title renders as PLAIN TEXT through
	     Banner's {{ }} interpolation. The body is markdown (the console's Message
	     field is a markdown editor), so it renders through renderMarkdown: that
	     escapes the whole source first, only then builds its own tags, and links
	     only http(s) targets, so operator prose can format text but can't inject
	     markup. The CTA is scheme-gated (isSafeLink) and only ever an http(s) link.
	     Visibility (yield to greeting/booting/urgent alerts; win the top slot over
	     the update banner) is decided by the caller's v-if. -->
	<div class="jv-announcementbanner">
		<Banner :type="tone" :title="announcement.title" align="start">
			<div v-if="messageHtml" class="jv-an-md" :class="bodyClass" v-html="messageHtml"></div>
			<template #action>
				<a
					v-if="isSafeLink(announcement.link_url)"
					class="jv-an-link"
					:href="announcement.link_url"
					target="_blank"
					rel="noopener noreferrer"
					>{{ announcement.link_label || "Learn more" }}</a
				>
				<button
					class="jv-an-x"
					type="button"
					aria-label="Dismiss announcement"
					@click="dismissAnnouncement"
				>
					<FeatherIcon name="x" class="size-3.5" />
				</button>
			</template>
		</Banner>
	</div>
</template>

<script setup>
// AnnouncementBanner: the fleet-wide operator announcement as a soft strip. Unlike
// UpdateBanner it has no minimise-into-pill FLIP - dismiss just snoozes per-device
// (announcementGate.dismissAnnouncement) and the reactive showAnnouncement hides it.
// `announcement` is the stable, non-reactive boot payload, so `tone` is a plain
// const, not computed().
import Banner from "@/components/Banner.vue";
import { FeatherIcon } from "frappe-ui";
import { bannerToneFor, isSafeLink } from "@/announcementNudge";
import { announcement, dismissAnnouncement } from "@/announcementGate";
import { renderMarkdown } from "@/markdown";

const tone = bannerToneFor(announcement);
const messageHtml = renderMarkdown(announcement.message);
// Same look as Banner.vue's own message line: muted under a title, or the primary
// line in the tone's ink when there is no title.
const bodyClass = announcement.title
	? "mt-0.5 text-p-xs text-ink-gray-7"
	: ["text-sm", tone === "warning" ? "text-ink-amber-3" : "text-ink-blue-3"];
</script>

<style scoped>
.jv-announcementbanner {
	margin: 12px 18px 0;
}

/* The rendered markdown body. Its nodes come from v-html and carry no scope
   attribute, so they are styled via :deep(). Compact spacing keeps a short notice
   reading as a strip, not a document. */
.jv-an-md :deep(p) {
	margin: 0;
}
.jv-an-md :deep(p + p),
.jv-an-md :deep(ul),
.jv-an-md :deep(ol) {
	margin-top: 4px;
}
.jv-an-md :deep(ul),
.jv-an-md :deep(ol) {
	margin-bottom: 0;
	padding-left: 18px;
}
.jv-an-md :deep(ul) {
	list-style: disc;
}
.jv-an-md :deep(ol) {
	list-style: decimal;
}
.jv-an-md :deep(strong) {
	font-weight: 600;
}
.jv-an-md :deep(a) {
	color: inherit;
	text-decoration: underline;
}
.jv-an-md :deep(code) {
	font-size: 0.95em;
	padding: 0 3px;
	border-radius: 4px;
	background: color-mix(in srgb, var(--text) 8%, transparent);
}

/* The CTA link + dismiss ×, styled here since Banner is a child scope. Real
   controls (keyboard-reachable); neutral ink so they don't fight the tonal fill. */
.jv-an-link {
	height: 26px;
	display: inline-flex;
	align-items: center;
	padding: 0 10px;
	border: 1px solid color-mix(in srgb, var(--text) 20%, transparent);
	border-radius: 7px;
	font-size: 12px;
	font-weight: 500;
	color: var(--text-2);
	text-decoration: none;
	white-space: nowrap;
}
.jv-an-link:hover {
	background: color-mix(in srgb, var(--text) 8%, transparent);
}
.jv-an-x {
	display: inline-flex;
	align-items: center;
	justify-content: center;
	width: 26px;
	height: 26px;
	border: none;
	border-radius: 7px;
	background: transparent;
	color: var(--text-2);
	cursor: pointer;
}
.jv-an-x:hover {
	background: color-mix(in srgb, var(--text) 12%, transparent);
}
.jv-an-link:focus-visible,
.jv-an-x:focus-visible {
	outline: 2px solid var(--text-2);
	outline-offset: 2px;
}
</style>
