// A small syntax highlighter for code blocks in chat. No dependency: it finds
// keywords, strings, comments and the name after def/function/class, and
// nothing else. Output is HTML made only of escaped text and
// <span class="jv-tk-kw|str|com|fn"> wrappers, so it is safe to put in v-html.

export function escapeHtml(s) {
	return String(s).replace(
		/[&<>"']/g,
		(c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
	);
}

const words = (s) => new Set(s.split(/\s+/).filter(Boolean));

const PY_KW = words(
	"and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield None True False self"
);
const JS_KW = words(
	"async await break case catch class const continue debugger default delete do else export extends finally for from function if import in instanceof let new null of return static super switch this throw try typeof undefined var void while with yield true false interface type enum implements readonly public private protected as"
);
const SH_KW = words(
	"if then else elif fi for while until do done case esac function in select time return exit export local readonly echo cd set unset source alias"
);
const SQL_KW = words(
	"select from where and or not in is null as join left right inner outer full cross on group by order having limit offset insert into values update set delete create table alter drop index view primary key foreign references distinct union all case when then else end like between exists asc desc count sum avg min max with default unique"
);
const YAML_KW = words("true false null yes no on off");
const JSON_KW = words("true false null");
const CSS_KW = words("important");

const LANGS = {
	python: {
		kw: PY_KW,
		fnAfter: words("def class"),
		line: ["#"],
		strings: ['"""', "'''", '"', "'"],
		multi: ['"""', "'''"],
	},
	javascript: {
		kw: JS_KW,
		fnAfter: words("function class"),
		line: ["//"],
		block: ["/*", "*/"],
		strings: ["`", '"', "'"],
		multi: ["`"],
	},
	json: { kw: JSON_KW, fnAfter: new Set(), line: [], strings: ['"'], multi: [] },
	bash: {
		kw: SH_KW,
		fnAfter: words("function"),
		line: ["#"],
		lineAfterSpace: true,
		strings: ['"', "'"],
		multi: ['"', "'"],
	},
	sql: {
		kw: SQL_KW,
		fnAfter: new Set(),
		line: ["--"],
		block: ["/*", "*/"],
		strings: ["'", '"'],
		multi: ["'"],
		ci: true,
	},
	yaml: {
		kw: YAML_KW,
		fnAfter: new Set(),
		line: ["#"],
		lineAfterSpace: true,
		strings: ['"', "'"],
		multi: [],
	},
	css: {
		kw: CSS_KW,
		fnAfter: new Set(),
		line: [],
		block: ["/*", "*/"],
		strings: ['"', "'"],
		multi: [],
		atRules: true,
	},
	html: {
		kw: new Set(),
		fnAfter: new Set(),
		line: [],
		block: ["<!--", "-->"],
		strings: ['"', "'"],
		multi: [],
		markup: true,
	},
};

const ALIASES = {
	py: "python",
	python: "python",
	python3: "python",
	js: "javascript",
	jsx: "javascript",
	mjs: "javascript",
	cjs: "javascript",
	javascript: "javascript",
	ts: "javascript",
	tsx: "javascript",
	typescript: "javascript",
	json: "json",
	jsonc: "json",
	bash: "bash",
	sh: "bash",
	shell: "bash",
	zsh: "bash",
	console: "bash",
	sql: "sql",
	yaml: "yaml",
	yml: "yaml",
	html: "html",
	htm: "html",
	xml: "html",
	vue: "html",
	svg: "html",
	css: "css",
	scss: "css",
};

/** The highlighter's language for a fence tag or file extension, or "". */
export function normalizeLang(lang) {
	return ALIASES[String(lang || "").toLowerCase()] || "";
}

/** The language tag implied by a file name ("app/x.py" -> "python"), or "". */
export function langFromPath(path) {
	const m = /\.([A-Za-z0-9]+)$/.exec(String(path || ""));
	return m ? normalizeLang(m[1]) : "";
}

const IDENT_START = /[A-Za-z_$]/;
const IDENT = /[\w$]/;

// Walks the whole text once, so a triple-quoted string or a /* */ comment that
// spans lines stays one token. Returns [{ type, text }] ("" type = plain).
function tokenize(code, cfg) {
	const tokens = [];
	let plain = "";
	const flush = () => {
		if (plain) tokens.push({ type: "", text: plain });
		plain = "";
	};
	const push = (type, text) => {
		flush();
		tokens.push({ type, text });
	};
	const n = code.length;
	let i = 0;
	let pendingFn = false;
	let inTag = false;
	while (i < n) {
		const c = code[i];
		// block comment
		if (cfg.block && code.startsWith(cfg.block[0], i)) {
			const end = code.indexOf(cfg.block[1], i + cfg.block[0].length);
			const stop = end === -1 ? n : end + cfg.block[1].length;
			push("com", code.slice(i, stop));
			i = stop;
			pendingFn = false;
			continue;
		}
		// line comment
		const lc = cfg.line.find((m) => code.startsWith(m, i));
		if (lc && (!cfg.lineAfterSpace || i === 0 || /\s/.test(code[i - 1]))) {
			let stop = code.indexOf("\n", i);
			if (stop === -1) stop = n;
			push("com", code.slice(i, stop));
			i = stop;
			pendingFn = false;
			continue;
		}
		// markup: only quoted text inside a tag counts as a string
		if (cfg.markup) {
			if (c === "<" && /[A-Za-z/!]/.test(code[i + 1] || "")) {
				const m = /^<\/?[A-Za-z][\w:-]*/.exec(code.slice(i));
				if (m) {
					push("kw", m[0]);
					i += m[0].length;
					inTag = true;
					continue;
				}
			}
			if (inTag && c === ">") {
				inTag = false;
			}
			if (!inTag || (c !== '"' && c !== "'")) {
				plain += c;
				i++;
				continue;
			}
		}
		// string
		const q = cfg.strings.find((s) => code.startsWith(s, i));
		if (q) {
			const multi = cfg.multi.includes(q);
			let j = i + q.length;
			while (j < n) {
				if (code[j] === "\\") {
					j += 2;
					continue;
				}
				if (code.startsWith(q, j)) {
					j += q.length;
					break;
				}
				if (!multi && code[j] === "\n") break;
				j++;
			}
			const stop = Math.min(j, n);
			push("str", code.slice(i, stop));
			i = stop;
			pendingFn = false;
			continue;
		}
		// CSS at-rule
		if (cfg.atRules && c === "@" && /[A-Za-z]/.test(code[i + 1] || "")) {
			let j = i + 1;
			while (j < n && /[\w-]/.test(code[j])) j++;
			push("kw", code.slice(i, j));
			i = j;
			continue;
		}
		// word
		if (IDENT_START.test(c)) {
			let j = i + 1;
			while (j < n && IDENT.test(code[j])) j++;
			const word = code.slice(i, j);
			const key = cfg.ci ? word.toLowerCase() : word;
			if (pendingFn) {
				push("fn", word);
				pendingFn = false;
			} else if (cfg.kw.has(key)) {
				push("kw", word);
				pendingFn = cfg.fnAfter.has(key);
			} else {
				plain += word;
			}
			i = j;
			continue;
		}
		// a number or other char: plain. Whitespace keeps a pending def/class name alive.
		if (!/\s/.test(c)) pendingFn = false;
		if (/\d/.test(c)) {
			// swallow digits with their letters so "x1" / "0x1f" never read as words
			let j = i + 1;
			while (j < n && /[\w.]/.test(code[j])) j++;
			plain += code.slice(i, j);
			i = j;
			continue;
		}
		plain += c;
		i++;
	}
	flush();
	return tokens;
}

/**
 * Highlight `code` as `lang`. Returns one HTML string per line (split on "\n"),
 * so a block can wrap each line. An unknown language gives escaped plain text.
 */
export function highlightLines(code, lang) {
	const text = String(code ?? "");
	const cfg = LANGS[normalizeLang(lang)];
	if (!cfg) return text.split("\n").map(escapeHtml);
	const lines = [""];
	for (const tok of tokenize(text, cfg)) {
		const parts = tok.text.split("\n");
		parts.forEach((part, idx) => {
			if (idx > 0) lines.push("");
			if (!part) return;
			const safe = escapeHtml(part);
			lines[lines.length - 1] += tok.type
				? `<span class="jv-tk-${tok.type}">${safe}</span>`
				: safe;
		});
	}
	return lines;
}
