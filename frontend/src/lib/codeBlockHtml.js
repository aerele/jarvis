// HTML for one fenced code block in chat (markdown.js, opts.copyCode): a header
// (file path or language, Wrap, Copy) over a body of line spans. Three bodies:
// code (line numbers + highlighting), diff (old/new numbers, +/- tints) and
// terminal ("$ " prompt left out of Copy). The page script (Message.vue) adds
// the interactive state: wrap, collapse, the overflow fade. Everything here is
// escaped text, so the result is safe for v-html.
import { escapeHtml as esc, highlightLines, langFromPath } from "./codeHighlight.js";

const COLLAPSE_OVER = 24; // more lines than this collapse...
const COLLAPSE_SHOW = 15; // ...to this many (15 x 1.618 = 24)
const LONG_LINE = 88; // a line longer than this earns the Wrap button

const FENCE_OPEN_RE = /^\s*```\s*([\w-]*)(?:\s+(\S.*?))?\s*$/;
const TERM_LANGS = new Set(["console", "shell-session", "terminal"]);
const DIFF_LANGS = new Set(["diff", "patch"]);

/**
 * An opening fence line: "```", "```lang", "```lang path" or ```lang title="path".
 * Returns { lang, path } or null when the line is not a fence opener.
 */
export function parseFence(line) {
	const m = FENCE_OPEN_RE.exec(line);
	if (!m) return null;
	let path = "";
	if (m[2]) {
		// "```js code```" is inline code, not a fence
		if (m[2].includes("`")) return null;
		const title = /^title=(["'])([^"'`]+)\1$/.exec(m[2]);
		if (title) path = title[2].trim();
		else if (/^[\w./@~+-]+$/.test(m[2])) path = m[2];
		else return null;
	}
	return { lang: (m[1] || "").toLowerCase(), path };
}

const svg = (inner, size = 14) =>
	`<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${inner}</svg>`;
const ICON = {
	copy: svg(
		'<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15V5a2 2 0 0 1 2-2h10"/>'
	),
	wrap: svg(
		'<path d="M3 6h18M3 12h15a3 3 0 0 1 0 6h-4"/><path d="m16 16-2 2 2 2"/><path d="M3 18h7"/>'
	),
	file: svg(
		'<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/>'
	),
	term: svg('<path d="m5 8 4 4-4 4"/><path d="M12 17h7"/>'),
	chev: svg('<path d="m6 9 6 6 6-6"/>'),
};

function copyButton(open) {
	return `<button type="button" class="jv-code-copy" title="Copy" aria-label="Copy code"${
		open ? ' aria-disabled="true"' : ""
	}>${ICON.copy}<span class="jv-code-copy-label">Copy</span></button>`;
}

function pathLabel(path) {
	const cut = path.lastIndexOf("/") + 1;
	const dir = path.slice(0, cut);
	return (
		`<span class="jv-code-path" title="${esc(path)}">${ICON.file}<span class="jv-code-name">` +
		(dir ? `<span class="jv-code-dir">${esc(dir)}</span>` : "") +
		`<span class="jv-code-file">${esc(path.slice(cut))}</span></span></span>`
	);
}

// The file a unified diff is about: the +++ line, minus the "b/" prefix.
function diffPath(lines) {
	for (const l of lines) {
		const m = /^\+\+\+ (\S+)/.exec(l);
		if (m && m[1] !== "/dev/null") return m[1].replace(/^[ab]\//, "");
		if (/^@@/.test(l)) break;
	}
	return "";
}

const nl = (i, last) => (i < last ? "\n" : "");

function codeRows(lines, hlLang, open, numbered) {
	const html = highlightLines(lines.join("\n"), hlLang);
	const last = lines.length - 1;
	return lines
		.map((_, i) => {
			const n = numbered ? ` data-n="${i + 1}"` : "";
			const caret = open && i === last ? '<span class="jv-code-caret"></span>' : "";
			return `<span class="jv-l"${n}>${html[i] || ""}${caret}${nl(i, last)}</span>`;
		})
		.join("");
}

function terminalRows(lines, open) {
	const last = lines.length - 1;
	return lines
		.map((line, i) => {
			const prompt = line.startsWith("$ ");
			const caret = open && i === last ? '<span class="jv-code-caret"></span>' : "";
			return (
				`<span class="jv-l">` +
				(prompt ? '<span class="jv-tp">$ </span>' : "") +
				`${esc(prompt ? line.slice(2) : line)}${caret}${nl(i, last)}</span>`
			);
		})
		.join("");
}

const HUNK_RE = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;
const DIFF_META_RE =
	/^(diff |index |--- |\+\+\+ |new file|deleted file|old mode|new mode|similarity|rename |copy |Binary )/;

function diffRows(lines, hlLang, open) {
	let oldN = null;
	let newN = null;
	let inHunk = false;
	const last = lines.length - 1;
	return lines
		.map((line, i) => {
			const end = nl(i, last);
			const caret = open && i === last ? '<span class="jv-code-caret"></span>' : "";
			const hunk = HUNK_RE.exec(line);
			if (hunk) {
				inHunk = true;
				oldN = Number(hunk[1]);
				newN = Number(hunk[2]);
				return `<span class="jv-l jv-df-hunk">${esc(line)}${caret}${end}</span>`;
			}
			if (!inHunk && DIFF_META_RE.test(line)) {
				return `<span class="jv-l jv-df-meta">${esc(line)}${caret}${end}</span>`;
			}
			if (line.startsWith("\\")) {
				return `<span class="jv-l jv-df-note">${esc(line)}${caret}${end}</span>`;
			}
			const sign = line[0] === "+" || line[0] === "-" ? line[0] : " ";
			const text = line.slice(line[0] === "+" || line[0] === "-" || line[0] === " " ? 1 : 0);
			const a = sign !== "+" && oldN !== null ? oldN : "";
			const b = sign !== "-" && newN !== null ? newN : "";
			if (oldN !== null && sign !== "+") oldN++;
			if (newN !== null && sign !== "-") newN++;
			const tone = sign === "+" ? " jv-df-add" : sign === "-" ? " jv-df-del" : "";
			const code = highlightLines(text, hlLang)[0] || "";
			return (
				`<span class="jv-l${tone}"><i class="jv-dn" data-n="${a}"></i><i class="jv-dn" data-n="${b}"></i>` +
				`<span class="jv-ds">${
					sign === " " ? " " : sign
				}</span>${code}${caret}${end}</span>`
			);
		})
		.join("");
}

/** The whole block. `open` = the fence has no closing line yet (still streaming). */
export function codeBlockHtml({ code, lang, path, open }) {
	const lines = String(code).split("\n");
	const kind = DIFF_LANGS.has(lang) ? "diff" : TERM_LANGS.has(lang) ? "term" : "code";
	const shownPath = path || (kind === "diff" ? diffPath(lines) : "");
	const hlLang =
		kind === "term"
			? ""
			: kind === "diff"
			? langFromPath(shownPath)
			: lang || langFromPath(shownPath);
	const numbered = kind === "code" && lines.length > 1;
	const collapse =
		kind !== "diff" && lines.length > COLLAPSE_OVER ? (kind === "term" ? "tail" : "head") : "";
	const tag = kind === "term" ? "" : lang || langFromPath(shownPath);
	const tagHtml = tag ? `<span class="jv-code-lang">${esc(tag)}</span>` : "";
	const wrapBtn =
		kind !== "diff" && lines.some((l) => l.length > LONG_LINE)
			? `<button type="button" class="jv-code-wrap" title="Wrap lines" aria-label="Wrap lines" aria-pressed="false">${ICON.wrap}</button>`
			: "";

	let left = "";
	let right = "";
	if (kind === "term") {
		left = `<span class="jv-code-term">${ICON.term}<span>Terminal</span></span>`;
	} else if (shownPath) {
		left = pathLabel(shownPath);
		right = tagHtml;
	} else {
		left = tagHtml;
	}
	const head =
		`<div class="jv-code-head"><div class="jv-code-left">${left}</div>` +
		`<div class="jv-code-right">${right}${wrapBtn}${copyButton(open)}</div></div>`;

	const rows =
		kind === "diff"
			? diffRows(lines, hlLang, open)
			: kind === "term"
			? terminalRows(lines, open)
			: codeRows(lines, hlLang, open, numbered);
	const body =
		`<div class="jv-code-body"><pre class="jv-md-pre"><code>${rows}</code></pre>` +
		`<span class="jv-code-fadex" aria-hidden="true"></span><span class="jv-code-fadey" aria-hidden="true"></span></div>`;
	const more = collapse
		? `<div class="jv-code-morebar" hidden><button type="button" class="jv-code-more" aria-expanded="false">${ICON.chev}<span class="jv-code-more-label">Show all ${lines.length} lines</span></button></div>`
		: "";

	const attrs =
		` data-kind="${kind}" data-lines="${lines.length}"` +
		(numbered ? ' data-numbered="1"' : "") +
		(open ? ' data-open="1"' : "") +
		(collapse ? ` data-collapse="${collapse}" data-show="${COLLAPSE_SHOW}"` : "");
	return `<div class="jv-md-codeblock jv-code"${attrs}>${head}${
		collapse === "tail" ? more : ""
	}${body}${collapse === "head" ? more : ""}</div>`;
}
