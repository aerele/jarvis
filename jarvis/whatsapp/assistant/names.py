"""Does a message mention the assistant? Whole words, any script."""

import re
import unicodedata

import frappe

SETTINGS_DT = "Jarvis WhatsApp Settings"
_JOINERS = "\u200c\u200d_"


def mentions(text: str, names: list[str]) -> bool:
	"""True when ``text`` has one of ``names`` as a whole word."""
	haystack = _fold(text)
	needles = [_fold(name) for name in names]
	return any(_has_word(haystack, needle) for needle in needles if needle)


def assistant_names() -> list[str]:
	"""The configured name and its aliases (one per line)."""
	row = frappe.db.get_singles_dict(SETTINGS_DT)
	lines = [row.get("assistant_name") or "", *(row.get("assistant_aliases") or "").splitlines()]
	return [line.strip() for line in lines if line.strip()]


def _has_word(haystack: str, needle: str) -> bool:
	start = haystack.find(needle)
	while start >= 0:
		end = start + len(needle)
		if not (_in_word(haystack[start - 1 : start]) or _in_word(haystack[end : end + 1])):
			return True
		start = haystack.find(needle, start + 1)
	return False


def _in_word(char: str) -> bool:
	# Not \w: Python's \w leaves out combining marks, so a Tamil word would seem to end
	# at its vowel sign.
	return bool(char) and (char in _JOINERS or unicodedata.category(char)[0] in "LMN")


def _fold(text: str) -> str:
	folded = unicodedata.normalize("NFC", str(text or "")).casefold()
	return re.sub(r"\s+", " ", unicodedata.normalize("NFC", folded)).strip()
