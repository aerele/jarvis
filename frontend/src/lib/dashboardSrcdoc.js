// dashboardSrcdoc - pure string assembly of the sandboxed dashboard iframe's
// srcdoc (DOM-free so `node --test` covers it). The AI's HTML (full document
// or fragment) gets a head block injected IN ORDER:
//   1. the CSP meta (FIRST head child - it must precede every script),
//   2. <meta charset="utf-8"> (only when we wrap a fragment in our skeleton),
//   3. the echarts source inline (optional - caller dynamic-imports the 1MB
//      min build as ?raw and passes the string, keeping this util sync/pure),
//   4. the bridge runtime inline - BEFORE any user markup, so window.jarvis
//      exists by the time user scripts run.
// The srcdoc iframe is sandbox="allow-scripts" with NO allow-same-origin; the
// CSP blocks all network egress (connect-src 'none', script/style inline-only)
// so a malicious dashboard can neither phone home nor load remote code.
//
// Sources contract (single source of truth): the HTML declares its data needs
// in a <script type="application/json" id="jarvis-sources"> block; the runtime
// parses it at boot to resolve jarvis.data("<name>") → {tool, spec}, and the
// parent parses the SAME block (parseSourcesBlock below) for the save-dialog
// preview + save payload.

export const CSP_META =
	"<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'\">";

// ── the bridge runtime (inline JS, stringified into the srcdoc) ───────────────
// window.jarvis API for dashboard HTML:
//   jarvis.data(name)        → Promise; `query`/`get_list` sources resolve with
//                              the rows array; `run_report` sources resolve
//                              with the rows array too, which also carries
//                              non-enumerable `.rows` (itself) and `.columns`,
//                              so `.filter/.map` and `const {rows, columns} =
//                              await jarvis.data(n)` both work. Either shape also
//                              carries non-enumerable `.complete` (true: every
//                              row is here; false: cut at the limit); undefined
//                              when the server did not say. A page that never reads
//                              `.complete` of a cut source gets one runtime-drawn
//                              "Partial data" note (see partialNote). Rejections carry .code
//                              ("PermissionError"|"NotFound"|"Timeout"
//                              |"FilterRequired"|...).
//   jarvis.filters()         → a fresh copy of the applied filter values,
//                              {fieldname: {value, label}}; synchronous at boot,
//                              {} for a dashboard that declares no filters. A
//                              filter change remounts the frame, so there is no
//                              change event. Values may come from the URL: treat
//                              them as untrusted text (textContent, never innerHTML).
//   jarvis.ready()           → tells the parent boot finished (auto-posted on
//                              DOMContentLoaded too).
//   jarvis.renderError(el,e) → quiet inline per-widget error block.
// Frames OUT: {jarvis:1, v:1, type:"data"|"ready"|"height"|"export:progress"
//   |"export:result"|"link", ...}  ("link" = {href}: a clicked <a href>, which
//   the sandbox cannot navigate itself; the parent decides whether to open it)
// Frames IN (validated e.source === window.parent && d.jarvis === 1):
//   {type:"data:result", id, ok, rows|error, complete?} · {type:"theme", dark} ·
//   {type:"export", id, format:"png"|"slides", lib, pixelRatio}
// Make the active theme's palette ECharts' default: a config that sets no `color`
// would otherwise get ECharts' built-in colours. A non-empty explicit theme arg still wins.
export const ECHARTS_THEME_JS = `(function (w) {
	var t = w.JARVIS_THEME, e = w.echarts;
	if (!t || !t.palette || !e || !e.init || !e.registerTheme) return;
	var name = "jarvis-" + (t.name || "theme");
	e.registerTheme(name, { color: t.palette });
	var init = e.init;
	e.init = function (el, theme) {
		var a = Array.prototype.slice.call(arguments);
		if (theme == null || theme === "" || theme === false) a[1] = name;
		return init.apply(e, a);
	};
})(window);`;

