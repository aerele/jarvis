// Personal preferences API - thin wrappers around `jarvis.chat.preferences_api.*`
// (Personalise > My Preferences, and the in-chat suggestion card in a later
// phase). One flat-kwargs `call` per endpoint, same idiom as api/personalise.js.
import { call } from "frappe-ui";

const PR = "jarvis.chat.preferences_api.";

// → { preferences: [{ name, pref_type, type_label, value, value_label,
//                     statement, source, saved_at }] }  (Active only, newest first)
export const listMyPreferences = () => call(PR + "list_my_preferences");

// Remove one of my preferences; Jarvis won't suggest it again. → { ok }
export const removePreference = (name) => call(PR + "remove_preference", { name });

// Undo a remove: the same value becomes Active again. → { ok, name }
export const restorePreference = (name) => call(PR + "restore_preference", { name });

// My own "Suggest preferences in chat" switch. → { ok, suggest_preferences }
export const setSuggestPreferences = (enabled) =>
	call(PR + "set_suggest_preferences", { enabled });

// ── in-chat suggestion card ─────────────────────────────────────────────────
// The card currently shown in a conversation (survives reload).
// → { suggestion: { name, type_label, value_label, text, replaces_label,
//                   anchor_message, conversation, evidence: [{day, quote}] } | null }
export const getPendingSuggestion = (conversation) =>
	call(PR + "get_pending_suggestion", { conversation });

// action: "yes" | "later" | "no". → { ok, status, preference? }
export const respondToSuggestion = (name, action) =>
	call(PR + "respond_to_suggestion", { name, action });

// Undo a just-saved preference from the card receipt. → { ok }
export const undoPreference = (name) => call(PR + "undo_preference", { name });

// The card scrolled into view. → { ok }
export const markSuggestionSeen = (name) => call(PR + "mark_suggestion_seen", { name });
