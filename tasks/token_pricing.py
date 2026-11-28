"""Daily prices for the models enabled in this agent's settings.

The enabled-model list comes from ``~/.pi/agent/settings.json``; the prices
come from OpenRouter's public model catalog (per token, in USD). Both are
cached for a day so a page load does not hit the network each time.

Prices are returned per **million tokens** — that is the unit the model
catalog's fraction-of-a-cent figures read sensibly at. A missing or aliased
model shows ``None``; the caller decides how to render that.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx

#: Where pi keeps its enabled-model list.
SETTINGS_PATH = Path.home() / ".pi" / "agent" / "settings.json"

#: OpenRouter's public catalog; one row per model with per-token USD prices.
CATALOG_URL = "https://openrouter.ai/api/v1/models"

#: Cache both the catalog and the parsed selection for this long. A day is
#: enough — prices move slowly and a page load should not refresh them.
CACHE_TTL = 86400
CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "model_prices.json"

_MILLION = 1_000_000


def get_models_to_price() -> list[str]:
    """The enabled-model list from pi's settings, in order.

    Reads the raw file (the snippet the user started from) and tolerates a
    missing file by returning an empty list rather than raising.
    """
    try:
        with open(SETTINGS_PATH, "r") as f:
            j: dict[str, Any] = json.load(f)
    except (OSError, ValueError):
        return []
    return list(j.get("enabledModels") or [])


def _to_api_id(setting_id: str) -> str:
    """Strip the ``openrouter/`` provider prefix and any ``~`` alias marker."""
    return setting_id.removeprefix("openrouter/").lstrip("~")


def _load_cache() -> dict:
    try:
        with open(CACHE_PATH, "r") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict) -> None:
    CACHE_PATH.parent.mkdir(exist_ok=True)
    with open(CACHE_PATH, "w") as f:
        json.dump(cache, f)


def _fetch_catalog() -> dict[str, dict]:
    """OpenRouter's catalog, keyed by model id. Empty on failure."""
    try:
        resp = httpx.get(CATALOG_URL, timeout=20)
        resp.raise_for_status()
    except httpx.HTTPError:
        return {}
    return {m["id"]: m for m in resp.json().get("data", []) if "id" in m}


def _per_million(per_token: str | None) -> float | None:
    if per_token is None:
        return None
    try:
        return float(per_token) * _MILLION
    except (TypeError, ValueError):
        return None


def prices(refresh: bool = False) -> dict[str, dict[str, float | None]]:
    """Pricing for each enabled model, cached for a day.

    Returns ``{model_id: {"input": float|None, "output": float|None}}`` with
    prices per million tokens. ``None`` means the model is an alias or was
    not in the catalog. Pass ``refresh=True`` to ignore the cache once.
    """
    cache = _load_cache()
    fetched_at = cache.get("fetched_at", 0)
    models = get_models_to_price()
    if refresh or time.time() - fetched_at > CACHE_TTL or cache.get("models") != models:
        catalog = _fetch_catalog()
        selection = {}
        for mid in models:
            entry = catalog.get(_to_api_id(mid))
            if not entry:
                selection[mid] = {"input": None, "output": None}
                continue
            pricing = entry.get("pricing", {})
            selection[mid] = {
                "input": _per_million(pricing.get("prompt")),
                "output": _per_million(pricing.get("completion")),
            }
        _save_cache({"fetched_at": time.time(), "models": models, "prices": selection})
        return selection
    return {k: {kk: vv for kk, vv in v.items()} for k, v in cache.get("prices", {}).items()}


def last_fetched() -> float:
    """When the cache was last refreshed, 0 if never."""
    return float(_load_cache().get("fetched_at", 0))