export const RUNTIME_JS = `(function () {
	"use strict";
	${ECHARTS_THEME_JS}
	var sources = Object.create(null); // name -> {tool, spec}
	// Applied filter values, written by the parent before this script. Taken
	// into the closure and removed from window so page code cannot rewrite them.
	var filterValues = window.JARVIS_FILTER_VALUES || {};
	try {
		delete window.JARVIS_FILTER_VALUES;
	} catch (e) {
		/* a non-configurable global stays; the closure copy is the one served */
	}
	var pending = {}; // data request id -> {resolve, reject, timer}
	var seq = 0;
	var exportLibInjected = false;

	function post(msg) {
		msg.jarvis = 1;
		msg.v = 1;
		window.parent.postMessage(msg, "*");
	}

	// Page script errors never reach the parent on their own (the frame is
	// sandboxed, so the console is the only trace). Report the first one per
	// load. Runs before author scripts, which come after this runtime.
	var pageErrorSent = false;
	function reportPageError(m) {
		if (pageErrorSent) return;
		pageErrorSent = true;
		post({ type: "page-error", message: String(m || "The page failed and gave no reason").slice(0, 300) });
	}
	window.addEventListener("error", function (e) {
		reportPageError(e.message || (e.error && e.error.message));
	});
	window.addEventListener("unhandledrejection", function (e) {
		var r = e.reason;
		reportPageError((r && r.message) || r);
	});

	function parseSources() {
		var el = document.getElementById("jarvis-sources");
		if (!el) return;
		try {
			var parsed = JSON.parse(el.textContent || "{}");
			var list = (parsed && parsed.sources) || [];
			for (var i = 0; i < list.length; i++) {
				// LLM-authored blocks drift toward the tool-call surface; fold the
				// common dialects into the canonical {source_name, tool, spec} shape
				// (the backend save parser normalizes identically).
				var s = list[i];
				if (!s) continue;
				var name = s.source_name || s.id || s.name;
				if (!name) continue;
				var tool = String(s.tool || "").replace(/^jarvis__/, "");
				var spec = s.spec;
				if (spec == null && s.args && typeof s.args === "object") {
					spec = s.args.spec && typeof s.args.spec === "object" ? s.args.spec : s.args;
				}
				// double-wrap drift ({"spec":{"spec":{...}}}): unwrap lone spec keys
				while (
					spec && typeof spec === "object" && !Array.isArray(spec) &&
					Object.keys(spec).length === 1 && spec.spec && typeof spec.spec === "object"
				) {
					spec = spec.spec;
				}
				sources[name] = { tool: tool, spec: spec };
			}
		} catch (e) {
			/* malformed block: jarvis.data() rejects per-name with NotFound */
		}
	}

	// Dashboard widget scripts run inline DURING document parsing - often
	// before the #jarvis-sources block (or the rest of the DOM) exists. Defer
	// every lookup until the document is fully parsed, then re-parse lazily,
	// so widget/block ordering never matters.
	function whenParsed(fn) {
		if (document.readyState === "loading") {
			document.addEventListener("DOMContentLoaded", fn);
		} else {
			fn();
		}
	}

	window.jarvis = {
		data: function (name) {
			return new Promise(function (resolve, reject) {
				whenParsed(function () {
					var src = sources[name];
					if (!src) {
						parseSources();
						src = sources[name];
					}
					if (!src) {
						var known = Object.keys(sources).join(", ") || "none declared";
						var e = new Error('Unknown source "' + name + '" (declared: ' + known + ")");
						e.code = "NotFound";
						return reject(e);
					}
					var id = "d" + ++seq;
					var timer = setTimeout(function () {
						delete pending[id];
						var e = new Error("Timed out loading data");
						e.code = "Timeout";
						reject(e);
					}, 30000);
					pending[id] = { resolve: resolve, reject: reject, timer: timer, name: name };
					post({ type: "data", id: id, name: name, tool: src.tool, spec: src.spec });
				});
			});
		},
		filters: function () {
			return JSON.parse(JSON.stringify(filterValues));
		},
		ready: function () {
			post({ type: "ready" });
		},
		renderError: function (el, err) {
			if (!el) return;
			// FilterRequired carries a server-composed, safe-to-show message
			// ("Pick a value for <label> to load this data.") - every other
			// non-permission code stays generic so internal error text never
			// reaches a viewer.
			var msg;
			if (err && err.code === "PermissionError") {
				msg = "No permission to view this data";
			} else if (err && err.code === "FilterRequired") {
				msg = err.message || "Pick a value to load this data.";
			} else {
				msg = "Couldn't load this data";
			}
			el.innerHTML = "";
			var d = document.createElement("div");
			d.textContent = msg;
			d.style.cssText =
				"font-family:system-ui,sans-serif;font-size:13px;opacity:.55;padding:12px;text-align:center;";
			el.appendChild(d);
		},
	};

	function captureOne(el, pixelRatio) {
		return window.htmlToImage
			.toPng(el, {
				pixelRatio: pixelRatio,
				skipFonts: true,
				backgroundColor: getComputedStyle(document.body).backgroundColor,
			})
			.then(function (dataUrl) {
				return {
					dataUrl: dataUrl,
					w: Math.round(el.offsetWidth * pixelRatio),
					h: Math.round(el.offsetHeight * pixelRatio),
					title: (el.dataset && el.dataset.title) || "",
				};
			});
	}

	function handleExport(d) {
		try {
			if (!exportLibInjected && d.lib) {
				var s = document.createElement("script");
				s.textContent = d.lib;
				document.head.appendChild(s);
				exportLibInjected = true;
			}
			if (!window.htmlToImage) throw new Error("capture library unavailable");
			var els =
				d.format === "slides"
					? Array.prototype.slice.call(document.querySelectorAll("section.slide"))
					: [];
			if (!els.length) els = [document.body];
			var pixelRatio = d.pixelRatio || 2;
			// Cap the total raster work so large dashboards finish (and don't emit a
			// huge PDF): drop to 1x past a browser canvas edge (~16384px a side) OR once
			// the combined content area is big - a 2x capture is 4x the pixels to
			// rasterize + encode, which is what pushed big dashboards past the timeout.
			var totalArea = 0;
			for (var i = 0; i < els.length; i++) {
				totalArea += els[i].offsetWidth * els[i].offsetHeight;
				var max = Math.max(els[i].offsetWidth, els[i].offsetHeight);
				if (max * pixelRatio > 16384) pixelRatio = 1;
			}
			if (totalArea > 3000000) pixelRatio = 1;
			// SEQUENTIAL captures: parallel toPng calls contend for layout/canvas.
			var images = [];
			var chain = Promise.resolve();
			els.forEach(function (el) {
				chain = chain.then(function () {
					return captureOne(el, pixelRatio).then(function (img) {
						images.push(img);
						// Heartbeat after each slide: lets the parent distinguish "slow but
						// progressing" from "stuck", so a big multi-slide dashboard is not
						// killed by a fixed total cap (see exportAs's per-progress watchdog).
						post({
							type: "export:progress",
							id: d.id,
							done: images.length,
							total: els.length,
						});
					});
				});
			});
			chain
				.then(function () {
					post({ type: "export:result", id: d.id, ok: true, images: images });
				})
				.catch(function (err) {
					post({
						type: "export:result",
						id: d.id,
						ok: false,
						error: { code: "CaptureFailed", message: String((err && err.message) || err) },
					});
				});
		} catch (err) {
			post({
				type: "export:result",
				id: d.id,
				ok: false,
				error: { code: "CaptureFailed", message: String((err && err.message) || err) },
			});
		}
	}

	// The sandbox has no allow-popups/allow-top-navigation, so an <a href> or
	// window.open can never open anything from in here. Hand the raw href to the
	// parent instead. In-page "#" anchors scroll here by hand: in a srcdoc frame
	// the default would resolve against the parent URL and navigate the frame.
	function postLink(href) {
		post({ type: "link", href: href });
	}
	window.open = function (url) {
		postLink(String(url == null ? "" : url));
		return null;
	};
	function scrollToFragment(href) {
		var id = href.slice(1);
		try {
			id = decodeURIComponent(id);
		} catch (err) {
			// keep the raw id
		}
		var target = null;
		if (id && id.toLowerCase() !== "top") {
			target = document.getElementById(id);
			if (!target) {
				var named = document.getElementsByName(id);
				for (var i = 0; i < named.length && !target; i++) {
					if (named[i].tagName === "A") target = named[i];
				}
			}
			if (!target) return;
		} else {
			target = document.documentElement;
		}
		if (target.scrollIntoView) target.scrollIntoView({ behavior: "smooth", block: "start" });
	}
	// The link under an event target, with its href (SVG links may use xlink:href).
	function linkOf(e) {
		var a = e.target && e.target.closest ? e.target.closest("a, area") : null;
		if (!a) return null;
		var href = a.getAttribute("href");
		if (href == null) href = a.getAttributeNS("http://www.w3.org/1999/xlink", "href");
		return href == null ? null : { href: href };
	}
	document.addEventListener(
		"click",
		function (e) {
			var link = linkOf(e);
			if (!link) return;
			e.preventDefault();
			if (link.href.charAt(0) === "#") scrollToFragment(link.href);
			else postLink(link.href);
		},
		true
	);
	// A middle-click would open the parent-relative URL in a new tab: do nothing.
	document.addEventListener(
		"auxclick",
		function (e) {
			if (linkOf(e)) e.preventDefault();
		},
		true
	);
	// A GET form would navigate the frame to the parent URL as well.
	document.addEventListener(
		"submit",
		function (e) {
			e.preventDefault();
		},
		true
	);

	// A run_report source arrives as {columns, rows}; hand it back as the rows
	// array (so .filter/.map work) that also answers to .rows and .columns.
	// complete comes from the message (clone drops array props); hidden like
	// the rest, and absent unless the server sent it. With onRead, complete is
	// a getter that reports each read; the value it returns is the same boolean.
	function asRows(r, complete, onRead) {
		var a = r;
		if (r && !Array.isArray(r) && Array.isArray(r.rows)) {
			a = r.rows;
			Object.defineProperty(a, "rows", { value: a });
			Object.defineProperty(a, "columns", { value: r.columns || [] });
		}
		if (Array.isArray(a) && typeof complete === "boolean") {
			if (onRead)
				Object.defineProperty(a, "complete", {
					get: function () {
						onRead();
						return complete;
					},
				});
			else Object.defineProperty(a, "complete", { value: complete });
		}
		return a;
	}

	// Runs fn and drops any fault: used only for the note's safety-net steps.
	function attempt(fn) {
		try {
			fn();
		} catch (ignored) {
			// the note is a safety net; a fault here must not reach the page
		}
	}

	// Reports the body height to the parent frame, which sizes the iframe from it.
	function postHeight() {
		post({ type: "height", height: document.body ? document.body.scrollHeight : 0 });
	}

	// Safety net for cut sources. When a result arrives with complete === false
	// and the page never reads the complete flag on it, the runtime draws ONE small
	// "Partial data" note at the end of the body naming those sources.
	// Timing: the check runs once no data request is in flight and IDLE_MS (1.5 s)
	// have passed since the last result arrived - long enough for the page's own
	// then-callbacks (microtasks) and follow-up awaits to have run. A later read
	// of the flag removes that source from the note. The newest result of a
	// source wins, so a later complete (or flag-less) result clears its entry.
	var partialNote = {
		IDLE_MS: 1500,
		MAX_RESTORES: 20, // per page load: a page that keeps removing the note cannot loop us
		recs: Object.create(null), // source name -> {n: rows returned, read: page read the flag}
		el: null,
		timer: 0,
		showing: false,
		observer: null,
		watched: null,
		restores: 0,

		// A record for a result cut at its limit; null for any other result.
		begin: function (complete) {
			if (complete !== false) return null;
			var self = this;
			var rec = { n: 0, read: false };
			rec.onRead = function () {
				if (rec.read) return;
				rec.read = true;
				if (self.el) self.renderSafe();
			};
			return rec;
		},

		arrive: function (name, rec, rows) {
			// A cut with no rows has nothing to name, so it gets no note.
			if (rec && Array.isArray(rows) && rows.length) {
				rec.n = rows.length;
				this.recs[name] = rec;
				this.restores = 0; // a fresh partial result gets a fresh restore budget
			} else {
				delete this.recs[name];
			}
			if (rec || this.el) this.settleSoon();
		},

		settleSoon: function () {
			var self = this;
			clearTimeout(this.timer);
			this.timer = setTimeout(function () {
				if (Object.keys(pending).length) self.settleSoon();
				else self.renderSafe();
			}, this.IDLE_MS);
		},

		// The note is a safety net: a fault while drawing it must not reach the page's
		// one page-error slot. The fault leaves a console trace and the observer is re-armed.
		renderSafe: function () {
			var self = this;
			try {
				this.render();
			} catch (e) {
				attempt(function () {
					console.warn("jarvis partial-note render failed", e);
				});
				attempt(function () {
					self.keep(); // re-arm the observer so a later body still gets the note
				});
			}
		},

		render: function () {
			var parts = [];
			for (var name in this.recs) {
				var rec = this.recs[name];
				if (rec.read) continue;
				parts.push(name + " returned only the first " + rec.n + (rec.n === 1 ? " row" : " rows"));
			}
			if (!parts.length) {
				this.showing = false;
				if (this.el && this.el.parentNode) this.el.parentNode.removeChild(this.el);
				postHeight();
				return;
			}
			if (!this.el) this.el = this.create();
			this.showing = true;
			if (!document.body) {
				// No body right now: the root observer draws the note when one comes back.
				this.keep();
				return;
			}
			// Insert first, then set the text, so assistive tech sees a change in a live region.
			if (this.el.parentNode !== document.body) document.body.appendChild(this.el);
			var text = "Partial data: " + parts.join("; ") + "; more exist, so the figures may be incomplete.";
			if (this.el.textContent !== text) this.el.textContent = text;
			this.keep();
			postHeight();
		},

		// Puts a shown note back when the page removes it, with its children or with
		// the body element itself. Watches the root (a new body element shows there)
		// and the current body (its children). A missing MutationObserver means no restore.
		keep: function () {
			if (typeof MutationObserver !== "function" || !document.documentElement) return;
			var self = this;
			if (!this.observer) {
				this.observer = new MutationObserver(function () {
					if (!document.body || !self.showing) return;
					if (self.el && self.el.parentNode === document.body) return;
					if (self.restores++ >= self.MAX_RESTORES) return;
					self.renderSafe();
				});
				this.observer.observe(document.documentElement, { childList: true });
			}
			if (document.body && this.watched !== document.body) {
				this.watched = document.body;
				this.observer.observe(document.body, { childList: true });
			}
		},

		// Theme tokens with neutral fallbacks; a normal-flow block, so it never
		// covers content. Text only (textContent), the names come from the page.
		create: function () {
			var el = document.createElement("div");
			el.id = "jarvis-partial-note";
			el.setAttribute("role", "status");
			el.setAttribute("aria-live", "polite");
			el.style.cssText =
				"box-sizing:border-box;margin:0;padding:8px 16px;font-size:12px;line-height:1.4;overflow-wrap:anywhere;" +
				"font-family:var(--jd-font,system-ui,sans-serif);color:var(--jd-muted,inherit);" +
				"border-top:1px solid var(--jd-line,currentColor);";
			return el;
		},
	};

	window.addEventListener("message", function (e) {
		if (e.source !== window.parent) return;
		var d = e.data;
		if (!d || d.jarvis !== 1) return;
		if (d.type === "data:result") {
			var p = pending[d.id];
			if (!p) return;
			delete pending[d.id];
			clearTimeout(p.timer);
			if (d.ok) {
				var rec = partialNote.begin(d.complete);
				var rows = asRows(d.rows, d.complete, rec && rec.onRead);
				p.resolve(rows);
				// the data is already delivered; a note fault is traced, never thrown
				attempt(function () {
					partialNote.arrive(p.name, rec, rows);
				});
			} else {
				var err = new Error((d.error && d.error.message) || "Couldn't load this data");
				err.code = (d.error && d.error.code) || "InternalError";
				p.reject(err);
			}
		} else if (d.type === "theme") {
			document.documentElement.dataset.theme = d.dark ? "dark" : "light";
			window.dispatchEvent(new CustomEvent("jarvis:theme", { detail: { dark: !!d.dark } }));
		} else if (d.type === "export") {
			handleExport(d);
		}
	});

	function boot() {
		parseSources();
		if (typeof ResizeObserver !== "undefined" && document.body) {
			new ResizeObserver(postHeight).observe(document.body);
		}
		post({ type: "ready" });
		// Height sync must not depend on the ResizeObserver alone: for a heavy srcdoc
		// (the ~1MB inlined echarts chunk) it intermittently never fires even once,
		// and the charts settle at an unpredictable time - later on a COLD load,
		// where echarts is still downloading/parsing past any fixed timeout. Poll the
		// body height and report every change until it holds steady, so the parent
		// grows the frame to the real content height regardless of render timing.
		if (typeof requestAnimationFrame === "function") requestAnimationFrame(postHeight);
		var lastH = -1;
		var stableMs = 0;
		var elapsedMs = 0;
		var iv = setInterval(function () {
			var h = document.body ? document.body.scrollHeight : 0;
			if (h !== lastH) {
				lastH = h;
				stableMs = 0;
				postHeight();
			} else {
				stableMs += 200;
			}
			elapsedMs += 200;
			// Stop once the height has held steady (content settled) or after a hard cap.
			if ((h > 0 && stableMs >= 1200) || elapsedMs >= 20000) clearInterval(iv);
		}, 200);
	}
	if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
	else boot();
})();`;

