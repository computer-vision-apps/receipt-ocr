"""Pluggable field extractor adapters (deterministic, Donut, and optional schema-validated LLM)."""

from __future__ import annotations

import importlib.util
import os
from typing import Any, Literal

from backend.extractors.base import Extractor, ExtractorError, reconcile_provenance
from backend.extractors.deterministic import DeterministicExtractor
from backend.extractors.donut_extractor import DonutExtractor
from backend.extractors.llm_extractor import DEFAULT_OLLAMA_MODEL, DEFAULT_OLLAMA_URL, LlmExtractor, is_llm_enabled
from backend.model_assets import verify_donut_assets

ExtractorName = Literal["deterministic", "donut", "llm"]
EXTRACTORS: tuple[ExtractorName, ...] = ("deterministic", "donut", "llm")


def has_donut_runtime() -> bool:
    """Return True when torch and transformers are installed for local Donut inference."""
    return importlib.util.find_spec("torch") is not None and importlib.util.find_spec("transformers") is not None


def build_llm_extractor() -> LlmExtractor:
    """Construct the opt-in LLM extractor from explicit environment configuration."""
    provider_raw = os.getenv("RECEIPT_LLM_PROVIDER", "ollama")
    provider: Literal["ollama", "openai_compatible"] = (
        "openai_compatible" if provider_raw == "openai_compatible" else "ollama"
    )
    default_url = DEFAULT_OLLAMA_URL if provider == "ollama" else "https://api.openai.com/v1"
    return LlmExtractor(
        provider=provider,
        model=os.getenv("RECEIPT_LLM_MODEL", DEFAULT_OLLAMA_MODEL),
        base_url=os.getenv("RECEIPT_LLM_BASE_URL", default_url),
        api_key=os.getenv("RECEIPT_LLM_API_KEY") or None,
        allow_remote=os.getenv("RECEIPT_LLM_ALLOW_REMOTE", "0") == "1",
        use_vision=os.getenv("RECEIPT_LLM_VISION", "0") == "1",
        max_tokens=max(128, min(2048, int(os.getenv("RECEIPT_LLM_MAX_TOKENS", "768")))),
        timeout=max(2.0, min(120.0, float(os.getenv("RECEIPT_LLM_TIMEOUT", "45.0")))),
    )


def default_extractors() -> dict[str, Extractor]:
    """Create the per-service extractor registry."""
    registry: dict[str, Extractor] = {"deterministic": DeterministicExtractor()}
    if has_donut_runtime():
        registry["donut"] = DonutExtractor()
    if is_llm_enabled():
        registry["llm"] = build_llm_extractor()
    return registry


def available_extractors(registry: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Summarize extractor runtime and model readiness for capabilities and /health/ready."""
    if registry is not None and "donut" in registry and not isinstance(registry["donut"], DonutExtractor):
        donut_ready = True
        donut_status = "ready"
    elif registry is not None and "donut" not in registry:
        donut_ready = False
        donut_status = "runtime_unavailable"
    else:
        donut_info = verify_donut_assets(fast=True)
        donut_ready = bool(donut_info["ready"])
        donut_status = str(donut_info["status"])
    llm_ok = "llm" in registry if registry is not None else is_llm_enabled()
    return [
        {"id": "deterministic", "available": True, "ready": True, "status": "ready", "requiresOptIn": False},
        {"id": "donut", "available": donut_ready, "ready": donut_ready, "status": donut_status, "requiresOptIn": False},
        {
            "id": "llm",
            "available": llm_ok,
            "ready": llm_ok,
            "status": "ready" if llm_ok else "disabled",
            "requiresOptIn": True,
        },
    ]


__all__ = [
    "EXTRACTORS",
    "DeterministicExtractor",
    "DonutExtractor",
    "Extractor",
    "ExtractorError",
    "ExtractorName",
    "LlmExtractor",
    "available_extractors",
    "build_llm_extractor",
    "default_extractors",
    "has_donut_runtime",
    "is_llm_enabled",
    "reconcile_provenance",
]
