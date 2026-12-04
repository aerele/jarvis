import { novemberSnapshot } from "../../../tests/payment-calendar/gridHarness";
import { DayViews, hasActivity, hasAmount, netSign } from "./calendarDay";

describe("calendar day amount signs", () => {
	it.each([
		["5.00", true],
		["-5.00", true],
		["0.00", false],
		["abc1", false],
		[null, false],
		[5, false],
	])("hasAmount(%j) is %s", (value, expected) => {
		expect(hasAmount(value)).toBe(expected);
	});

	it.each([
		["5.00", "positive"],
		["-5.00", "negative"],
		["0.00", "zero"],
		["-0.00", "zero"],
		["x-1", "zero"],
		[null, "zero"],
	])("netSign(%j) is %s", (value, expected) => {
		expect(netSign(value)).toBe(expected);
	});

	it("treats a malformed remaining as no activity", () => {
		expect(hasActivity({ payable_remaining: "x1", receivable_remaining: "0.00" })).toBe(false);
		expect(hasActivity({ payable_remaining: "1.00", receivable_remaining: "0.00" })).toBe(
			true
		);
	});
});

describe("calendar day view (phone month cell and selected-day line)", () => {
	const build = (edit, options = {}) => {
		const snapshot = novemberSnapshot();
		edit?.(snapshot.projection.days, snapshot);
		return new DayViews({
			snapshot,
			month: "2026-11",
			loading: false,
			loadError: false,
			...options,
		});
	};

	describe("net figure of the cell", () => {
		it.each([
			["2026-11-11", "+44.2k", "positive"],
			["2026-11-23", "\u221219.4k", "negative"],
			["2026-11-07", "\u22124.0k", "negative"],
		])("%s shows %s (%s)", (date, text, sign) => {
			const view = build().view(date);
			expect(view.netShort).toBe(text);
			expect(view.netShortSign).toBe(sign);
		});
		it("shows a net that rounds to zero as 0, neutral, whatever its sign, in the phone cell", () => {
			const views = build((days) => {
				days["2026-11-12"].net = "-0.40";
				days["2026-11-13"].net = "0.40";
			});
			for (const date of ["2026-11-12", "2026-11-13"]) {
				const view = views.view(date);
				expect(view.netShort).toBe("0");
				expect(view.netShortSign).toBe("zero");
			}
		});
		it("keeps develop's sign and colour on the desktop pill and the List net (OD-RV1)", () => {
			const views = build((days) => {
				days["2026-11-12"].net = "-0.40";
				days["2026-11-13"].net = "0.40";
			});
			// develop: netLabel keeps the sign, the tone follows the unrounded sign
			expect(views.view("2026-11-12").net.sign).toBe("negative");
			expect(views.view("2026-11-12").net.text).toBe("Net \u2212\u20B90");
			expect(views.view("2026-11-12").listNet).toEqual({
				text: "\u2212\u20B90",
				negative: true,
			});
			expect(views.view("2026-11-13").net.sign).toBe("positive");
			expect(views.view("2026-11-13").net.text).toBe("Net +\u20B90");
			expect(views.view("2026-11-13").listNet.negative).toBe(false);
		});
		it("keeps L / Cr on the desktop pill and the List net for a non-INR company (OD-RV1)", () => {
			const views = build((days, snapshot) => {
				snapshot.currency = "USD";
				days["2026-11-11"].net = "460000.00";
			});
			const view = views.view("2026-11-11");
			expect(view.net.text).toBe("Net +$4.6L");
			expect(view.listNet.text).toBe("+$4.6L");
			// the phone cell uses the k / M / B / T ladder
			expect(view.netShort).toBe("+460k");
		});
		it("takes the sign class of the pill and the list from the net's own sign", () => {
			const view = build().view("2026-11-23");
			expect(view.net.sign).toBe("negative");
			expect(view.listNet.negative).toBe(true);
			expect(build().view("2026-11-11").listNet.negative).toBe(false);
		});
		it("shows a dash and no cap for a malformed net", () => {
			const view = build((days) => {
				days["2026-11-11"].net = "abc";
			}).view("2026-11-11");
			expect(view.netShort).toBe("\u2014");
			expect(view.netCap).toBe("");
			expect(view.netShortSign).toBe("zero");
		});
		it("shows n/a for a date with activity and a null net, and a dash with no activity", () => {
			const views = build((days) => {
				days["2026-11-11"].net = null;
			});
			expect(views.view("2026-11-11").netShort).toBe("n/a");
			expect(views.view("2026-11-11").netShortSign).toBe("zero");
			expect(views.view("2026-11-11").netCap).toBe("\u2014"); // shown when n/a does not fit
			expect(views.view("2026-11-25").netShort).toBe("\u2014");
		});
		it("shows nothing while a date with no entry loads, a dash when it has no data", () => {
			const loading = build((days) => delete days["2026-11-03"], { loading: true });
			expect(loading.view("2026-11-03").netShort).toBe("");
			const idle = build((days) => delete days["2026-11-03"]);
			expect(idle.view("2026-11-03").netShort).toBe("\u2014");
		});
		it("shows only the date for a date that cannot be selected", () => {
			const view = build((days, snapshot) => {
				snapshot.scope.selectable_end = "2026-11-20";
			}).view("2026-11-25");
			expect(view.netShort).toBe("");
		});
		it("names the cap glyph by the sign of the net", () => {
			const views = build((days) => {
				days["2026-11-11"].net = "99950000000.00";
				days["2026-11-12"].net = "-99950000000.00";
			});
			expect(views.view("2026-11-11").netShort).toBe("\u25B2");
			expect(views.view("2026-11-11").netCap).toBe("\u25B2");
			expect(views.view("2026-11-12").netShort).toBe("\u25BC");
			expect(views.view("2026-11-12").netCap).toBe("\u25BC");
		});
	});

	describe("status marker shape", () => {
		it.each([
			["2026-11-04", "partial"],
			["2026-11-06", "settled"],
			["2026-11-12", "unpaid"],
			["2026-11-25", null],
		])("%s has the %s marker", (date, kind) => {
			expect(build().view(date).mark).toBe(kind);
		});
		it("has no marker for a neutral state", () => {
			const views = build((days) => delete days["2026-11-03"], { loading: true });
			expect(views.view("2026-11-03").mark).toBe(null);
			expect(views.view("2026-11-03").status.text).toBe("Loading\u2026");
		});
	});

	describe("desktop date button name stays as on develop (OD-RV1)", () => {
		const label = (date, edit) => build(edit).view(date).label;
		it("has the full date and both exact amounts, nothing else", () => {
			expect(label("2026-11-11")).toBe(
				"Wednesday, 11 Nov, payable \u20B942,048.00, receivable \u20B986,250.00"
			);
			expect(label("2026-11-19")).toBe(
				"Thursday, 19 Nov, payable \u20B91,02,236.00, receivable \u20B90.00, one invoice exceeds half of supplier dues"
			);
		});
		it("says data unavailable for a date with no entry", () => {
			expect(label("2026-11-03", (days) => delete days["2026-11-03"])).toBe(
				"Tuesday, 3 Nov, data unavailable"
			);
		});
	});

	describe("accessible name of the phone date button (3.10)", () => {
		const label = (date, options, edit) => build(edit, options).view(date).phoneLabel;
		it("holds the visible figure, so the visible text is in the name (WCAG 2.5.3)", () => {
			const views = build();
			for (const date of ["2026-11-11", "2026-11-23", "2026-11-06", "2026-11-19"]) {
				const view = views.view(date);
				expect(view.phoneLabel).toContain(view.netShort);
			}
		});
		it("lists the status phrase, both exact amounts and the signed net", () => {
			expect(label("2026-11-11")).toBe(
				"Wednesday, 11 Nov, supplier status partial, payable \u20B942,048.00, receivable \u20B986,250.00, net +\u20B944,202.00 (+44.2k)"
			);
			expect(label("2026-11-23")).toBe(
				"Monday, 23 Nov, supplier status unpaid, payable \u20B919,373.00, receivable \u20B90.00, net \u2212\u20B919,373.00 (\u221219.4k)"
			);
			expect(label("2026-11-06")).toBe(
				"Friday, 6 Nov, supplier status settled, payable \u20B90.00, receivable \u20B91,22,500.00, net +\u20B91,22,500.00 (+1.2L)"
			);
		});
		it("says no supplier dues for No dues, and keeps the star sentence last", () => {
			expect(label("2026-11-25")).toBe(
				"Wednesday, 25 Nov, no supplier dues, payable \u20B90.00, receivable \u20B90.00, net \u20B90.00"
			);
			expect(label("2026-11-19")).toBe(
				"Thursday, 19 Nov, supplier status unpaid, payable \u20B91,02,236.00, receivable \u20B90.00, net \u2212\u20B91,02,236.00 (\u22121.0L), one invoice exceeds half of supplier dues"
			);
		});
		it("keeps the cap glyph out of the name; the exact net carries the value", () => {
			const views = build((days) => {
				days["2026-11-11"].net = "99950000000.00";
				days["2026-11-12"].net = "-99950000000.00";
			});
			expect(views.view("2026-11-11").phoneLabel).toContain("net +\u20B999,95,00,00,000.00");
			expect(views.view("2026-11-11").phoneLabel).not.toMatch(/[\u25B2\u25BC]/);
			expect(views.view("2026-11-12").phoneLabel).toContain(
				"net \u2212\u20B999,95,00,00,000.00"
			);
			expect(views.view("2026-11-12").phoneLabel).not.toMatch(/[\u25B2\u25BC]/);
		});
		it("says net unavailable for a null net", () => {
			expect(label("2026-11-11", {}, (days) => (days["2026-11-11"].net = null))).toBe(
				"Wednesday, 11 Nov, supplier status partial, payable \u20B942,048.00, receivable \u20B986,250.00, net unavailable (n/a)"
			);
		});
		it("says data unavailable for a date with no entry, with the loading phrase while it loads", () => {
			const drop = (days) => delete days["2026-11-03"];
			expect(label("2026-11-03", {}, drop)).toBe("Tuesday, 3 Nov, data unavailable");
			expect(label("2026-11-03", { loading: true }, drop)).toBe(
				"Tuesday, 3 Nov, supplier status loading, data unavailable"
			);
			expect(label("2026-11-03", { loadError: true }, drop)).toBe(
				"Tuesday, 3 Nov, supplier status not loaded, data unavailable"
			);
		});
		it("says the date is outside the loaded month when only another month is loaded", () => {
			const snapshot = novemberSnapshot();
			snapshot.scope.month = "2026-11";
			const views = new DayViews({
				snapshot,
				month: "2026-12",
				loading: false,
				loadError: false,
			});
			expect(views.view("2026-12-01").phoneLabel).toBe(
				"Tuesday, 1 Dec, supplier status not in the loaded month, data unavailable"
			);
		});
		it("says supplier status unavailable when the status is not certified, and omits it for a locked date", () => {
			const unavailable = build((days, snapshot) => {
				snapshot.projection.payable_settlement_complete = false;
			});
			expect(unavailable.view("2026-11-11").phoneLabel).toContain(
				"supplier status unavailable"
			);
			const locked = build((days, snapshot) => {
				snapshot.scope.selectable_end = "2026-11-20";
			});
			expect(locked.view("2026-11-25").phoneLabel).toBe(
				"Wednesday, 25 Nov, payable \u20B90.00, receivable \u20B90.00, net \u20B90.00"
			);
		});
	});

	describe("selected-day line model (3.9)", () => {
		const summary = (date, options, edit) => build(edit, options).view(date).summary;
		it("shows the exact Pay and Receive amounts and the signed net for a date with activity", () => {
			const model = summary("2026-11-11");
			expect(model.state).toBe("activity");
			expect(model.heading).toBe("Wed, 11 Nov \u00B7 Supplier status partial");
			expect(
				model.sides.map((side) => [side.side, side.label, side.amount, side.name])
			).toEqual([
				[
					"Payable",
					"Pay",
					"\u20B942,048.00",
					"Pay: view payable invoices for 11 Nov, \u20B942,048.00",
				],
				[
					"Receivable",
					"Receive",
					"\u20B986,250.00",
					"Receive: view receivable invoices for 11 Nov, \u20B986,250.00",
				],
			]);
			expect(model.net).toBe("Net +\u20B944,202.00");
		});
		it("says Net not available for a null net", () => {
			expect(summary("2026-11-11", {}, (days) => (days["2026-11-11"].net = null)).net).toBe(
				"Net not available"
			);
		});
		it("uses a real minus sign for a negative net", () => {
			expect(summary("2026-11-23").net).toBe("Net \u2212\u20B919,373.00");
		});
		it("says No scheduled amounts for an entry without activity and offers no buttons", () => {
			const model = summary("2026-11-25");
			expect(model).toMatchObject({
				state: "empty",
				text: "No scheduled amounts",
				heading: "Wed, 25 Nov \u00B7 No supplier dues",
			});
			expect(model.sides).toEqual([]);
		});
		it.each([
			["loading", { loading: true }, "Loading values\u2026"],
			["error", { loadError: true }, "Not loaded"],
			["idle", {}, "Data unavailable"],
		])("says %s when the date has no entry", (_, options, text) => {
			const model = summary("2026-11-03", options, (days) => delete days["2026-11-03"]);
			expect(model.text).toBe(text);
			expect(model.sides).toEqual([]);
		});
	});
});