// Any JS inlined into HTML must not terminate its own <script> wrapper.
function escInline(js) {
	return String(js || "").replace(/<\/script/gi, "<\\/script");
}

// JSON that is safe inside a <script> block: `<` can never close the tag or open
// a comment, and the two line separators never end a JS string early.
function jsonForScript(value) {
	return JSON.stringify(value)
		.replace(/</g, "\\u003c")
		.replace(/\u2028/g, "\\u2028")
		.replace(/\u2029/g, "\\u2029");
}

// The applied filter values as a script that runs before the runtime; nothing for
// a dashboard with no declared filters.
function filterValuesBlock(filters) {
	if (!filters || !Object.keys(filters).length) return "";
	return `<script>window.JARVIS_FILTER_VALUES=${jsonForScript(filters)}<\/script>`;
}

// Split author HTML into (headInner, bodyInner). We NEVER re-emit the author's
// own <html>/<head>/<body> tags or anything before them — see buildSrcdoc for
// why (CSP-ordering: markup before <head> would execute pre-CSP). Anything
// outside the first <head> and the <body> (e.g. a <script> placed before
// <head>) is intentionally DROPPED, not run.
function splitAuthorHtml(src) {
	const headM = /<head[^>]*>([\s\S]*?)<\/head>/i.exec(src);
	const bodyM = /<body[^>]*>([\s\S]*?)<\/body>/i.exec(src);
	if (bodyM) {
		return { headInner: headM ? headM[1] : "", bodyInner: bodyM[1] };
	}
	if (headM) {
		// <head> but no <body>: body is everything after </head>, minus a
		// trailing </html>.
		const after = src.slice(headM.index + headM[0].length).replace(/<\/html>\s*$/i, "");
		return { headInner: headM[1], bodyInner: after };
	}
	// fragment (no head/body): strip a leading doctype + any stray html tags,
	// everything is body content.
	const body = src.replace(/^\s*<!doctype[^>]*>\s*/i, "").replace(/<\/?html[^>]*>/gi, "");
	return { headInner: "", bodyInner: body };
}

