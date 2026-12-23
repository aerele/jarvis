// Keep this literal valid JSON: the Python classifier reads the same data.
// `support: true` marks a failure only support can fix: the card offers Report error for it.
// Every other failure is fixed by the user or the workspace admin, so the card shows the step instead.
// prettier-ignore
export default [
  {
    "code": "cancelled",
    "pattern": "^(you cancelled this message|waited too long in the queue|stopped before it started)",
    "headline": "This message was cancelled",
    "row": "T2-chat-turn-01",
    "title": "You cancelled this message",
    "reason": "You pressed Stop before {brand} finished, so nothing was done for this message.",
    "memberSteps": [
      "Send the message again if you still need it."
    ],
    "adminSteps": [
      "Send the message again if you still need it."
    ],
    "passOn": "",
    "side": "you",
    "tone": "fix",
    "retryable": false,
    "status": false,
    "variants": {
      "queue": {
        "row": "(new) queue age-out",
        "title": "Your message waited too long",
        "reason": "\"{provider_text}\"",
        "memberSteps": [
          "Send the message again if you still need it."
        ],
        "adminSteps": [
          "Send the message again if you still need it."
        ],
        "passOn": "",
        "side": "jarvis",
        "tone": "fix"
      },
      "stopped": {
        "row": "(new) macro stop",
        "title": "This message was cancelled",
        "reason": "\"{provider_text}\"",
        "memberSteps": [
          "Send the message again if you still need it."
        ],
        "adminSteps": [
          "Send the message again if you still need it."
        ],
        "passOn": "",
        "side": "you",
        "tone": "fix"
      }
    }
  },
  {
    "code": "restarted",
    "pattern": "^(?:jarvis|your assistant) was restarted while answering",
    "message": "Your assistant was restarted while answering, so this answer did not finish. Please send your message again.",
    "headline": "Reply stopped by a restart",
    "row": "T2-chat-turn-03",
    "title": "Reply stopped by a restart",
    "reason": "{brand} restarted while it was answering, so the reply did not finish.",
    "memberSteps": [
      "Try again."
    ],
    "adminSteps": [
      "Try again."
    ],
    "passOn": "",
    "side": "jarvis",
    "tone": "wait",
    "retryable": true,
    "status": false
  },
  {
    "code": "internal",
    "pattern": "^unexpected worker error",
    "headline": "Your assistant crashed while answering",
    "row": "T2-chat-turn-04",
    "title": "{brand} crashed while answering",
    "reason": "This is a fault on our side. The details are saved for support.",
    "memberSteps": [
      "Try again once.",
      "If it fails again, report the problem."
    ],
    "adminSteps": [
      "Try again once.",
      "If it fails again, report the problem."
    ],
    "passOn": "",
    "side": "jarvis",
    "tone": "fix",
    "retryable": true,
    "status": false,
    "support": true
  },
  {
    "code": "session-archived",
    "pattern": "is archived\\. restore it before starting new work",
    "headline": "This chat lost its connection",
    "row": "T2-chat-turn-05",
    "title": "This chat lost its connection",
    "reason": "The link between this chat and {brand} closed. Sending again usually opens a new one.",
    "memberSteps": [
      "Try again.",
      "If it fails again, start a new chat."
    ],
    "adminSteps": [
      "Try again.",
      "If it fails again, start a new chat."
    ],
    "passOn": "",
    "side": "jarvis",
    "tone": "wait",
    "retryable": true,
    "status": false
  },
  {
    "code": "session-ended",
    "pattern": "ended during restart recovery",
    "headline": "This chat cannot continue",
    "row": "T2-chat-turn-06",
    "title": "This chat cannot continue",
    "reason": "The assistant could not recover this chat after a restart. Earlier messages are saved.",
    "memberSteps": [
      "Start a new chat."
    ],
    "adminSteps": [
      "Start a new chat."
    ],
    "passOn": "",
    "side": "jarvis",
    "tone": "fix",
    "retryable": false,
    "status": false
  },
  {
    "code": "source_unavailable",
    "pattern": "^the source file is unavailable",
    "headline": "The source file is not available",
    "row": "T2-chat-turn-04",
    "title": "The source file is not available",
    "reason": "The file this chat was reading is no longer available.",
    "memberSteps": [
      "Select the source file again, then send your message."
    ],
    "adminSteps": [
      "Select the source file again, then send your message."
    ],
    "passOn": "",
    "side": "erp",
    "tone": "fix",
    "retryable": false,
    "status": false
  },
  {
    "code": "directive_refused",
    "pattern": "^(model and runtime changes are not available in chat|the message contains a character that cannot be sent)",
    "headline": "Message has a blocked part",
    "row": "T2-chat-turn-07",
    "title": "Message has a blocked part",
    "reason": "{brand} cannot send a model change command or hidden character. Nothing was sent.",
    "memberSteps": [
      "Delete the model command or odd text, then send again.",
      "Use the model menu to change models."
    ],
    "adminSteps": [
      "Delete the model command or odd text, then send again.",
      "Use the model menu to change models."
    ],
    "passOn": "",
    "side": "you",
    "tone": "fix",
    "retryable": false,
    "status": false
  },
  {
    "code": "gate-wrong-site",
    "pattern": "this site is not the one registered for this jarvis account",
    "headline": "Your assistant is off on this copy",
    "row": "T2-chat-turn-08",
    "title": "{brand} is off on this copy",
    "reason": "This ERP is a copy, not the one registered with {brand}, so chat is off.",
    "memberSteps": [
      "Report this problem to support.",
      "Or use your company's main ERP."
    ],
    "adminSteps": [
      "Report this problem to support.",
      "Or use your company's main ERP."
    ],
    "passOn": "{brand} is off on this ERP copy. Check which ERP is registered.",
    "side": "setup",
    "tone": "fix",
    "retryable": false,
    "status": false,
    "support": true
  },
  {
    "code": "gate-unconfirmed",
    "pattern": "jarvis cannot confirm this site right now",
    "headline": "Your ERP is not confirmed yet",
    "row": "T2-chat-turn-09",
    "title": "Your ERP is not confirmed yet",
    "reason": "{brand} could not check this ERP is registered. This usually clears within a minute.",
    "memberSteps": [
      "Wait one minute, then try again."
    ],
    "adminSteps": [
      "Wait one minute, then try again."
    ],
    "passOn": "",
    "side": "jarvis",
    "tone": "wait",
    "retryable": true,
    "status": false
  },
  {
    "code": "gate-update-needed",
    "pattern": "this site needs a jarvis update before it can use this assistant",
    "headline": "Your assistant needs an update",
    "row": "T2-chat-turn-10",
    "title": "{brand} needs an update",
    "reason": "The {brand} app in your ERP is older than chat needs, so chat is paused.",
    "memberSteps": [
      "Ask your workspace admin to update the {brand} app."
    ],
    "adminSteps": [
      "Update the {brand} app to the latest version.",
      "If chat stays paused, report this problem to support."
    ],
    "passOn": "Our {brand} app is out of date. Update it.",
    "side": "setup",
    "tone": "fix",
    "retryable": false,
    "status": false,
    "support": true
  },
  {
    "code": "gate-site-changed",
    "pattern": "this site changed since jarvis last checked it",
    "headline": "Your ERP was restored or moved",
    "row": "T2-chat-turn-11",
    "title": "Your ERP was restored or moved",
    "reason": "Your ERP was restored or moved, so {brand} paused until an admin confirms the change.",
    "memberSteps": [
      "Ask your workspace admin to select Re-verify in {brand} settings."
    ],
    "adminSteps": [
      "Open {brand} settings and select Re-verify.",
      "If nothing moved, report this problem to support."
    ],
    "passOn": "Our ERP was restored or moved. Select Re-verify in {brand} settings.",
    "side": "setup",
    "tone": "fix",
    "retryable": false,
    "status": false,
    "support": true
  },
  {
    "code": "gate-background-run",
    "pattern": "erp tools are not available in scheduled background runs",
    "headline": "Scheduled task cannot use ERP data",
    "row": "T2-chat-turn-12",
    "title": "Scheduled task cannot use ERP data",
    "reason": "Timed tasks cannot read or change ERP records. Only a live chat can.",
    "memberSteps": [
      "Ask {brand} to do this in a chat."
    ],
    "adminSteps": [
      "Ask {brand} to do this in a chat."
    ],
    "passOn": "",
    "side": "jarvis",
    "tone": "fix",
    "retryable": false,
    "status": false
  },
  {
    "code": "gate-subagent",
    "pattern": "erp tools are only available in the main conversation",
    "headline": "Your assistant blocked part of your request",
    "row": "T2-chat-turn-13",
    "title": "{brand} blocked part of your request",
    "reason": "Part of the request tried to use ERP data in a blocked way. Nothing changed.",
    "memberSteps": [
      "Reword the request and send it again.",
      "If it keeps happening, report this problem to support."
    ],
    "adminSteps": [
      "Reword the request and send it again.",
      "If it keeps happening, report this problem to support."
    ],
    "passOn": "{brand} blocked part of my request from using ERP data. Check this.",
    "side": "jarvis",
    "tone": "fix",
    "retryable": false,
    "status": false,
    "support": true
  },
  {
    "code": "connector-auth",
    "pattern": "\\bmcp connector\\b[^\\n|]{0,120}?(?:invalid_grant|unauthori[sz]ed|(?:oauth|access|refresh)?[_ ]?token[_ ](?:has )?(?:expired|revoked)|refresh_token_[a-z]+|\\b401\\b)",
    "headline": "Connector sign-in expired",
    "row": "(new) connector sign-in",
    "title": "{connector} sign-in expired",
    "reason": "The {connector} connector no longer accepts its saved sign-in.",
    "memberSteps": [
      "Ask your workspace admin to reconnect {connector}."
    ],
    "adminSteps": [
      "Reconnect {connector} in Connectors, then try again."
    ],
    "passOn": "Our {connector} connector sign-in expired. Reconnect it in Connectors.",
    "side": "other",
    "sideLabel": "{connector} · not {brand}",
    "tone": "fix",
    "cause": "connector sign-in expired",
    "retryable": false,
    "status": false
  },
  {
    "code": "subscription-expired",
    "pattern": "refresh_token_(reused|expired|invalidated|revoked)|auth_unavailable[\\s\\S]{0,600}unauthori[sz]ed|please run /login|a runtime is not available for [^\\n|]{1,120}?: sign-in needed|claude code is signed out|\\bnot logged in\\b|failed to authenticate:\\s*oauth session expired and could not be refreshed|oauth token refresh failed|access token could not be refreshed|authentication session could not be refreshed automatically|(providers=(codex|xai|kimi)|\\b(codex|kimi|xai)\\b|claude code)[\\s\\S]{0,400}(invalid_grant|oauth token has expired|token expired)|(invalid_grant|oauth token has expired|token expired)[\\s\\S]{0,400}(providers=(codex|xai|kimi)|\\b(codex|kimi|xai)\\b|claude code)",
    "headline": "{provider} sign-in expired",
    "row": "T1-06",
    "title": "{provider} sign-in expired",
    "reason": "{provider} no longer accepts the saved sign-in.",
    "memberSteps": [
      "Ask your workspace admin to reconnect {provider}."
    ],
    "adminSteps": [
      "Reconnect {provider}, then try again."
    ],
    "passOn": "Our {provider} sign-in expired. Reconnect it in Settings > AI models.",
    "side": "provider",
    "tone": "fix",
    "cause": "sign-in expired",
    "retryable": false,
    "status": false,
    "upstreams": {
      "labels": {
        "openai": "OpenAI",
        "anthropic": "Anthropic",
        "xai": "xAI Grok",
        "kimi": "Kimi (Moonshot)"
      },
      "providerTokens": {
        "codex": "openai",
        "openai": "openai",
        "xai": "xai",
        "kimi": "kimi",
        "claude": "anthropic",
        "anthropic": "anthropic"
      },
      "signal": "refresh_token_(?:reused|expired|invalidated|revoked)|auth_unavailable[\\s\\S]{0,600}unauthori[sz]ed|please run /login|a runtime is not available for [^\\n|]{1,120}?: sign-in needed|claude code is signed out|\\bnot logged in\\b|failed to authenticate:\\s*oauth session expired and could not be refreshed|oauth token refresh failed|access token could not be refreshed|authentication session could not be refreshed automatically|invalid_grant|oauth token has expired|token expired",
      "mentions": {
        "openai": "\\b(?:codex|openai|chatgpt)\\b",
        "anthropic": "\\b(?:claude code|anthropic|claude)\\b",
        "xai": "\\b(?:xai|grok)\\b",
        "kimi": "\\b(?:kimi|moonshot)\\b"
      }
    }
  },
  {
    "code": "models-exhausted",
    "pattern": "all (models|providers|fallbacks) failed",
    "headline": "All AI models are unavailable",
    "row": "T1-21",
    "title": "{provider_a} and {provider_b} are unavailable",
    "reason": "{provider_a}: {cause_a}. {provider_b}: {cause_b}.",
    "memberSteps": [
      "Ask your workspace admin to reconnect {provider_b}.",
      "Or try again after {time}."
    ],
    "adminSteps": [
      "Reconnect {provider_b}.",
      "Or try again after {time}."
    ],
    "passOn": "Our {provider_b} sign-in expired. Reconnect it in Settings > AI models.",
    "side": "provider",
    "tone": "fix",
    "retryable": true,
    "status": false,
    "variants": {
      "many": {
        "row": "T1-21 three or more",
        "title": "All {n} AI models are unavailable",
        "reason": "{provider_a}: {cause_a}. {provider_b}: {cause_b}.",
        "memberSteps": [
          "Ask your workspace admin to reconnect {provider_b}.",
          "Or try again after {time}."
        ],
        "adminSteps": [
          "Reconnect {provider_b}.",
          "Or try again after {time}."
        ],
        "passOn": "Our {provider_b} sign-in expired. Reconnect it in Settings > AI models.",
        "side": "provider",
        "tone": "fix"
      }
    }
  },
  {
    "code": "runtime-permission",
    "pattern": "\\b(eperm|eacces|erofs)\\b|operation not permitted|read.only (file system|database)",
    "headline": "Your assistant cannot open a file",
    "row": "T2-chat-turn-14",
    "title": "{brand} cannot open a file",
    "reason": "A file {brand} needs is locked, so it cannot answer now. Support can find which file.",
    "memberSteps": [
      "Report this problem to support."
    ],
    "adminSteps": [
      "Report this problem to support."
    ],
    "passOn": "The assistant is blocked from a file it needs. Check file permissions.",
    "side": "jarvis",
    "tone": "fix",
    "retryable": false,
    "status": false,
    "support": true
  },
  {
    "code": "storage",
    "pattern": "\\b(enospc|edquot|sqlite_full|sqlite_corrupt|sqlite_busy)\\b|no space left on device|database (is locked|disk image is malformed)|disk quota exceeded",
    "headline": "Your assistant cannot store its data",
    "row": "T2-chat-turn-15",
    "title": "{brand} cannot store its data",
    "reason": "The storage {brand} uses is full, locked or damaged. Support must fix it.",
    "memberSteps": [
      "Report this problem to support."
    ],
    "adminSteps": [
      "Report this problem to support."
    ],
    "passOn": "The assistant cannot use its storage. Check free space and health.",
    "side": "jarvis",
    "tone": "fix",
    "retryable": false,
    "status": false,
    "support": true
  },
  {
    "code": "runtime-setup",
    "pattern": "\\benoent\\b|cannot find module|module not found|pairing required|device.{0,80}(pairing|signature).{0,80}invalid|no auth profiles|agent_url not set|mechanism_a pairing|request_chat_pairing|pair_chat_device|chat device pairing (?:request )?failed.{0,200}(?:\\b40[123]\\b|unauthori|forbidden|payment|suspend)",
    "headline": "Your assistant is not fully set up",
    "row": "T2-chat-turn-16",
    "title": "{brand} is not fully set up",
    "reason": "A setting or sign-in that {brand} needs to start is missing. Support can say which one.",
    "memberSteps": [
      "Report this problem to support."
    ],
    "adminSteps": [
      "Report this problem to support."
    ],
    "passOn": "The assistant says its setup is incomplete. Check and repair it.",
    "side": "jarvis",
    "tone": "fix",
    "retryable": false,
    "status": false,
    "support": true
  },
  {
    "code": "session-reset",
    "pattern": "\\bcli_live_session_(changed|missing)\\b|live session is no longer reusable",
    "headline": "Reply stopped by a model reset",
    "row": "T2-chat-turn-17",
    "title": "Reply stopped by a model reset",
    "reason": "{brand} reset the AI model while answering, often after you switch models.",
    "memberSteps": [
      "Try again."
    ],
    "adminSteps": [
      "Try again."
    ],
    "passOn": "",
    "side": "jarvis",
    "tone": "wait",
    "retryable": true,
    "status": false
  },
  {
    "code": "unreachable",
    "pattern": "ws open failed|\\bunreachable\\b|connection timed out|unavailable during (?:gateway )?startup|chat device pairing (?:request )?failed",
    "headline": "Your assistant cannot reach its AI service",
    "row": "T2-chat-turn-18",
    "title": "{brand} cannot reach its AI service",
    "reason": "The AI service may be restarting or slow, which usually clears in a few minutes.",
    "memberSteps": [
      "Wait {minutes} minutes, then try again.",
      "If it keeps happening, report this problem to support."
    ],
    "adminSteps": [
      "Wait {minutes} minutes, then try again.",
      "If it keeps happening, report this problem to support."
    ],
    "passOn": "",
    "side": "jarvis",
    "tone": "wait",
    "retryable": true,
    "status": false,
    "support": true
  },
  {
    "code": "recovery-expired",
    "pattern": "recovery window",
    "headline": "Unsure if the request finished",
    "row": "T2-chat-turn-19",
    "title": "Unsure if the request finished",
    "reason": "{brand} could not tell if the last request finished. Some actions may already be done.",
    "memberSteps": [
      "Check this chat and your records for finished actions.",
      "Send the request again only if nothing was done."
    ],
    "adminSteps": [
      "Check this chat and your records for finished actions.",
      "Send the request again only if nothing was done."
    ],
    "passOn": "",
    "side": "jarvis",
    "tone": "fix",
    "retryable": true,
    "status": false
  },
  {
    "code": "context-limit",
    "pattern": "context[_ ](length[_ ]exceeded|overflow|window)|maximum context length|too many tokens|prompt is too long|input.{0,80}exceeds.{0,80}token",
    "headline": "Chat is too long for the AI model",
    "row": "T1-15",
    "title": "Chat is too long for {model}",
    "reason": "This chat is longer than {model} can read.",
    "memberSteps": [
      "Start a new chat with a short summary."
    ],
    "adminSteps": [
      "Start a new chat with a short summary."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "fix",
    "cause": "chat too long for {model}",
    "retryable": false,
    "status": false
  },
  {
    "code": "request-size",
    "pattern": "request[_ ]too[_ ]large|payload too large|request entity too large|(?:\\b(?:http(?:error)?|status(?:[_ ]code)?|error(?: code)?|code|api|openai|anthropic|claude|gemini|google|groq|mistral|deepseek|openrouter|xai|x\\.ai|together)\\b[\\s\\x22\\x27=:({\\[]*413\\b|^413\\b)",
    "headline": "Message is too large for the AI model",
    "row": "T1-16",
    "title": "Message is too large for {model}",
    "reason": "This message and its files are larger than {model} accepts.",
    "memberSteps": [
      "Send smaller files.",
      "Or split the request."
    ],
    "adminSteps": [
      "Send smaller files.",
      "Or split the request."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "fix",
    "cause": "message too large",
    "retryable": false,
    "status": false
  },
  {
    "code": "model-unavailable",
    "pattern": "model[_ ]not[_ ]found|unknown model|no such model|issue with the selected model|model.*(does not exist|not available|not supported|decommissioned|not allowed)",
    "headline": "The AI model is not available",
    "row": "T1-20",
    "title": "{model} is not available",
    "reason": "{provider} no longer offers {model} to this account.",
    "memberSteps": [
      "Pick another model."
    ],
    "adminSteps": [
      "Pick another model.",
      "Replace {model} in Settings > AI models."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "fix",
    "cause": "{model} not available",
    "retryable": false,
    "status": false,
    "variants": {
      "notInPlan": {
        "row": "T1-09",
        "title": "{model} is not in your plan",
        "reason": "Your {provider} plan does not include {model}.",
        "memberSteps": [
          "Pick another model."
        ],
        "adminSteps": [
          "Pick another model.",
          "Or upgrade the {provider} plan."
        ],
        "passOn": "",
        "side": "provider",
        "tone": "fix",
        "cause": "{model} not in your plan"
      }
    }
  },
  {
    "code": "billing",
    "pattern": "insufficient[_ ](quota|credit|balance|funds)|credit.{0,20}(expired|exhausted)|credit balance|out of credits|billing|payment required|(?:\\b(?:http(?:error)?|status(?:[_ ]code)?|error(?: code)?|code|api|openai|anthropic|claude|gemini|google|groq|mistral|deepseek|openrouter|xai|x\\.ai|together)\\b[\\s\\x22\\x27=:({\\[]*402\\b|^402\\b)|spend(ing)? limit",
    "headline": "Your AI provider credit has run out",
    "row": "T1-10",
    "title": "{provider} credit has run out",
    "reason": "The {provider} API account has no credit left.",
    "memberSteps": [
      "Ask your workspace admin to add {provider} credit."
    ],
    "adminSteps": [
      "Add credit on your {provider} billing page.",
      "Then try again."
    ],
    "passOn": "Our {provider} API credit ran out. Add more on its billing page.",
    "side": "provider",
    "tone": "fix",
    "cause": "credit has run out",
    "retryable": false,
    "status": false
  },
  {
    "code": "rate-limit",
    "pattern": "^(?![\\s\\S]*(?:usage[_ ]limit|\\((?:plus|pro|team|max|business|enterprise) plan\\)))(?:[\\s\\S]*?)(?:rate[_ -]?limit|too many requests|cooldown|(?:\\b(?:http(?:error)?|status(?:[_ ]code)?|error(?: code)?|code|api|openai|anthropic|claude|gemini|google|groq|mistral|deepseek|openrouter|xai|x\\.ai|together)\\b[\\s\\x22\\x27=:({\\[]*429\\b|^429\\b)|resource_exhausted)",
    "headline": "Too many requests to your AI provider",
    "row": "T1-04",
    "title": "Too many requests to {provider}",
    "reason": "{provider} got too many requests at once. It clears in about {minutes} minutes.",
    "memberSteps": [
      "Try again in {minutes} minutes."
    ],
    "adminSteps": [
      "Try again in {minutes} minutes.",
      "Add a backup model if this happens often."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "wait",
    "cause": "too many requests",
    "retryable": true,
    "status": false,
    "variants": {
      "cooldown": {
        "row": "T1-05",
        "title": "{provider} is paused for now",
        "reason": "{provider} returned errors, so {brand} pauses it for a few minutes.",
        "memberSteps": [
          "Try again in five minutes.",
          "Or pick another provider's model."
        ],
        "adminSteps": [
          "Try again in five minutes.",
          "Or pick another provider's model."
        ],
        "passOn": "",
        "side": "provider",
        "tone": "wait",
        "cause": "paused for now"
      },
      "past": {
        "row": "T1-04",
        "title": "Too many requests to {provider}",
        "reason": "{provider} got too many requests at once. That wait is over now.",
        "memberSteps": [
          "The limit has reset. Try again."
        ],
        "adminSteps": [
          "The limit has reset. Try again."
        ],
        "passOn": "",
        "side": "provider",
        "tone": "wait",
        "cause": "too many requests"
      },
      "cooldownPast": {
        "row": "T1-05",
        "title": "{provider} was paused",
        "reason": "{provider} returned errors, so {brand} paused it for a few minutes. That pause is over now.",
        "memberSteps": [
          "The pause has ended. Try again."
        ],
        "adminSteps": [
          "The pause has ended. Try again."
        ],
        "passOn": "",
        "side": "provider",
        "tone": "wait",
        "cause": "the short pause is over"
      }
    }
  },
  {
    "code": "quota",
    "pattern": "\\bquota\\b|usage[_ ]limit|\\((?:plus|pro|team|max|business|enterprise) plan\\)|usage cap|\\b(?:session|weekly|daily|monthly|hourly|5-hour|five-hour) limit\\b[^\\n]{0,80}\\bresets?\\b|\\blimit reached\\b[^\\n]{0,40}\\bresets?\\b|\\bhit your [a-z0-9 -]{0,20}\\blimit\\b",
    "headline": "AI provider usage limit reached",
    "row": "T1-01",
    "title": "{provider} usage limit reached",
    "reason": "Your {provider} {plan} plan is used up until {time}.",
    "memberSteps": [
      "Try again after {time}.",
      "Or pick another provider's model."
    ],
    "adminSteps": [
      "Try again after {time}.",
      "Add a backup model to avoid this."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "wait",
    "cause": "usage limit until {time}",
    "retryable": false,
    "status": false,
    "variants": {
      "window": {
        "row": "T1-02",
        "title": "{provider} {window} limit reached",
        "reason": "Your {provider} {window} limit is used up until {time}.",
        "memberSteps": [
          "Try again after {time}.",
          "Or pick another provider's model."
        ],
        "adminSteps": [
          "Try again after {time}.",
          "Add a backup model to avoid this."
        ],
        "passOn": "",
        "side": "provider",
        "tone": "wait",
        "cause": "{window} limit until {time}"
      },
      "noTime": {
        "row": "T1-03",
        "title": "{provider} usage limit reached",
        "reason": "Your {provider} plan is used up. {provider} gave no reset time.",
        "memberSteps": [
          "Pick another provider's model.",
          "Or ask your workspace admin for the reset time."
        ],
        "adminSteps": [
          "Check the reset time in your {provider} account.",
          "Add a backup model to avoid this."
        ],
        "passOn": "Our {provider} limit is reached. Check when it resets.",
        "side": "provider",
        "tone": "wait",
        "cause": "usage limit reached"
      },
      "past": {
        "row": "T1-01",
        "title": "{provider} usage limit reached",
        "reason": "Your {provider} {plan} plan was used up until {time}.",
        "memberSteps": [
          "The limit has reset. Try again."
        ],
        "adminSteps": [
          "The limit has reset. Try again."
        ],
        "passOn": "",
        "side": "provider",
        "tone": "wait",
        "cause": "usage limit ended at {time}"
      },
      "windowPast": {
        "row": "T1-02",
        "title": "{provider} {window} limit reached",
        "reason": "Your {provider} {window} limit was used up until {time}.",
        "memberSteps": [
          "The limit has reset. Try again."
        ],
        "adminSteps": [
          "The limit has reset. Try again."
        ],
        "passOn": "",
        "side": "provider",
        "tone": "wait",
        "cause": "{window} limit ended at {time}"
      }
    }
  },
  {
    "code": "authentication",
    "pattern": "authentication[_ ]error|unauthenticated|unauthori[sz]ed|invalid[_ ]api[_ ]key|incorrect api key|api key.*(invalid|expired|revoked)|token.*(expired|revoked)|invalid_grant|(?:\\b(?:http(?:error)?|status(?:[_ ]code)?|error(?: code)?|code|api|openai|anthropic|claude|gemini|google|groq|mistral|deepseek|openrouter|xai|x\\.ai|together)\\b[\\s\\x22\\x27=:({\\[]*401\\b|^401\\b)|auth_permanent|(?:auth|oauth|token)_expired|api_key_invalid|authentication failed|failed to authenticate|invalid x-api-key|no api key found|\\bhas auth issue\\b",
    "headline": "Your AI provider refused the sign-in",
    "row": "T1-07",
    "title": "{provider} refused the sign-in",
    "reason": "{provider} refused the saved sign-in once. This often clears by itself.",
    "memberSteps": [
      "Try again.",
      "Or ask your workspace admin to reconnect {provider}."
    ],
    "adminSteps": [
      "Try again.",
      "If it fails, reconnect {provider}."
    ],
    "passOn": "{provider} keeps refusing our sign-in. Reconnect it in Settings > AI models.",
    "side": "provider",
    "tone": "wait",
    "cause": "sign-in refused",
    "retryable": false,
    "status": false,
    "variants": {
      "keyRejected": {
        "row": "T1-11",
        "title": "{provider} API key was rejected",
        "reason": "{provider} did not accept the saved API key.",
        "memberSteps": [
          "Ask your workspace admin to replace the {provider} API key."
        ],
        "adminSteps": [
          "Replace the {provider} key in Settings > AI models."
        ],
        "passOn": "{provider} rejected our API key. Replace it in Settings > AI models.",
        "side": "provider",
        "tone": "fix",
        "cause": "API key rejected"
      },
      "notConnected": {
        "row": "T1-08",
        "title": "{provider} is not connected",
        "reason": "This workspace has no {provider} sign-in or API key.",
        "memberSteps": [
          "Ask your workspace admin to connect {provider}."
        ],
        "adminSteps": [
          "Connect {provider} in Settings > AI models."
        ],
        "passOn": "{provider} is not connected. Connect it in Settings > AI models.",
        "side": "setup",
        "tone": "fix",
        "cause": "not connected"
      }
    }
  },
  {
    "code": "safety",
    "pattern": "content[_ ](policy|filter)|safety.*(block|reject)|blocked.*safety|prohibited_content|responsibleaipolicyviolation",
    "headline": "Your AI provider declined this request",
    "row": "T1-17",
    "title": "{provider} declined this request",
    "reason": "{provider} checked this request against its usage rules and declined it.",
    "memberSteps": [
      "Reword the request and send it again."
    ],
    "adminSteps": [
      "Reword the request and send it again."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "fix",
    "cause": "declined this request",
    "retryable": false,
    "status": false
  },
  {
    "code": "permission",
    "pattern": "permission[_ ](denied|error)|access denied|forbidden|(?:\\b(?:http(?:error)?|status(?:[_ ]code)?|error(?: code)?|code|api|openai|anthropic|claude|gemini|google|groq|mistral|deepseek|openrouter|xai|x\\.ai|together)\\b[\\s\\x22\\x27=:({\\[]*403\\b|^403\\b)",
    "headline": "Your role lacks a permission",
    "row": "T2-chat-turn-20",
    "title": "Your role lacks a permission",
    "reason": "Your role lacks access to a record, service or AI model this request needed.",
    "memberSteps": [
      "Ask your workspace admin to check your role permissions."
    ],
    "adminSteps": [
      "Check this person's role in Users.",
      "Check the model is allowed in Settings > AI models."
    ],
    "passOn": "I got an access refused answer in {brand}. Check my role.",
    "side": "erp",
    "tone": "fix",
    "cause": "access refused",
    "retryable": false,
    "status": false
  },
  {
    "code": "invalid-request",
    "pattern": "invalid[_ ]request|bad request|unsupported.*(parameter|format|image|media|file)|invalid.*(parameter|schema)|(?:\\b(?:http(?:error)?|status(?:[_ ]code)?|error(?: code)?|code|api|openai|anthropic|claude|gemini|google|groq|mistral|deepseek|openrouter|xai|x\\.ai|together)\\b[\\s\\x22\\x27=:({\\[]*(400|415|422)\\b|^(400|415|422)\\b)",
    "headline": "The AI model cannot use this chat",
    "row": "T1-18",
    "title": "{model} cannot use this chat",
    "reason": "{model} cannot read part of this chat. A new chat avoids it.",
    "memberSteps": [
      "Start a new chat.",
      "Or pick another model."
    ],
    "adminSteps": [
      "Start a new chat.",
      "Or pick another model."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "fix",
    "cause": "cannot read this chat",
    "retryable": false,
    "status": false,
    "support": true
  },
  {
    "code": "service-unavailable",
    "pattern": "overload|service[_ ]unavailable|temporarily unavailable|high demand|(?:\\b(?:http(?:error)?|status(?:[_ ]code)?|error(?: code)?|code|api|openai|anthropic|claude|gemini|google|groq|mistral|deepseek|openrouter|xai|x\\.ai|together)\\b[\\s\\x22\\x27=:({\\[]*(500|502|503|529)\\b|^(500|502|503|529)\\b)|internal server error|bad gateway|server_error|no endpoints found",
    "headline": "Your AI provider is having problems",
    "row": "T1-12",
    "title": "{provider} is having problems",
    "reason": "{provider} is not answering. The problem is on its side, not yours.",
    "memberSteps": [
      "Try again in a few minutes.",
      "Or pick another provider's model."
    ],
    "adminSteps": [
      "Try again in a few minutes.",
      "Or pick another provider's model."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "wait",
    "cause": "not answering",
    "retryable": true,
    "status": true,
    "variants": {
      "noProvider": {
        "row": "T1-12",
        "title": "No answer came back",
        "reason": "An error came back instead of an answer, and it does not say from which side.",
        "memberSteps": [
          "Try again in a few minutes."
        ],
        "adminSteps": [
          "Try again in a few minutes."
        ],
        "passOn": "",
        "side": "unknown",
        "tone": "wait",
        "cause": "no answer came back"
      }
    }
  },
  {
    "code": "timeout",
    "pattern": "^(?![\\s\\S]*(?:network connection error|connection error\\.))[\\s\\S]*?(?:timed out|timeout|deadline|(?:\\b(?:http(?:error)?|status(?:[_ ]code)?|error(?: code)?|code|api|openai|anthropic|claude|gemini|google|groq|mistral|deepseek|openrouter|xai|x\\.ai|together)\\b[\\s\\x22\\x27=:({\\[]*(408|504)\\b|^(408|504)\\b))",
    "headline": "Your AI provider did not answer in time",
    "row": "T1-13",
    "title": "{provider} did not answer in time",
    "reason": "{provider} took too long, so {brand} stopped waiting.",
    "memberSteps": [
      "Try again.",
      "Or split a large request into smaller parts."
    ],
    "adminSteps": [
      "Try again.",
      "Or split a large request into smaller parts."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "wait",
    "cause": "did not answer in time",
    "retryable": true,
    "status": true,
    "variants": {
      "noProvider": {
        "row": "T1-13",
        "title": "The reply timed out",
        "reason": "No answer came back in time, so {brand} stopped waiting.",
        "memberSteps": [
          "Try again.",
          "Or split a large request into smaller parts."
        ],
        "adminSteps": [
          "Try again.",
          "Or split a large request into smaller parts."
        ],
        "passOn": "",
        "side": "unknown",
        "tone": "wait",
        "cause": "timed out"
      }
    }
  },
  {
    "code": "connection",
    "pattern": "\\b(econnreset|econnrefused|enotfound|eai_again|etimedout)\\b|failed to fetch|socket hang up|certificate.*(expired|invalid)|tls handshake|^\\W*connection error\\b|:\\s*connection error\\.",
    "headline": "Connection to your AI provider dropped",
    "row": "T1-14",
    "title": "Connection to {provider} dropped",
    "reason": "The connection to {provider} dropped for a moment.",
    "memberSteps": [
      "Try again."
    ],
    "adminSteps": [
      "Try again."
    ],
    "passOn": "",
    "side": "other",
    "tone": "wait",
    "cause": "connection dropped",
    "retryable": true,
    "status": true
  },
  {
    "code": "not-found",
    "pattern": "not[_ ]found|(?:\\b(?:http(?:error)?|status(?:[_ ]code)?|error(?: code)?|code|api|openai|anthropic|claude|gemini|google|groq|mistral|deepseek|openrouter|xai|x\\.ai|together)\\b[\\s\\x22\\x27=:({\\[]*404\\b|^404\\b)",
    "headline": "A record or file is missing",
    "row": "T2-chat-turn-21",
    "title": "A record or file is missing",
    "reason": "A record, file or model named in your message no longer exists.",
    "memberSteps": [
      "Check the name in your message is right.",
      "Then send it again."
    ],
    "adminSteps": [
      "Check the name in your message is right.",
      "Then send it again."
    ],
    "passOn": "",
    "side": "erp",
    "tone": "fix",
    "cause": "record or file missing",
    "retryable": false,
    "status": false
  },
  {
    "code": "empty-reply-tools",
    "pattern": "could(?:n.?t| not) generate a (?:response|reply)[\\s\\S]{0,300}tool actions may have already been executed",
    "headline": "The AI model sent an empty reply after running actions",
    "row": "(new)",
    "title": "{model} sent an empty reply",
    "reason": "{model} ran actions, then answered with no text. Some actions may be done.",
    "memberSteps": [
      "Check this chat for finished actions.",
      "Send again only if nothing was done."
    ],
    "adminSteps": [
      "Check this chat for finished actions.",
      "Send again only if nothing was done."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "fix",
    "cause": "empty reply after actions",
    "retryable": true,
    "status": false
  },
  {
    "code": "empty-reply",
    "pattern": "could(?:n.?t| not) generate a (?:response|reply)",
    "headline": "The AI model sent an empty reply",
    "row": "T1-19",
    "title": "{model} sent an empty reply",
    "reason": "{model} answered with no text. This is usually a one-time problem.",
    "memberSteps": [
      "Try again."
    ],
    "adminSteps": [
      "Try again."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "wait",
    "cause": "empty reply",
    "retryable": true,
    "status": false
  },
  {
    "code": "provider",
    "pattern": "(?!)",
    "headline": "Your AI provider is having problems",
    "row": "T1-12",
    "title": "{provider} is having problems",
    "reason": "{provider} is not answering. The problem is on its side, not yours.",
    "memberSteps": [
      "Try again in a few minutes.",
      "Or pick another provider's model."
    ],
    "adminSteps": [
      "Try again in a few minutes.",
      "Or pick another provider's model."
    ],
    "passOn": "",
    "side": "provider",
    "tone": "wait",
    "cause": "not answering",
    "retryable": false,
    "status": false,
    "variants": {
      "noProvider": {
        "row": "T1-12",
        "title": "No answer came back",
        "reason": "An error came back instead of an answer, and it does not say from which side.",
        "memberSteps": [
          "Try again in a few minutes."
        ],
        "adminSteps": [
          "Try again in a few minutes."
        ],
        "passOn": "",
        "side": "unknown",
        "tone": "wait",
        "cause": "no answer came back"
      }
    }
  },
  {
    "code": "gateway",
    "pattern": "(?!)",
    "headline": "Your assistant stopped the reply early",
    "row": "T1-23",
    "title": "{brand} stopped the reply early",
    "reason": "{brand} failed while answering and kept no reason. The fault is on our side.",
    "memberSteps": [
      "Try again once.",
      "If it fails again, report the problem."
    ],
    "adminSteps": [
      "Try again once.",
      "If it fails again, report the problem."
    ],
    "passOn": "",
    "side": "jarvis",
    "tone": "fix",
    "retryable": true,
    "status": false,
    "support": true,
    "variants": {
      "providerText": {
        "row": "T1-22",
        "title": "{provider} sent a new failure message",
        "reason": "{provider} reported: \"{provider_text}\"",
        "memberSteps": [
          "Try again once.",
          "If it fails again, report the problem."
        ],
        "adminSteps": [
          "Try again once.",
          "If it fails again, report the problem."
        ],
        "passOn": "",
        "side": "provider",
        "tone": "fix",
        "cause": "sent a new failure message",
        "reasonHidden": "The message is saved for support."
      },
      "unsortedText": {
        "row": "T1-24",
        "title": "The reply stopped with this message",
        "reason": "\"{provider_text}\"",
        "memberSteps": [
          "Try again once.",
          "If it fails again, report the problem."
        ],
        "adminSteps": [
          "Try again once.",
          "If it fails again, report the problem."
        ],
        "passOn": "",
        "side": "unknown",
        "tone": "fix",
        "reasonHidden": "The message is saved for support."
      },
      "connectorText": {
        "row": "(new) connector text",
        "title": "{connector} connector failed",
        "reason": "{connector} reported: \"{provider_text}\"",
        "reasonHidden": "The message is saved for support.",
        "memberSteps": [
          "Try again once.",
          "If it fails again, report the problem."
        ],
        "adminSteps": [
          "Try again once.",
          "If it fails again, report the problem."
        ],
        "passOn": "",
        "side": "other",
        "sideLabel": "{connector} · not {brand}",
        "tone": "fix",
        "cause": "connector failed"
      }
    }
  }
];
