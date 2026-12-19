import { codeBlockHtml, parseFence } from "./lib/codeBlockHtml.js";

// Compact GFM renderer - enough for agent replies: paragraphs, bold/italic,
// strikethrough, inline code, links, nested bullet/number lists, blockquotes,
// thematic breaks (---/***/___), and pipe tables (rendered into the imported
// design's table look via the .jv-md classes in ChatView's styles).
function esc(s) {
	return String(s).replace(
		/[&<>"]/g,
		(c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])
	);
}

// A site-relative Desk path the agent cites after creating/locating a record,
// e.g. "/app/dashboard-view/Customer-Item Manufacturing Priority". Worth a
// clickable link either way it shows up: alone inside a code span (the agent's
// usual way of citing one) or as bare text. Docnames routinely contain spaces,
// so the href percent-encodes them while the visible text stays exactly what
// the agent wrote.
const APP_PATH_RE = /^\/app\/\S[^\n]*$/;
const EMAIL_RE = /^[^\s@<>()=;"'`]+@[^\s@<>()=;"'`]+\.[A-Za-z]{2,}$/;
// Backtick text that is really code: brackets, operators, quotes, a dotted or
// snake_case field path, a path, or spaces around an operator. Anything else
// (a record id, an account or party name) is a name, not code.
const CODE_CHARS_RE = /[=(){}\[\]<>;"'`\\]/;
const CODE_PATH_RE = /\w\.\w|[a-z]_[a-z]|^[/~$@#]|\/\/|^-/;
const CODE_SPACED_OP_RE = /\s[-+*/%!|&^~?:,]+\s|\s[-+*/%!|&^~?:]+\S|\S[+*/%!|&^~?]+\s/;
// Set by renderMarkdown for the duration of one render; off for wiki, notes, etc.
let nameMode = false;
// Also per render: on when the view handles code-block clicks (opts.copyCode, chat).
// Only then do file names in backticks and GitHub links become chips, since the chip
// styles live with that view.
let richMode = false;
// ERPNext names that carry the company abbreviation: "Cash - ATD", "Demo Bank Account - ATD",
// "Stores (Main) - ATD". The " - " is part of the name. The suffix must be UPPERCASE or digits
// and the name at least 3 characters, so lower-case arithmetic such as `a - b` stays code.
// One " (Word)" group is allowed; no underscores, so a snake_case id is never a name here.
const NAME_ABBR_RE =
	/^[A-Za-z0-9][A-Za-z0-9 .&'\/,]{2,}?(?: \([A-Za-z0-9 .&'\/,]+\))?(?: [A-Za-z0-9 .&'\/,]+?)? - [A-Z0-9]{1,10}$/;
function isNameText(text) {
	if (!nameMode) return false;
	if (!text || text.length > 80 || text.includes("\n")) return false;
	if (NAME_ABBR_RE.test(text)) return true;
	if (CODE_CHARS_RE.test(text) || CODE_PATH_RE.test(text) || CODE_SPACED_OP_RE.test(text)) {
		return false;
	}
	return true;
}

// `overdue.py:12`, `src/lib/x.js`: a file name with a known extension and an optional
// :line. A whitelist of extensions keeps `response.cfg_value` style code as plain code.
const FILE_EXTS =
	"py|js|jsx|ts|tsx|mjs|cjs|vue|json|md|mdx|yml|yaml|toml|css|scss|html|htm|sh|bash|sql|txt|cfg|ini|conf|csv|xml|rb|go|rs|java|kt|cpp|hpp|php|ipynb|tf|proto|graphql|lock";
const FILE_CHIP_RE = new RegExp(
	`^((?:\\.{1,2}/)?(?:[\\w.@~+-]+/)*)([\\w@+-][\\w.@+-]*\\.(?:${FILE_EXTS}))(?::(\\d+))?$`,
	"i"
);
function fileChip(dir, name, line, href) {
	const title = esc(dir + name + (line ? `:${line}` : ""));
	const lineHtml = line ? `<span class="jv-fchip-line">:${esc(line)}</span>` : "";
	const body = `${esc(name)}${lineHtml}`;
	if (href) {
		return `<a href="${href}" target="_blank" rel="noopener" class="jv-md-link jv-fchip" title="${title}">${body}</a>`;
	}
	return `<code class="jv-md-code jv-fchip" title="${title}">${body}</code>`;
}
const GH_ITEM_RE =
	/^https:\/\/github\.com\/([\w.-]+)\/([\w.-]+)\/(pull|issues)\/(\d+)(?:[/?#]\S*)?$/;
const GH_BLOB_RE =
	/^https:\/\/github\.com\/([\w.-]+)\/([\w.-]+)\/blob\/([^/\s]+)\/([^\s#?]+?)(?:[?][^#\s]*)?(?:#L(\d+)(?:-L\d+)?)?$/;
// A markdown link whose target is a GitHub pull / issue / file URL: a chip, keeping the href.
function githubChipLink(target) {
	const item = GH_ITEM_RE.exec(target);
	if (item) {
		const [, owner, repo, , num] = item;
		return `<a href="${target}" target="_blank" rel="noopener" class="jv-md-link jv-ghchip" title="${owner}/${repo} #${num}">${owner}/${repo} #${num}</a>`;
	}
	const blob = GH_BLOB_RE.exec(target);
	if (blob) {
		const path = blob[4];
		const name = path.slice(path.lastIndexOf("/") + 1);
		const dir = path.slice(0, path.length - name.length);
		return fileChip(dir, name, blob[5] || "", target);
	}
	return "";
}
// A bare GitHub URL in running text becomes [url](url), so the link pass chips it.
function linkBareGithub(t) {
	return t.replace(/https:\/\/github\.com\/[^\s<>()\[\]"'\u0000]+/g, (m, off, str) => {
		const prev = off ? str[off - 1] : "";
		if (prev && !/[\s(]/.test(prev)) return m;
		if (prev === "(" && str[off - 2] === "]") return m;
		const before = str.slice(0, off);
		if (before.lastIndexOf("[") > before.lastIndexOf("]")) return m;
		let url = m;
		let trail = "";
		while (/[.,;:!?]/.test(url[url.length - 1])) {
			trail = url[url.length - 1] + trail;
			url = url.slice(0, -1);
		}
		if (!GH_ITEM_RE.test(url) && !GH_BLOB_RE.test(url)) return m;
		return `[${url}](${url})${trail}`;
	});
}

function appPathHref(path) {
	return path.replace(/ /g, "%20");
}

function appPathLink(path) {
	return `<a href="${esc(
		appPathHref(path)
	)}" target="_blank" rel="noopener" class="jv-md-link">${esc(path)}</a>`;
}

function inline(s) {
	// Stash inline code spans behind a NUL sentinel FIRST, so none of the transforms
	// below touch content meant to render verbatim: the <br> re-permit, and also
	// **bold**/*em*/~~del~~/links (which previously leaked into code-span text, e.g.
	// `a*b*c` rendered a stray <em>). Restored last, HTML-escaped. NUL never occurs in
	// agent/user text, so it can't collide with real content.
	const codes = [];
	// Bare (non-code) "/app/..." paths get the same sentinel treatment, so bold/em/
	// link transforms below can't mangle a slash-heavy path. Only triggers after
	// start-of-string/whitespace/an opening bracket or quote, so a path segment
	// inside a full external URL ("https://x.com/app/foo") is never mistaken for a
	// site-relative one. Bare text has no delimiter marking where a (possibly
	// space-containing) path ends, so it stops at the first whitespace and trims
	// trailing sentence punctuation; a docname with embedded spaces still comes
	// through correctly when the agent wraps it in backticks, as in the bug's own
	// evidence. The match also excludes ]/[/( so it can't run past the end of
	// enclosing markdown link syntax ("[/app/foo](https://...)") and swallow the
	// whole thing as one "path" — the restore pass below separately guards against
	// nesting a second <a> inside a link built around that syntax.
	const appLinks = [];
	let t = String(s)
		// Strip NUL first so attacker-supplied input can't collide with the sentinel below.
		.replace(/\u0000/g, "")
		.replace(/`([^`]+)`/g, (_m, c) => {
			codes.push(c);
			return `\u0000C${codes.length - 1}\u0000`;
		})
		.replace(/(^|[\s([{"'])(\/app\/[^\s<>"')\]\[(\u0000]+)/g, (_m, pre, rawPath) => {
			let path = rawPath;
			let trail = "";
			while (path.length > "/app/".length && /[.,;:!?)\]}'"]/.test(path[path.length - 1])) {
				trail = path[path.length - 1] + trail;
				path = path.slice(0, -1);
			}
			appLinks.push(path);
			return pre + `\u0000A${appLinks.length - 1}\u0000` + trail;
		});
	if (richMode) t = linkBareGithub(t);
	t = esc(t);
	// esc() escaped ALL html (XSS-safe for LLM output). Re-permit ONLY a bare,
	// attribute-less <br> (also <br/> and <br />): it's the standard way to line-break
	// inside a GFM table cell, which agents rely on, and it's inert — no attributes
	// means no script/handler/URL surface. The attribute form (&lt;br onload=...&gt;)
	// deliberately stays escaped, so the safe posture holds.
	t = t.replace(/&lt;br\s*\/?&gt;/gi, "<br>");
	t = t.replace(/~~([^~]+)~~/g, "<del>$1</del>");
	t = t.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
	t = t.replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>");
	t = t.replace(
		/\[([^\]]+)\]\((https?:[^)]+|\u0000A(\d+)\u0000)\)/g,
		(_match, label, target, appIndex) => {
			const href =
				appIndex === undefined ? target : esc(appPathHref(appLinks[Number(appIndex)]));
			if (richMode && appIndex === undefined) {
				const chip = githubChipLink(target);
				if (chip) return chip;
			}
			return `<a href="${href}" target="_blank" rel="noopener" class="jv-md-link">${label}</a>`;
		}
	);
	// Restore both sentinel kinds in ONE pass that tracks whether we're already
	// inside an <a> the http(s) link transform above just built (e.g. an agent
	// citing "[/app/foo](https://docs...)" or "[`/app/foo`](https://docs...)" -
	// the /app/ path IS that link's own text). Wrapping it in a SECOND <a> there
	// would nest anchors, which a browser resolves by silently closing the outer
	// one - the external link goes dead and only the inner path stays clickable.
	// So inside an anchor a sentinel restores to its inert form (plain text /
	// <code>) same as it always did pre-linkification; only outside one does it
	// become its own link. Mirrors the inAnchor walk ChatView's linkifyDocs()
	// already uses for the same reason.
	let inAnchor = 0;
	t = t.replace(
		/(<a\b[^>]*>)|(<\/a>)|(?:\u0000A(\d+)\u0000)|(?:\u0000C(\d+)\u0000)/g,
		(_m, aOpen, aClose, appIdx, codeIdx) => {
			if (aOpen) {
				inAnchor++;
				return aOpen;
			}
			if (aClose) {
				inAnchor = Math.max(0, inAnchor - 1);
				return aClose;
			}
			if (appIdx !== undefined) {
				const path = appLinks[Number(appIdx)];
				return inAnchor ? esc(path) : appPathLink(path);
			}
			// Restore code spans, escaping their raw content so it renders verbatim
			// (a <br>, **bold**, etc. inside backticks shows as literal text, not
			// markup). A code span whose ENTIRE content is a site-relative
			// "/app/..." path becomes a link instead - that's the agent's usual way
			// of citing where it put something, and a plain grey code box reads as
			// inert text, which is exactly the bug (the user missed a link and
			// re-asked for the dashboard). Anything else inside backticks stays a
			// literal code span; arbitrary code is never auto-linked.
			const raw = codes[Number(codeIdx)];
			const trimmed = raw.trim();
			if (!inAnchor && APP_PATH_RE.test(trimmed)) return appPathLink(trimmed);
			if (!inAnchor && nameMode && EMAIL_RE.test(trimmed)) return esc(trimmed);
			// A record id or party name: no code chip. ChatView's linkifyDocs turns
			// it into the record link when this reply's tool results name it;
			// otherwise it stays plain text.
			if (!inAnchor && isNameText(trimmed)) {
				return `<span class="jv-md-name">${esc(trimmed)}</span>`;
			}
			if (richMode) {
				const file = FILE_CHIP_RE.exec(trimmed);
				if (file) return fileChip(file[1], file[2], file[3] || "", "");
			}
			return `<code class="jv-md-code">${esc(raw)}</code>`;
		}
	);
	return t;
}

// Whole-cell status words that get a dot (case-insensitive). Overdue is amber, Paid and
// Completed are green, every other word here is grey.
const STATUS_TONE = {
	overdue: "warn",
	paid: "ok",
	completed: "ok",
	unpaid: "mute",
	draft: "mute",
	pending: "mute",
	open: "mute",
	cancelled: "mute",
	submitted: "mute",
	return: "mute",
	"partly paid": "mute",
	closed: "mute",
	"to bill": "mute",
	"to deliver": "mute",
};
const NUMBER_CELL_RE = /^[-+]?[\d,]+(\.\d+)?%?$/;

// Status dot class for a cell's raw markdown text, or "" when it is not a status word.
function statusClass(raw) {
	const tone = STATUS_TONE[raw.trim().toLowerCase()];
	return tone ? ` class="jv-md-status jv-md-status-${tone}"` : "";
}

function renderTable(rows) {
	const cells = (r) =>
		r
			.replace(/^\||\|$/g, "")
			.split("|")
			.map((c) => c.trim());
	const head = cells(rows[0]);
	const aligns = cells(rows[1]).map((s) =>
		/^:-+:$/.test(s) ? "center" : /-+:$/.test(s) ? "right" : "left"
	);
	const body = rows.slice(2).map(cells);
	// A column whose non-empty body cells are all numbers reads right-aligned, header included.
	// Decided from the rows seen so far, so a streaming partial table re-aligns as rows arrive.
	const numeric = head.map((_, i) => {
		const vals = body.map((r) => (r[i] || "").trim()).filter(Boolean);
		return vals.length > 0 && vals.every((v) => NUMBER_CELL_RE.test(v));
	});
	const align = (i) => (numeric[i] ? "right" : aligns[i] || "left");
	// A cell holding one unbroken token (a number, date, document id, one-word header) never
	// wraps: a hyphen or comma is a legal break point, which cut "14-10-/2026" and "2,36,0/00".
	const nw = (c) => (/\s/.test(c.trim()) ? "" : ' class="jv-md-nw"');
	let h = '<div class="jv-md-tablewrap"><table class="jv-md-table"><thead><tr>';
	head.forEach((c, i) => (h += `<th${nw(c)} style="text-align:${align(i)}">${inline(c)}</th>`));
	h += "</tr></thead><tbody>";
	body.forEach((r) => {
		h += "<tr>";
		r.forEach((c, i) => {
			const st = statusClass(c);
			const inner = inline(c);
			h += `<td${nw(c)} style="text-align:${align(i)}">${
				st ? `<span${st}>${inner}</span>` : inner
			}</td>`;
		});
		h += "</tr>";
	});
	return h + "</tbody></table></div>";
}

// Build (possibly nested) list HTML from a run of list-item lines, nesting by
// leading-space indent. A deeper indent nests inside the current item; a mixed
// bullet/number type at the same indent starts a fresh sibling list.
// Keep this grammar deliberately narrower than `\s`: Markdown list markers use
// ASCII spaces or tabs after the marker. In particular, accepting a marker with
// a broader detector than the item parser can leave `renderMarkdown()` at the
// same line forever.
const LIST_ITEM_RE = /^([ \t]*)([-*]|\d+\.)([ \t]+)(.*)/;

function indentColumns(prefix) {
	let columns = 0;
	for (const char of prefix) columns += char === "\t" ? 4 - (columns % 4) : 1;
	return columns;
}

function stripLeadingColumns(line, columns) {
	let index = 0;
	let stripped = 0;
	while (index < line.length && stripped < columns) {
		if (line[index] === " ") {
			index++;
			stripped++;
			continue;
		}
		if (line[index] !== "\t") break;
		const tabWidth = 4 - (stripped % 4);
		index++;
		stripped += tabWidth;
		if (stripped > columns) return " ".repeat(stripped - columns) + line.slice(index);
	}
	return line.slice(index);
}

function startsListBlockBoundary(lines, index) {
	const line = lines[index];
	return (
		/^\s*(#{1,4})\s+/.test(line) ||
		/^\s*>\s?/.test(line) ||
		/^ {0,3}([-*_])[ \t]*(?:\1[ \t]*){2,}$/.test(line) ||
		(/\|/.test(line) &&
			index + 1 < lines.length &&
			/^\s*\|?[\s:-]+\|[\s:|-]*$/.test(lines[index + 1]))
	);
}

function renderListBlock(items, opts) {
	let html = "";
	const stack = []; // [{ indent, tag }], innermost last
	for (const it of items) {
		if (it.continuation) {
			let closedList = false;
			while (stack.length && it.indent < stack[stack.length - 1].contentIndent) {
				html += `</li></${stack.pop().tag}>`;
				closedList = true;
			}
			if (it.block) html += renderMarkdown(it.block, opts);
			else
				html +=
					(closedList ? "" : it.gap ? "<br><br>" : it.hardBreak ? "<br>" : " ") +
					inline(it.text);
			continue;
		}
		while (stack.length && it.indent < stack[stack.length - 1].indent) {
			html += `</li></${stack.pop().tag}>`;
		}
		const top = stack[stack.length - 1];
		if (top && it.indent === top.indent) {
			if (top.tag !== it.tag) {
				html += `</li></${stack.pop().tag}>`;
				html += `<${it.tag} class="jv-md-list"><li>`;
				stack.push({ indent: it.indent, tag: it.tag, contentIndent: it.contentIndent });
			} else {
				html += "</li><li>";
				top.contentIndent = it.contentIndent;
			}
		} else {
			html += `<${it.tag} class="jv-md-list"><li>`;
			stack.push({ indent: it.indent, tag: it.tag, contentIndent: it.contentIndent });
		}
		html += inline(it.text);
	}
	while (stack.length) html += `</li></${stack.pop().tag}>`;
	return html;
}

// Native disclosure blocks (<details>/<summary>) are allowed only as whole lines, never
// inside running text: a block tag inside <p> is invalid and browsers repair it into
// empty paragraphs. Attribute-free only; anything else stays escaped by inline().
const DETAILS_OPEN = /^<details\s*>$/i;
const DETAILS_CLOSE = /^<\/details\s*>$/i;
const SUMMARY_LINE = /^<summary\s*>(.*?)<\/summary\s*>(.*)$/i;
const DETAILS_SUMMARY_LINE = /^<details\s*>\s*(<summary\s*>.*)$/i;

// ``opts.copyCode``: give every fenced code block (not a mermaid diagram) a copy
// button. Off by default, so a view that does not handle its click shows none.
// ``opts.recordNames`` (chat only): inline code that is a bare record or party
// name loses its code chip (see isNameText); the chat view links the known ones.
export function renderMarkdown(src, opts = {}) {
	const prev = nameMode;
	const prevRich = richMode;
	nameMode = !!opts.recordNames;
	richMode = !!opts.copyCode;
	try {
		return renderMarkdownBody(src, opts);
	} finally {
		nameMode = prev;
		richMode = prevRich;
	}
}
function renderMarkdownBody(src, opts) {
	if (!src) return "";
	const lines = String(src).replace(/\r\n/g, "\n").split("\n");
	const out = [];
	let i = 0;
	let para = [];
	const flushPara = () => {
		if (para.length) {
			out.push(`<p class="jv-md-p">${inline(para.join(" "))}</p>`);
			para = [];
		}
	};
	let openDetails = 0;
	// The summary must be the first child of its <details>.
	const summaryAllowed = () => out[out.length - 1] === "<details>";
	// <summary>text</summary>rest: summary now, any trailing text starts a paragraph.
	const pushSummary = (m) => {
		out.push(`${out.pop()}<summary>${inline(m[1])}</summary>`);
		let rest = m[2].trim();
		// A complete one-line block: <details><summary>S</summary>body</details>.
		const closed = /<\/details\s*>$/i.test(rest);
		if (closed) rest = rest.replace(/<\/details\s*>$/i, "").trim();
		if (rest) para.push(rest);
		if (closed) {
			flushPara();
			out.push("</details>");
			openDetails--;
		}
	};
	while (i < lines.length) {
		const line = lines[i];
		const tagLine = line.trim();
		const open = tagLine.match(DETAILS_SUMMARY_LINE);
		const summary = tagLine.match(SUMMARY_LINE);
		if (DETAILS_OPEN.test(tagLine) || (open && SUMMARY_LINE.test(open[1]))) {
			flushPara();
			out.push("<details>");
			openDetails++;
			if (open) pushSummary(open[1].match(SUMMARY_LINE));
			i++;
			continue;
		}
		if (summary && summaryAllowed() && para.length === 0) {
			pushSummary(summary);
			i++;
			continue;
		}
		if (DETAILS_CLOSE.test(tagLine) && openDetails > 0) {
			flushPara();
			out.push("</details>");
			openDetails--;
			i++;
			continue;
		}
		// fenced code block: ``` or ```lang or ```lang path - mermaid renders as a
		// diagram, everything else as a styled code block.
		const fence = parseFence(line);
		if (fence) {
			flushPara();
			const { lang, path } = fence;
			const body = [];
			i++;
			while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) body.push(lines[i++]);
			// No closing fence: the reply is still streaming, or was cut off.
			const open = i >= lines.length;
			i++; // consume closing fence
			const code = body.join("\n");
			if (lang === "mermaid") {
				out.push(`<div class="jv-mermaid">${esc(code)}</div>`);
			} else if (opts.copyCode) {
				out.push(codeBlockHtml({ code, lang, path, open }));
			} else {
				out.push(`<pre class="jv-md-pre"><code>${esc(code)}</code></pre>`);
			}
			continue;
		}
		// table: a header row followed by a |---| separator
		if (
			/\|/.test(line) &&
			i + 1 < lines.length &&
			/^\s*\|?[\s:-]+\|[\s:|-]*$/.test(lines[i + 1])
		) {
			flushPara();
			const tbl = [line, lines[i + 1]];
			i += 2;
			while (i < lines.length && /\|/.test(lines[i]) && lines[i].trim())
				tbl.push(lines[i++]);
			out.push(renderTable(tbl));
			continue;
		}
		// ATX headings (#-####): wiki page bodies lead with them, and a
		// knowledge base that shows raw hashes reads as broken.
		const heading = line.match(/^\s*(#{1,4})\s+(.*)/);
		if (heading) {
			flushPara();
			const level = Math.min(heading[1].length + 2, 6);
			out.push(`<h${level} class="jv-md-h">${inline(heading[2])}</h${level}>`);
			i++;
			continue;
		}
		// blockquote: one or more consecutive `>` lines.
		if (/^\s*>\s?/.test(line)) {
			flushPara();
			const q = [];
			while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
				q.push(lines[i].replace(/^\s*>\s?/, ""));
				i++;
			}
			out.push(`<blockquote class="jv-md-quote">${inline(q.join(" "))}</blockquote>`);
			continue;
		}
		// thematic break: a line of 3+ of the same -, * or _ (spaces allowed
		// between). The standard Markdown section divider - release notes and
		// agent replies use it, and without this branch it fell through to a
		// paragraph and rendered as literal "---". Checked BEFORE the list branch
		// so a spaced "- - -" reads as a rule, not a "- " item whose text is "- -".
		if (/^ {0,3}([-*_])[ \t]*(?:\1[ \t]*){2,}$/.test(line)) {
			flushPara();
			out.push('<hr class="jv-md-hr">');
			i++;
			continue;
		}
		// bullet / numbered lists, indent-nested.
		if (LIST_ITEM_RE.test(line)) {
			flushPara();
			const items = [];
			const ancestors = [];
			let gap = false;
			while (i < lines.length) {
				if (startsListBlockBoundary(lines, i)) break;
				const m = lines[i].match(LIST_ITEM_RE);
				if (m) {
					const item = {
						indent: indentColumns(m[1]),
						contentIndent: indentColumns(m[1] + m[2] + m[3]),
						tag: /\d/.test(m[2]) ? "ol" : "ul",
						text: m[4],
					};
					while (ancestors.length && ancestors.at(-1).indent >= item.indent)
						ancestors.pop();
					ancestors.push(item);
					items.push(item);
					gap = false;
					i++;
					continue;
				}
				const indent = indentColumns(lines[i].match(/^[ \t]*/)[0]);
				if (lines[i].trim() && ancestors.some((a) => indent >= a.contentIndent)) {
					while (ancestors.length && indent < ancestors.at(-1).contentIndent)
						ancestors.pop();
					if (parseFence(lines[i])) {
						const start = i++;
						while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) i++;
						if (i < lines.length) i++;
						items.push({
							continuation: true,
							indent,
							block: lines
								.slice(start, i)
								.map((blockLine) => stripLeadingColumns(blockLine, indent))
								.join("\n"),
						});
						gap = false;
						continue;
					}
					items.push({
						continuation: true,
						indent,
						text: lines[i].trim(),
						gap,
						hardBreak: / {2,}$/.test(lines[i - 1] || ""),
					});
					gap = false;
					i++;
					continue;
				}
				// A blank line inside a list (a "loose" list, common in agent
				// output) does NOT end it: keep the same list only if another
				// list item follows. A real paragraph after the blank ends it,
				// so "1. a\n\n2. b" is ONE <ol> (1, 2), not two that both show 1.
				if (!lines[i].trim()) {
					let j = i + 1;
					while (j < lines.length && !lines[j].trim()) j++;
					if (
						j < lines.length &&
						(LIST_ITEM_RE.test(lines[j]) ||
							(ancestors.some(
								(a) =>
									indentColumns(lines[j].match(/^[ \t]*/)[0]) >= a.contentIndent
							) &&
								!startsListBlockBoundary(lines, j)))
					) {
						gap = true;
						i = j;
						continue;
					}
				}
				break;
			}
			if (!items.length) {
				para.push(line.trim());
				i++;
				continue;
			}
			out.push(renderListBlock(items, opts));
			continue;
		}
		if (!line.trim()) {
			flushPara();
			i++;
			continue;
		}
		para.push(line.trim());
		i++;
	}
	flushPara();
	// An unterminated disclosure (cut-off reply) still closes, keeping the HTML valid.
	while (openDetails-- > 0) out.push("</details>");
	return out.join("\n");
}