// buildSrcdoc(html, {dark, echartsSource, theme, filters}) → the full srcdoc string.
// `filters` is {fieldname: {value, label}} - the resolved values the frame boots
// with (never a `$user_default` token), served by jarvis.filters().
// Sync + pure: the caller dynamic-imports echarts.min.js?raw only when the
// html references echarts, so the 1MB source never rides the main chunk.
//
// SECURITY — CSP must be the FIRST thing the parser sees. We ALWAYS emit our
// own <!DOCTYPE html><html><head>CSP+scripts+…</head><body>author</body>
// shell and only ever place author content INSIDE <head>/<body>, extracted
// via splitAuthorHtml. We never reuse the author's <html>/<head>/<body> tags.
// (Injecting CSP *inside* an author's existing <head> is unsafe: a <script>
// placed before that <head> — e.g. `<html><script>evil</script><head>…` —
// executes during "before head" parsing, BEFORE the CSP meta, and could open
// a socket that survives connect-src 'none' and exfiltrate another viewer's
// bridged data. Wrapping guarantees nothing author-supplied precedes the CSP.)
export function buildSrcdoc(
	html,
	{ dark = false, echartsSource = "", theme: themeSpec = null, filters = null } = {}
) {
	// A named dashboard theme (from lib/dashboardThemes) owns the canvas look
	// when provided: its --jd-* variables + named component classes are emitted
	// in a later-declared `@layer theme` while the author's own <style> is
	// wrapped in `@layer author` (declared first), so the theme wins the CSS-vs-
	// CSS battle regardless of author source order or specificity. A JARVIS_THEME
	// global exposes the chart palette, and data-theme follows the theme's own
	// light/dark - independent of the app shell's mode. A "Custom" (bespoke)
	// theme is the opposite: the tokens are injected UNLAYERED and the author's
	// <style> is left unlayered too, so the author's own design wins (the save-
	// time validator relaxes the design rules for it but keeps the safety bans).
	// Without a theme the legacy dark flag drives data-theme only.
	const theme = themeSpec ? (themeSpec.dark ? "dark" : "light") : dark ? "dark" : "light";
	const bespoke = !!(themeSpec && themeSpec.bespoke);
	const themeCss = themeSpec
		? bespoke
			? themeSpec.css
			: `@layer author, theme;@layer theme{${themeSpec.css}}`
		: "";
	const themeBlock = themeSpec
		? `<style id="jarvis-theme">${themeCss}</style>` +
		  `<script>window.JARVIS_THEME=${escInline(
				JSON.stringify({
					name: themeSpec.key,
					label: themeSpec.label,
					dark: !!themeSpec.dark,
					accent: themeSpec.accent,
					palette: themeSpec.palette,
				})
		  )}<\/script>`
		: "";
	const scripts =
		themeBlock +
		filterValuesBlock(filters) +
		(echartsSource ? `<script>${escInline(echartsSource)}<\/script>` : "") +
		`<script>${escInline(RUNTIME_JS)}<\/script>`;

	const { headInner, bodyInner } = splitAuthorHtml(String(html || ""));
	// Under a standard (non-bespoke) theme, wrap the author's <style> contents in
	// `@layer author` so the theme's `@layer theme` wins. Skipped for bespoke /
	// no-theme, where author CSS stays unlayered and wins.
	const prep = (s) => (themeSpec && !bespoke ? wrapAuthorStyles(s) : s);
	return (
		`<!DOCTYPE html><html data-theme="${theme}"><head>` +
		CSP_META +
		'<meta charset="utf-8">' +
		scripts +
		prep(headInner) +
		"</head><body>" +
		prep(bodyInner) +
		"</body></html>"
	);
}

