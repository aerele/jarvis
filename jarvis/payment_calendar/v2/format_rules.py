"""Pure number-format rules for Payment Calendar v2."""

_DEFAULT_FORMAT = "#,###.##"
_INDIAN_FORMAT = "#,##,###.##"

# Frappe v15 number_format_info and v16 NUMBER_FORMAT_MAP use the same entries.
_FORMAT_INFO = {
	_DEFAULT_FORMAT: (".", ",", 2),
	"#.###,##": (",", ".", 2),
	"# ###.##": (".", " ", 2),
	"# ###,##": (",", " ", 2),
	"#'###.##": (".", "'", 2),
	"#, ###.##": (".", ", ", 2),
	_INDIAN_FORMAT: (".", ",", 2),
	"#,###.###": (".", ",", 3),
	"#.###": ("", ".", 0),
	"#,###": ("", ",", 0),
	"#.########": (".", "", 8),
}


def parse_number_format(fmt: str | None) -> tuple[str, str, list[int], int]:
	decimal_mark, group_mark, precision = _FORMAT_INFO.get(fmt, _FORMAT_INFO[_DEFAULT_FORMAT])
	group_sizes = [3, 2] if fmt == _INDIAN_FORMAT else [3]
	return decimal_mark, group_mark, group_sizes, precision


def number_format_block(
	currency: str,
	number_format: str | None = None,
	*,
	symbol: str | None = None,
	symbol_on_right: bool = False,
	show_symbol: bool = True,
	currency_precision: int | str | None = None,
) -> dict:
	number_format = number_format or _DEFAULT_FORMAT
	decimal_mark, group_mark, group_sizes, precision = parse_number_format(number_format)
	if currency_precision not in (None, ""):
		precision = int(currency_precision)
	# Compact values and a precision override can display fractions with a whole-number format.
	if not decimal_mark:
		decimal_mark = "," if group_mark == "." else "."
	return {
		"currency": currency,
		"symbol": symbol or currency,
		"symbol_on_right": bool(symbol_on_right),
		"show_symbol": show_symbol,
		"number_format": number_format,
		"decimal_mark": decimal_mark,
		"group_mark": group_mark,
		"group_sizes": group_sizes,
		"decimals": precision,
		"compact": "indian" if number_format == _INDIAN_FORMAT else "international",
	}


def intl_chain(code: str) -> list[str]:
	base = code.replace("_", "-").partition("-")[0]
	return list(dict.fromkeys((code, base, "en")))


def hide_symbol(value: str | None, *, frappe_major: int = 16) -> bool:
	return value == "Yes" or (frappe_major == 16 and value == "1")
