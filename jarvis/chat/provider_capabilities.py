"""Canonical LLM provider normalization and independent capability registry.

Every provider that Jarvis can configure or record usage for has independent
capabilities across recorded usage, API-equivalent pricing, API credit balance,
API key spending limits, subscription utilization, and local execution.

Support for one capability never implies support for another. Providers without
a verified, accessible programmatic balance or subscription interface must report
those capabilities as ``False`` rather than fabricating placeholder figures.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

import frappe

from jarvis.chat.gateway_ids import provider_from_gateway

_POOL_INDEX_SUFFIX_RE = re.compile(r"^([a-z0-9_]+)-(\d+)$")

# Canonical provider keys aligned with usage_dashboard.py and frontend ProviderLogo.
_PROVIDER_ALIASES: dict[str, str] = {
	"anthropic": "anthropic",
	"claude": "anthropic",
	"anthropic_cli": "anthropic",
	"claude-cli": "anthropic",
	"openai": "openai",
	"codex": "openai",
	"openai-codex": "openai",
	"chatgpt": "openai",
	"google": "google",
	"gemini": "google",
	"google gemini": "google",
	"antigravity": "google",
	"google_ai": "google",
	"xai": "xai",
	"xai grok": "xai",
	"grok": "xai",
	"deepseek": "deepseek",
	"moonshot": "moonshot",
	"moonshot (kimi)": "moonshot",
	"kimi (moonshot)": "moonshot",
	"kimi": "moonshot",
	"mistral": "mistral",
	"groq": "groq",
	"openrouter": "openrouter",
	"ollama": "ollama",
	"ollama (local)": "ollama",
	"vllm": "vllm",
	"vllm (local)": "vllm",
	"together": "together",
	"together ai": "together",
	"zai": "zai",
	"zai_coding": "zai",
	"glm / z.ai": "zai",
	"glm / z.ai (coding plan)": "zai",
	"openai_compat": "openai_compat",
	"openai-compatible": "openai_compat",
	"azure": "azure_openai",
	"azure_openai": "azure_openai",
	"bedrock": "aws_bedrock",
	"aws_bedrock": "aws_bedrock",
	"vertex": "google_vertex",
	"vertex_ai": "google_vertex",
	"google_vertex": "google_vertex",
	"fireworks": "fireworks",
	"fireworks_ai": "fireworks",
	"cohere": "cohere",
	"perplexity": "perplexity",
	"pool": "pool",
	"other": "other",
}


@dataclass(frozen=True)
class ProviderCapability:
	provider: str
	display_name: str
	supports_recorded_usage: bool = True
	supports_pricing: bool = True
	supports_api_balance: bool = False
	supports_key_limit: bool = False
	supports_account_limit: bool = False
	supports_subscription_usage: bool = False
	supports_rate_limits: bool = False
	supports_spending: bool = False
	supports_credit_expiry: bool = False
	supported_credential_types: tuple[str, ...] = ("api_key",)
	supported_units: tuple[str, ...] = ()
	supported_currencies: tuple[str, ...] = ()
	is_local: bool = False
	is_gateway: bool = False

	def to_dict(self) -> dict:
		return asdict(self)


_CAPABILITIES: dict[str, ProviderCapability] = {
	"anthropic": ProviderCapability(
		provider="anthropic",
		display_name="Claude",
		supports_subscription_usage=True,
		supports_rate_limits=True,
		supported_credential_types=("api_key", "subscription"),
		supported_units=("percent",),
	),
	"openai": ProviderCapability(
		provider="openai",
		display_name="OpenAI",
		supports_subscription_usage=True,
		supports_rate_limits=True,
		supported_credential_types=("api_key", "subscription"),
		supported_units=("percent",),
	),
	"google": ProviderCapability(
		provider="google",
		display_name="Gemini",
		supported_credential_types=("api_key",),
	),
	"openrouter": ProviderCapability(
		provider="openrouter",
		display_name="OpenRouter",
		supports_api_balance=True,
		supports_key_limit=True,
		supports_spending=True,
		supported_credential_types=("api_key",),
		supported_units=("currency",),
		supported_currencies=("USD",),
		is_gateway=True,
	),
	"deepseek": ProviderCapability(
		provider="deepseek",
		display_name="DeepSeek",
		supports_api_balance=True,
		supported_credential_types=("api_key",),
		supported_units=("currency",),
		supported_currencies=("USD", "CNY"),
	),
	"moonshot": ProviderCapability(
		provider="moonshot",
		display_name="Kimi",
		supports_api_balance=True,
		supported_credential_types=("api_key", "subscription"),
		supported_units=("currency",),
		supported_currencies=("USD", "CNY"),
	),
	"xai": ProviderCapability(
		provider="xai",
		display_name="Grok",
		supported_credential_types=("api_key", "subscription"),
	),
	"mistral": ProviderCapability(
		provider="mistral",
		display_name="Mistral",
		supported_credential_types=("api_key",),
	),
	"groq": ProviderCapability(
		provider="groq",
		display_name="Groq",
		supported_credential_types=("api_key",),
	),
	"together": ProviderCapability(
		provider="together",
		display_name="Together AI",
		supported_credential_types=("api_key",),
	),
	"zai": ProviderCapability(
		provider="zai",
		display_name="Z.ai",
		supported_credential_types=("api_key",),
	),
	"fireworks": ProviderCapability(
		provider="fireworks",
		display_name="Fireworks AI",
		supported_credential_types=("api_key",),
	),
	"cohere": ProviderCapability(
		provider="cohere",
		display_name="Cohere",
		supported_credential_types=("api_key",),
	),
	"perplexity": ProviderCapability(
		provider="perplexity",
		display_name="Perplexity",
		supported_credential_types=("api_key",),
	),
	"azure_openai": ProviderCapability(
		provider="azure_openai",
		display_name="Azure OpenAI",
		supported_credential_types=("api_key",),
	),
	"aws_bedrock": ProviderCapability(
		provider="aws_bedrock",
		display_name="AWS Bedrock",
		supported_credential_types=("api_key",),
	),
	"google_vertex": ProviderCapability(
		provider="google_vertex",
		display_name="Google Vertex AI",
		supported_credential_types=("api_key",),
	),
	"ollama": ProviderCapability(
		provider="ollama",
		display_name="Ollama",
		supports_pricing=False,
		supported_credential_types=("local", "api_key"),
		is_local=True,
	),
	"vllm": ProviderCapability(
		provider="vllm",
		display_name="vLLM",
		supports_pricing=False,
		supported_credential_types=("local", "api_key"),
		is_local=True,
	),
	"openai_compat": ProviderCapability(
		provider="openai_compat",
		display_name="OpenAI-Compatible",
		supported_credential_types=("api_key",),
	),
	"pool": ProviderCapability(
		provider="pool",
		display_name="Pool (auto)",
		supports_pricing=False,
		supported_credential_types=(),
	),
	"other": ProviderCapability(
		provider="other",
		display_name="Other",
		supports_pricing=False,
		supported_credential_types=("api_key",),
	),
}


def is_numbered_pool_api_provider(raw: str | None) -> bool:
	"""True when ``raw`` is a native-pool numbered API-key route (``<provider>-<index>``)."""
	key = (raw or "").strip().lower()
	match = _POOL_INDEX_SUFFIX_RE.match(key)
	if not match:
		return False
	base = provider_from_gateway(match.group(1))
	return (base or "").strip().lower() in _PROVIDER_ALIASES


def canonical_provider(raw: str | None) -> str:
	"""Normalize a provider id, label, or wire alias into a canonical usage key."""
	unwired = provider_from_gateway((raw or "").strip())
	key = (unwired or "").strip().lower()
	if key in _PROVIDER_ALIASES:
		return _PROVIDER_ALIASES[key]
	match = _POOL_INDEX_SUFFIX_RE.match(key)
	if match:
		base = (provider_from_gateway(match.group(1)) or "").strip().lower()
		if base in _PROVIDER_ALIASES:
			return _PROVIDER_ALIASES[base]
	return key or "other"


def get_provider_capability(provider: str | None) -> ProviderCapability:
	"""Return capability metadata for any provider (known or future/unknown)."""
	key = canonical_provider(provider)
	if key in _CAPABILITIES:
		return _CAPABILITIES[key]
	label = (provider or "").strip() or key.replace("_", " ").title()
	return ProviderCapability(
		provider=key,
		display_name=label,
		supports_recorded_usage=True,
		supports_pricing=True,
	)


def all_provider_capabilities() -> dict[str, dict]:
	"""Return serializable capability map keyed by canonical provider id."""
	return {k: v.to_dict() for k, v in _CAPABILITIES.items()}


def settings_auth_context() -> tuple[dict[str, str], dict[str, str], set[str]]:
	"""From enabled models (or legacy direct OAuth/API key) in Jarvis Settings, best-effort:
	- ``{model_id: provider}``
	- ``{provider_key: upstream}`` for subscriptions with connected credentials
	- ``set`` of canonical providers with configured API-key entries
	"""
	settings_providers: dict[str, str] = {}
	subscription_upstreams: dict[str, str] = {}
	api_key_providers: set[str] = set()
	try:
		from jarvis.jarvis.pool_serialize import _model_accounts

		settings = frappe.get_cached_doc("Jarvis Settings")
		models = settings.get("models") or []
		for m in models:
			if not getattr(m, "enabled", 1):
				continue
			mid = (getattr(m, "model", "") or "").strip()
			cred = (getattr(m, "credential_type", "api_key") or "api_key").strip()
			if cred == "subscription":
				accounts = _model_accounts(m)
				if not accounts:
					continue
				for acc in accounts:
					upstream = (
						acc.get("upstream") if hasattr(acc, "get") else getattr(acc, "upstream", "")
					) or ""
					prov = canonical_provider(upstream or getattr(m, "provider", ""))
					if mid and prov != "other" and mid not in settings_providers:
						settings_providers[mid] = prov
					if prov != "other":
						subscription_upstreams.setdefault(prov, upstream or prov)
			else:
				prov = canonical_provider(getattr(m, "provider", ""))
				if prov != "other":
					api_key_providers.add(prov)
				if mid and prov != "other":
					settings_providers.setdefault(mid, prov)

		if not models:
			auth_mode = (getattr(settings, "llm_auth_mode", "") or "").strip()
			mid = (getattr(settings, "llm_model", "") or "").strip()
			prov = canonical_provider(getattr(settings, "llm_provider", ""))
			if auth_mode in ("oauth", "subscription") and getattr(settings, "llm_oauth_connected_at", None):
				if prov != "other":
					subscription_upstreams.setdefault(prov, getattr(settings, "llm_provider", "") or prov)
					if mid:
						settings_providers.setdefault(mid, prov)
			elif auth_mode == "api_key" and mid and prov != "other":
				api_key_providers.add(prov)
				settings_providers.setdefault(mid, prov)
	except Exception:
		frappe.logger("jarvis.usage").warning("provider settings lookup failed", exc_info=True)
	return settings_providers, subscription_upstreams, api_key_providers


def settings_model_providers() -> tuple[dict[str, str], dict[str, str]]:
	"""From enabled models (or legacy direct OAuth) in Jarvis Settings, best-effort:
	- ``{model_id: provider}``
	- ``{provider_key: upstream}`` for subscriptions with connected credentials
	"""
	settings_providers, subscription_upstreams, _ = settings_auth_context()
	return settings_providers, subscription_upstreams