// True if the CSS contains a `}` with no matching `{` before it — a stray/excess
// close brace that, once interpolated into `@layer author{ … }`, would terminate
// the layer early and let the following author rule render UNLAYERED, outranking
// the theme (F#4). Strings, comments and CSS escapes are skipped so a `}` inside
// them never counts. An UNCLOSED `{` (depth ends > 0) is safe — it stays contained
// inside the wrapper — so it is NOT treated as an escape.
function cssEscapesLayer(css) {
	const s = String(css || "");
	let depth = 0;
	for (let i = 0; i < s.length; i++) {
		const c = s[i];
		if (c === "\\") {
			i++; // CSS escape: the next char is never structural
			continue;
		}
		if (c === "/" && s[i + 1] === "*") {
			const end = s.indexOf("*/", i + 2);
			i = end < 0 ? s.length : end + 1;
			continue;
		}
		if (c === '"' || c === "'") {
			i++;
			while (i < s.length && s[i] !== c) {
				if (s[i] === "\\") i++;
				i++;
			}
			continue;
		}
		if (c === "{") depth++;
		else if (c === "}" && --depth < 0) return true;
	}
	return false;
}

// Find the index of the `>` that ends a tag beginning at `from`, honoring quoted
// attribute values so a quoted `>` (e.g. `<style data-x=">">`) never closes the
// tag early. Returns -1 when the tag is unterminated. This is the DR2-2 fix: the
// prior `<style[^>]*>` regex stopped at the FIRST `>`, even inside a quote, which
// let `.jd-card{…}` render UNLAYERED and outrank `@layer theme`.
function tagCloseIndex(src, from) {
	let quote = "";
	for (let j = from; j < src.length; j++) {
		const c = src[j];
		if (quote) {
			if (c === quote) quote = "";
		} else if (c === '"' || c === "'") {
			quote = c;
		} else if (c === ">") {
			return j;
		}
	}
	return -1;
}

