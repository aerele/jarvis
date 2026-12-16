// Record links in a rendered reply (moved out of ChatView so it can be tested).
// `refs` is {document name: DocType} from the turn's tool calls; `re` matches any of the names.
const _deskSlug = (dt) => String(dt).toLowerCase().replace(/ /g, "-");
export const _escAttr = (s) =>
	String(s).replace(
		/[&<>"']/g,
		(c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
	);
function docLinkHtml(name, dt, shownHtml) {
	// `dt` comes from tool args/results (LLM- or user-written data), so it is
	// encoded for the URL and escaped for the attribute.
	const url = `/app/${encodeURIComponent(_deskSlug(dt))}/${encodeURIComponent(name)}`;
	return `<a href="${url}" target="_blank" rel="noopener" class="jv-doclink" title="Open ${_escAttr(
		dt,
	)} in ERPNext">${shownHtml}</a>`;
}
// Turn known document IDs in the rendered markdown HTML into Desk links, without
// touching text already inside an <a> (so markdown links stay intact).
export function linkifyDocs(html, refs, re) {
	if (!html) return html;
	// Inline code that was a bare name (markdown.js "jv-md-name"): a record the
	// reply's tool results returned becomes the record link when the WHOLE span
	// is that name; anything else is plain text, never a code chip.
	html = html.replace(/<span class="jv-md-name">([^<]*)<\/span>/g, (_m, esc) => {
		const name = esc
			.replace(/&lt;/g, "<")
			.replace(/&gt;/g, ">")
			.replace(/&quot;/g, '"')
			.replace(/&#39;/g, "'")
			.replace(/&amp;/g, "&");
		const dt = Object.prototype.hasOwnProperty.call(refs, name) ? refs[name] : null;
		return dt ? docLinkHtml(name, dt, esc) : esc;
	});
	if (!re) return html;
	let inAnchor = 0;
	return html.replace(
		/(<a\b[^>]*>)|(<\/a>)|(<[^>]+>)|([^<]+)/gi,
		(m, aOpen, aClose, otherTag, text) => {
			if (aOpen) {
				inAnchor++;
				return aOpen;
			}
			if (aClose) {
				inAnchor = Math.max(0, inAnchor - 1);
				return aClose;
			}
			if (otherTag != null) return otherTag;
			if (inAnchor) return text;
			return text.replace(re, (name) => {
				const dt = refs[name];
				if (!dt) return name;
				// `dt` comes from tool args/results (LLM- or user-written data), so it is
				// encoded for the URL and escaped for the attribute. `name` already matched
				// escaped text.
				return docLinkHtml(name, dt, name);
			});
		},
	);
}