// Where a raw-text / RCDATA element's content ends: the first case-insensitive
// `</name` that is an appropriate end tag (followed by whitespace, `/`, `>` or
// EOF). Returns -1 (content runs to EOF) when there is none — matching the
// browser, which applies an UNCLOSED <style>/<script>/… to end-of-document.
function rawTextEnd(lower, src, from, name) {
	const needle = "</" + name;
	let k = from;
	for (;;) {
		const e = lower.indexOf(needle, k);
		if (e < 0) return -1;
		const nxt = src[e + needle.length];
		if (nxt === undefined || /[\s/>]/.test(nxt)) return e;
		k = e + needle.length;
	}
}

// HTML raw-text / RCDATA elements whose content is NOT parsed as markup, so a
// `<style>` (or a fake `</style>`) appearing inside them is text, never a tag.
// <style> is handled specially (its CSS is wrapped); the rest are skipped whole.
// <plaintext> is special-cased in the scanner (it consumes to EOF).
const RAWTEXT_ELEMENTS = new Set([
	"script",
	"style",
	"textarea",
	"title",
	"xmp",
	"iframe",
	"noembed",
	"noframes",
	"noscript",
]);

// Wrap the inner CSS of every author <style> in `@layer author { … }` so a
// standard theme's later-declared `@layer theme` wins the cascade regardless of
// the author's source order or selector specificity.
//
// The AI's HTML is untrusted, so this must find the SAME real <style> elements
// the iframe browser tokenizes — a substring scan for "<style" desyncs on any
// "<style" that is not actually a start tag (inside an attribute value, a
// comment, or a <script>/<textarea> body), which lets a fake "<style" swallow the
// real "</style>" and leave the real CSS UNLAYERED, outranking @layer theme
// (DR3-1). So this is a proper HTML tokenizer-state walk, not a hand-scanner over
// "<style": DATA state advances tag-by-tag; a start tag is consumed to its true
// end `>` honoring quoted attributes (so a "<style" INSIDE an attribute is part of
// its tag, never a token); comments (incl. the abrupt-closing `<!-->` / `<!--->`
// and `--!>` forms), bogus comments and PIs are skipped as units; raw-text /
// RCDATA elements (<script>, <textarea>, <title>, … and <plaintext> → to EOF) have
// their bodies skipped whole, so a "<style" inside them is never a tag.
//
// Only real <style> elements are rewritten: the start tag ends at its first
// UNQUOTED `>`, and its content is raw text to the first `</style` (or EOF). An
// UNCLOSED <style> still applies its CSS to EOF in the browser, so it is layered
// too and closed with a synthesized `</style>` so it can't swallow our shell's
// trailing tags (F2). An empty style block is left untouched. A block whose CSS
// has a stray `}` that would break OUT of `@layer author{}` is DROPPED (emitted as
// an empty <style>) rather than let through unlayered (F#4) — the save-time
// validator already rejects this, so this only bites live previews + grandfathered
// docs that skip validation. Author `@import`, inline `style=` colors and
// `!important` still beat layers by design — the validator bans those.
function wrapAuthorStyles(html) {
	const src = String(html || "");
	const lower = src.toLowerCase();
	const n = src.length;
	let out = "";
	let i = 0;
	while (i < n) {
		const lt = src.indexOf("<", i);
		if (lt < 0) {
			out += src.slice(i);
			break;
		}
		const c1 = src[lt + 1];
		if (c1 === undefined) {
			// a trailing `<` is literal text
			out += src.slice(i);
			break;
		}

		// `<!…` — comment or other markup declaration.
		if (c1 === "!") {
			let end;
			if (src[lt + 2] === "-" && src[lt + 3] === "-") {
				// a comment: nothing inside is a tag. It ends at `-->` / `--!>`, or —
				// for the abrupt-closing empty forms — a `>` right after `<!--` /
				// `<!---`. Ending exactly where the browser does is what prevents a
				// later real <style> from being swallowed (DR3-1).
				const p = lt + 4;
				if (src[p] === ">") {
					end = p + 1;
				} else if (src[p] === "-" && src[p + 1] === ">") {
					end = p + 2;
				} else {
					let e = -1;
					let len = 3;
					for (let k = p; k < n; k++) {
						if (src[k] === "-" && src[k + 1] === "-") {
							if (src[k + 2] === ">") {
								e = k;
								len = 3;
								break;
							}
							if (src[k + 2] === "!" && src[k + 3] === ">") {
								e = k;
								len = 4;
								break;
							}
						}
					}
					end = e < 0 ? n : e + len;
				}
			} else {
				// bogus comment / doctype / CDATA: to the first `>`.
				const g = src.indexOf(">", lt + 2);
				end = g < 0 ? n : g + 1;
			}
			out += src.slice(i, end);
			i = end;
			continue;
		}

		// `</…>` end tag, or `<?…>` PI (a bogus comment): skip to the tag's `>`
		// (quote-aware for the end tag so a quoted `>` can't close it early).
		if (c1 === "/") {
			const e = tagCloseIndex(src, lt + 2);
			const end = e < 0 ? n : e + 1;
			out += src.slice(i, end);
			i = end;
			continue;
		}
		if (c1 === "?") {
			const g = src.indexOf(">", lt + 2);
			const end = g < 0 ? n : g + 1;
			out += src.slice(i, end);
			i = end;
			continue;
		}

		// A start tag must be `<` + ASCII letter; any other `<` is literal text.
		if (!/[a-zA-Z]/.test(c1)) {
			out += src.slice(i, lt + 1);
			i = lt + 1;
			continue;
		}

		// Start tag: read the tag name (to the first whitespace / `/` / `>`), then
		// find the tag's true end `>` honoring quoted attribute values (so
		// `<x a=">">` does not end at the quoted `>`, and a `<style` sitting INSIDE
		// an attribute value is consumed as part of THIS tag — DR3-1).
		let j = lt + 1;
		while (j < n && !/[\s/>]/.test(src[j])) j++;
		const name = lower.slice(lt + 1, j);
		const tagEnd = tagCloseIndex(src, j);
		if (tagEnd < 0) {
			// unterminated start tag (truncated) — nothing after renders as markup
			out += src.slice(i);
			break;
		}

		if (name === "style") {
			out += src.slice(i, tagEnd + 1); // pre-style content + the opening tag
			const contentStart = tagEnd + 1;
			const rawEnd = rawTextEnd(lower, src, contentStart, "style");
			let css;
			let close;
			let next;
			if (rawEnd < 0) {
				css = src.slice(contentStart);
				close = "</style>"; // unclosed: synthesize a closer (F2)
				next = n;
			} else {
				css = src.slice(contentStart, rawEnd);
				const closeEnd = tagCloseIndex(src, rawEnd + "</style".length);
				if (closeEnd < 0) {
					close = src.slice(rawEnd);
					next = n;
				} else {
					close = src.slice(rawEnd, closeEnd + 1);
					next = closeEnd + 1;
				}
			}
			if (!css.trim()) {
				out += css + close; // empty block: leave untouched
			} else if (cssEscapesLayer(css)) {
				out += close; // stray-} block dropped, never emitted unlayered (F#4)
			} else {
				out += `@layer author{${css}}${close}`;
			}
			i = next;
			continue;
		}

		if (name === "plaintext") {
			// after <plaintext> everything is raw text to EOF — no later tag exists
			out += src.slice(i);
			break;
		}

		if (RAWTEXT_ELEMENTS.has(name)) {
			// a raw-text / RCDATA body (<script>, <textarea>, …): its content is not
			// markup, so skip it whole — a `<style>` inside is text, not a tag (DR3-1).
			out += src.slice(i, tagEnd + 1);
			const contentStart = tagEnd + 1;
			const rawEnd = rawTextEnd(lower, src, contentStart, name);
			if (rawEnd < 0) {
				out += src.slice(contentStart);
				i = n;
				continue;
			}
			const closeEnd = tagCloseIndex(src, rawEnd + ("</" + name).length);
			const end = closeEnd < 0 ? n : closeEnd + 1;
			out += src.slice(contentStart, end);
			i = end;
			continue;
		}

		// Ordinary element: emit the start tag and resume DATA scanning after it.
		out += src.slice(i, tagEnd + 1);
		i = tagEnd + 1;
	}
	return out;
}

// Runtime host scripts are removed by the authorized server HTML delivery paths.
// Keep the profile and its endpoint identifiers out of this browser bundle.

// Parent-side parse of the SAME #jarvis-sources block the runtime reads -
// feeds the save dialog's detected-sources preview and the save payload.
// String-based (no DOM) so it is testable and works on the raw html prop.
// Normalizes the same LLM dialects as the runtime (id/name for source_name,
// jarvis__ tool prefix, args/args.spec for spec) so preview, save and render
// always agree. → [{source_name, tool, spec}]
export function parseSourcesBlock(html) {
	const m = /<script[^>]*\bid\s*=\s*["']jarvis-sources["'][^>]*>([\s\S]*?)<\/script>/i.exec(
		String(html || "")
	);
	if (!m) return [];
	try {
		const parsed = JSON.parse(m[1]);
		const list = (parsed && parsed.sources) || [];
		return list
			.map((s) => {
				if (!s) return null;
				const source_name = s.source_name || s.id || s.name;
				if (!source_name) return null;
				const tool = String(s.tool || "").replace(/^jarvis__/, "");
				let spec = s.spec;
				if (spec == null && s.args && typeof s.args === "object") {
					spec = s.args.spec && typeof s.args.spec === "object" ? s.args.spec : s.args;
				}
				// double-wrap drift ({"spec":{"spec":{...}}}): unwrap lone spec keys
				while (
					spec &&
					typeof spec === "object" &&
					!Array.isArray(spec) &&
					Object.keys(spec).length === 1 &&
					spec.spec &&
					typeof spec.spec === "object"
				) {
					spec = spec.spec;
				}
				return { source_name, tool, spec };
			})
			.filter(Boolean);
	} catch (e) {
		return [];
	}
}

// The #jarvis-filters block as (open tag)(json body)(close tag); one regex for
// the parser here and the token rewrite in dashboardFilterDefaults.
export const FILTERS_BLOCK_RE =
	/(<script[^>]*\bid\s*=\s*["']jarvis-filters["'][^>]*>)([\s\S]*?)(<\/script>)/i;

// Declared filters: <script type="application/json" id="jarvis-filters">
// {"filters":[{fieldname,label,fieldtype,options,default?,reqd?}]}</script>.
// Malformed -> [] here; the server rejects the block on save.
export function parseFiltersBlock(html) {
	const m = FILTERS_BLOCK_RE.exec(String(html || ""));
	if (!m) return [];
	try {
		const parsed = JSON.parse(m[2]);
		const list = (parsed && parsed.filters) || [];
		return list
			.filter((f) => f && f.fieldname)
			.map((f) => ({
				fieldname: String(f.fieldname),
				label: String(f.label || f.fieldname),
				fieldtype: String(f.fieldtype || "Link"),
				options: String(f.options || ""),
				default: f.default == null ? "" : String(f.default),
				reqd: f.reqd ? 1 : 0,
			}));
	} catch (e) {
		return [];
	}
}
