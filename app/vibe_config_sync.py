"""Deep configuration integration between TradingAgents-CN host and Vibe-Trading.

The host keeps its authoritative configuration in MongoDB
(``llm_providers`` / ``system_configs``), while Vibe-Trading persists its
runtime settings in ``<VIBE_TRADING_HOME>/.env`` and reads ``os.environ``.

This module keeps the two layers aligned:

* :func:`sync_host_config_to_vibe` — after the host bridges its config to
  environment variables (startup / ``/api/config/reload``), mirror the
  effective LLM provider/model/params and data-source tokens into Vibe's
  settings store and process environment.
* :func:`apply_vibe_llm_settings_to_host` and
  :func:`apply_vibe_data_source_settings_to_host` — when Vibe's own settings
  API saves LLM / data-source settings (e.g. standalone Vibe UI), mirror the
  change back into the host's MongoDB configuration.

All helpers are best-effort: a failure in the Vibe sync must never break the
host config flow, and the reverse helpers no-op when the host modules are not
available (Vibe running standalone).
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger("app.vibe_config_sync")

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_VIBE_AGENT_DIR = _PROJECT_ROOT / "vibe" / "agent"
_DEFAULT_VIBE_HOME = _PROJECT_ROOT / "data" / "vibe-trading"
_PROVIDER_CATALOG_PATH = _VIBE_AGENT_DIR / "src" / "providers" / "llm_providers.json"

# Host provider identifier → Vibe provider identifier (only where names differ).
_HOST_TO_VIBE_PROVIDER: Dict[str, str] = {
    "google": "gemini",
    "siliconflow": "siliconflow-cn",
    "local": "ollama",
    "glm": "zhipu",
}
_VIBE_TO_HOST_PROVIDER: Dict[str, str] = {
    "gemini": "google",
    "siliconflow-cn": "siliconflow",
    "siliconflow-global": "siliconflow",
    "ollama": "local",
}


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _is_valid_secret(value: Any) -> bool:
    """Reject empty values, masked fields and example placeholders."""
    if value is None:
        return False
    text = str(value).strip()
    if not text:
        return False
    lower = text.lower()
    if lower in {"***", "none", "null", "changeme"}:
        return False
    return not (lower.startswith("your_") or lower.startswith("your-"))


def _vibe_runtime_root() -> Path:
    """Resolve the runtime root the same way Vibe's ``get_runtime_root`` does."""
    try:
        from app.vibe_integration import configure_vibe_environment

        configure_vibe_environment()
    except Exception:  # pragma: no cover - defensive
        pass
    raw = os.environ.get("VIBE_TRADING_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    return _DEFAULT_VIBE_HOME


def _load_provider_catalog() -> List[dict]:
    try:
        with _PROVIDER_CATALOG_PATH.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, list) else []
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Unable to load Vibe provider catalog: %s", exc)
        return []


def _vibe_provider_info(name: str, aliases: Iterable[str] = ()) -> Optional[dict]:
    """Resolve a host provider to its Vibe catalog entry."""
    catalog = _load_provider_catalog()
    by_name: Dict[str, dict] = {}
    for item in catalog:
        names = [str(item.get("name") or "")]
        names.extend(str(alias) for alias in (item.get("aliases") or []))
        for candidate in names:
            if candidate:
                by_name.setdefault(candidate.lower(), item)

    host_name = (name or "").strip().lower()
    candidates: List[str] = []
    if host_name:
        candidates.append(host_name)
        mapped = _HOST_TO_VIBE_PROVIDER.get(host_name)
        if mapped:
            candidates.append(mapped)
    candidates.extend(str(a).lower() for a in aliases if a)

    for candidate in candidates:
        item = by_name.get(candidate)
        if item:
            return item
    return None


def _host_provider_name(vibe_provider: str) -> str:
    name = (vibe_provider or "").strip().lower()
    return _VIBE_TO_HOST_PROVIDER.get(name, name)


def _read_host_config() -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Read the active host system config and provider records from MongoDB."""
    from pymongo import MongoClient

    from app.core.config import settings

    client = MongoClient(settings.MONGO_URI)
    try:
        db = client[settings.MONGO_DB]
        system_doc = db.system_configs.find_one(
            {"is_active": True}, sort=[("version", -1)]
        ) or {}
        providers = list(db.llm_providers.find())
    finally:
        client.close()
    return system_doc, providers


def _pick_default_llm(system_doc: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Pick the host LLM config that should drive Vibe's agent model."""
    configs = [c for c in (system_doc.get("llm_configs") or []) if isinstance(c, dict)]
    if not configs:
        return None
    system_settings = system_doc.get("system_settings") or {}
    default_provider = str(system_settings.get("default_provider") or "").strip().lower()

    def _matches(cfg: Dict[str, Any], name: Any) -> bool:
        return bool(name) and str(cfg.get("model_name") or "") == str(name)

    preferred_names = [
        system_doc.get("default_llm"),
        system_settings.get("quick_analysis_model"),
        system_settings.get("deep_analysis_model"),
    ]

    def _prefer_provider(candidates: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if default_provider:
            for cfg in candidates:
                if str(cfg.get("provider") or "").strip().lower() == default_provider:
                    return cfg
        return candidates[0] if candidates else None

    for name in preferred_names:
        if not name:
            continue
        matches = [cfg for cfg in configs if _matches(cfg, name)]
        if matches:
            picked = _prefer_provider([c for c in matches if c.get("enabled", True)]) or _prefer_provider(matches)
            if picked:
                return picked

    enabled = [cfg for cfg in configs if cfg.get("enabled", True)]
    if enabled:
        picked = _prefer_provider(enabled) or enabled[0]
        return picked
    return _prefer_provider(configs) or configs[0]


def _build_vibe_updates(
    system_doc: Dict[str, Any], providers: List[Dict[str, Any]]
) -> Dict[str, str]:
    """Translate host config into Vibe dotenv keys (only values we know)."""
    updates: Dict[str, str] = {}

    # --- LLM settings ---------------------------------------------------
    llm = _pick_default_llm(system_doc)
    if llm:
        provider_name = str(llm.get("provider") or "").strip()
        host_provider = next(
            (
                p
                for p in providers
                if str(p.get("name") or "").strip().lower() == provider_name.lower()
            ),
            None,
        )
        aliases = host_provider.get("aliases") or [] if host_provider else []
        info = _vibe_provider_info(provider_name, aliases)
        if info:
            api_key_env = info.get("api_key_env")

            # Resolve a usable API key from the host DB provider record, the LLM
            # config itself, or the bridged process environment (.env).  When the
            # host only has auto-created placeholder defaults (no real key), do
            # NOT overwrite an already-working Vibe configuration.
            candidate_key = ""
            if host_provider:
                candidate_key = str(host_provider.get("api_key") or "").strip()
            if not _is_valid_secret(candidate_key):
                candidate_key = str(llm.get("api_key") or "").strip()
            if not _is_valid_secret(candidate_key) and api_key_env:
                candidate_key = str(os.environ.get(str(api_key_env), "") or "").strip()

            if not _is_valid_secret(candidate_key) and info.get("api_key_required", True):
                logger.info(
                    "Vibe config sync: host LLM provider %r has no usable API key; "
                    "keeping existing Vibe LLM settings",
                    provider_name,
                )
            else:
                updates["LANGCHAIN_PROVIDER"] = str(info.get("name") or provider_name)
                model_name = str(llm.get("model_name") or "").strip()
                if model_name:
                    updates["LANGCHAIN_MODEL_NAME"] = model_name

                base_url = str(
                    llm.get("api_base")
                    or (host_provider or {}).get("default_base_url")
                    or info.get("default_base_url")
                    or ""
                ).strip()
                base_env = info.get("base_url_env")
                if base_env and base_url:
                    updates[str(base_env)] = base_url

                if api_key_env and _is_valid_secret(candidate_key):
                    updates[str(api_key_env)] = candidate_key

                for src_key, env_key in (
                    ("temperature", "LANGCHAIN_TEMPERATURE"),
                    ("timeout", "TIMEOUT_SECONDS"),
                    ("retry_times", "MAX_RETRIES"),
                ):
                    value = llm.get(src_key)
                    if value is not None and value != "":
                        updates[env_key] = str(value)

    # --- Data sources ---------------------------------------------------
    for ds in system_doc.get("data_source_configs") or []:
        if not isinstance(ds, dict):
            continue
        if ds.get("enabled") is False:
            continue
        ds_type = str(ds.get("type") or "").strip().lower()
        api_key = ds.get("api_key")
        if ds_type == "tushare" and _is_valid_secret(api_key):
            updates["TUSHARE_TOKEN"] = str(api_key).strip()
        elif ds_type == "finnhub" and _is_valid_secret(api_key):
            updates["FINNHUB_API_KEY"] = str(api_key).strip()

    return updates


def _fallback_write_env(path: Path, updates: Dict[str, str]) -> None:
    """Minimal dotenv upsert used only if Vibe's writer cannot be imported."""
    path.parent.mkdir(parents=True, exist_ok=True)
    existing: Dict[str, str] = {}
    lines: List[str] = []
    if path.is_file():
        lines = path.read_text(encoding="utf-8").splitlines()
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        existing[key.strip()] = value.strip()
    for key, value in updates.items():
        existing[key] = value
    content = "\n".join(f"{k}={v}" for k, v in sorted(existing.items())) + "\n"
    path.write_text(content, encoding="utf-8")


def _persist_vibe_updates(updates: Dict[str, str]) -> List[str]:
    """Write *updates* into Vibe's settings store and apply them to the process."""
    if not updates:
        return []
    runtime_root = _vibe_runtime_root()
    runtime_root.mkdir(parents=True, exist_ok=True)
    env_path = runtime_root / ".env"

    written = False
    try:
        from src.providers.settings import SettingsStore

        store = SettingsStore(
            path=env_path,
            legacy=_VIBE_AGENT_DIR / ".env",
            example=_VIBE_AGENT_DIR / ".env.example",
        )
        store.persist(updates, apply=False)
        written = True
    except Exception as exc:
        logger.debug("Vibe SettingsStore unavailable, using fallback writer: %s", exc)

    if not written:
        try:
            from src.config.dotenv import _write_env_values

            _write_env_values(env_path, updates)
            written = True
        except Exception as exc:
            logger.debug("Vibe dotenv writer unavailable, using fallback writer: %s", exc)

    if not written:
        _fallback_write_env(env_path, updates)

    for key, value in updates.items():
        if value:
            os.environ[key] = str(value)

    try:
        from src.config.accessor import reset_env_config

        reset_env_config()
    except Exception:  # pragma: no cover - defensive
        pass

    return sorted(updates)


def sync_host_config_to_vibe() -> Dict[str, Any]:
    """Mirror the host's effective LLM/data-source config into Vibe settings."""
    try:
        system_doc, providers = _read_host_config()
        updates = _build_vibe_updates(system_doc, providers)
        if not updates:
            logger.info("Vibe config sync: no overlapping host config to mirror")
            return {"synced": False, "keys": []}
        keys = _persist_vibe_updates(updates)
        logger.info(
            "Vibe config sync: mirrored host config to Vibe settings (%s)",
            ", ".join(keys),
        )
        return {"synced": True, "keys": keys}
    except Exception as exc:
        logger.warning("Vibe config sync failed: %s", exc)
        return {"synced": False, "keys": [], "error": str(exc)}


# ---------------------------------------------------------------------------
# Vibe → host (MongoDB) mirroring
# ---------------------------------------------------------------------------


def _get_active_system_doc(db: Any) -> Optional[Dict[str, Any]]:
    return db.system_configs.find_one({"is_active": True}, sort=[("version", -1)])


def _default_system_doc() -> Dict[str, Any]:
    now = _now()
    return {
        "config_name": "默认配置",
        "config_type": "system",
        "llm_configs": [],
        "default_llm": None,
        "data_source_configs": [],
        "default_data_source": None,
        "database_configs": [],
        "system_settings": {},
        "created_at": now,
        "updated_at": now,
        "version": 1,
        "is_active": True,
    }


def _bump_system_doc(db: Any, doc: Dict[str, Any], updates: Dict[str, Any]) -> None:
    updates = dict(updates)
    updates["updated_at"] = _now()
    updates["version"] = int(doc.get("version") or 1) + 1
    db.system_configs.update_one({"_id": doc["_id"]}, {"$set": updates})


def _invalidate_host_config_cache() -> None:
    try:
        from app.services.config_provider import provider as config_provider

        config_provider.invalidate()
    except Exception:  # pragma: no cover - defensive
        pass


def _find_host_provider(db: Any, provider_name: str) -> Optional[Dict[str, Any]]:
    if not provider_name:
        return None
    doc = db.llm_providers.find_one(
        {"name": {"$regex": f"^{re.escape(provider_name)}$", "$options": "i"}}
    )
    if doc:
        return doc
    # Also match provider aliases stored inside host provider records.
    for candidate in db.llm_providers.find():
        aliases = [str(a).lower() for a in (candidate.get("aliases") or [])]
        if provider_name.lower() in aliases:
            return candidate
    return None


def apply_vibe_llm_settings_to_host(payload: Dict[str, Any]) -> bool:
    """Mirror a Vibe LLM settings save into the host MongoDB config."""
    provider_raw = str(payload.get("provider") or "").strip()
    model_name = str(payload.get("model_name") or "").strip()
    if not provider_raw or not model_name:
        return False
    provider_name = _host_provider_name(provider_raw)

    from pymongo import MongoClient

    from app.core.config import settings

    client = MongoClient(settings.MONGO_URI)
    try:
        db = client[settings.MONGO_DB]
        doc = _get_active_system_doc(db)
        created_doc = False
        if doc is None:
            doc = _default_system_doc()
            result = db.system_configs.insert_one(doc)
            doc["_id"] = result.inserted_id
            created_doc = True

        now = _now()

        # 1) Provider record / API key.
        api_key = payload.get("api_key")
        clear_api_key = bool(payload.get("clear_api_key"))
        base_url = str(payload.get("base_url") or "").strip()
        provider_doc = _find_host_provider(db, provider_name)
        if provider_doc is None and (clear_api_key or _is_valid_secret(api_key) or base_url):
            new_provider = {
                "name": provider_name,
                "display_name": provider_raw.title() if provider_name == provider_raw.lower() else provider_raw,
                "description": "由 Vibe-Trading 设置同步",
                "is_active": True,
                "supported_features": [],
                "default_base_url": base_url or None,
                "api_key": None,
                "aliases": [provider_raw] if provider_raw.lower() != provider_name else [],
                "extra_config": {},
                "is_aggregator": False,
                "created_at": now,
                "updated_at": now,
            }
            if _is_valid_secret(api_key):
                new_provider["api_key"] = str(api_key).strip()
            result = db.llm_providers.insert_one(new_provider)
            new_provider["_id"] = result.inserted_id
            provider_doc = new_provider
        elif provider_doc is not None:
            provider_updates: Dict[str, Any] = {"updated_at": now}
            if clear_api_key:
                provider_updates["api_key"] = None
            elif _is_valid_secret(api_key):
                provider_updates["api_key"] = str(api_key).strip()
            if base_url:
                provider_updates["default_base_url"] = base_url
            db.llm_providers.update_one(
                {"_id": provider_doc["_id"]}, {"$set": provider_updates}
            )

        # 2) LLM config entry (provider + model).
        llm_configs = [dict(item) for item in (doc.get("llm_configs") or []) if isinstance(item, dict)]
        matched: Optional[Dict[str, Any]] = None
        for item in llm_configs:
            same_provider = str(item.get("provider") or "").strip().lower() in {
                provider_name.lower(),
                provider_raw.lower(),
            }
            if same_provider and str(item.get("model_name") or "") == model_name:
                matched = item
                break

        temperature = payload.get("temperature")
        timeout_seconds = payload.get("timeout_seconds")
        max_retries = payload.get("max_retries")
        if matched is not None:
            if temperature is not None:
                matched["temperature"] = float(temperature)
            if timeout_seconds is not None:
                matched["timeout"] = int(timeout_seconds)
            if max_retries is not None:
                matched["retry_times"] = int(max_retries)
            if base_url:
                matched["api_base"] = base_url
            matched["updated_at"] = now
            matched.pop("_id", None)
        else:
            llm_configs.append(
                {
                    "provider": provider_name,
                    "model_name": model_name,
                    "model_display_name": model_name,
                    "api_key": None,
                    "api_base": base_url or "",
                    "max_tokens": 4000,
                    "temperature": float(temperature) if temperature is not None else 0.7,
                    "timeout": int(timeout_seconds) if timeout_seconds is not None else 180,
                    "retry_times": int(max_retries) if max_retries is not None else 3,
                    "enabled": True,
                    "description": "由 Vibe-Trading 设置同步",
                    "priority": 0,
                    "capability_level": 2,
                    "suitable_roles": ["both"],
                    "features": [],
                    "recommended_depths": ["快速", "基础", "标准"],
                    "created_at": now,
                    "updated_at": now,
                }
            )

        system_settings = dict(doc.get("system_settings") or {})
        system_settings["default_provider"] = provider_name
        if not system_settings.get("quick_analysis_model"):
            system_settings["quick_analysis_model"] = model_name
        if not system_settings.get("deep_analysis_model"):
            system_settings["deep_analysis_model"] = model_name

        _bump_system_doc(
            db,
            doc,
            {
                "llm_configs": llm_configs,
                "default_llm": model_name,
                "system_settings": system_settings,
            },
        )
        _invalidate_host_config_cache()
        logger.info(
            "Vibe→host sync: LLM settings mirrored (%s / %s)%s",
            provider_name,
            model_name,
            " [new config]" if created_doc else "",
        )
        return True
    except Exception as exc:
        logger.warning("Failed to mirror Vibe LLM settings into host config: %s", exc)
        return False
    finally:
        client.close()


def apply_vibe_data_source_settings_to_host(payload: Dict[str, Any]) -> bool:
    """Mirror a Vibe data-source settings save into the host MongoDB config."""
    token = payload.get("tushare_token")
    clear_token = bool(payload.get("clear_tushare_token"))
    if not token and not clear_token:
        return False

    from pymongo import MongoClient

    from app.core.config import settings

    client = MongoClient(settings.MONGO_URI)
    try:
        db = client[settings.MONGO_DB]
        doc = _get_active_system_doc(db)
        if doc is None:
            doc = _default_system_doc()
            result = db.system_configs.insert_one(doc)
            doc["_id"] = result.inserted_id

        now = _now()
        data_sources = [dict(item) for item in (doc.get("data_source_configs") or []) if isinstance(item, dict)]
        matched = next(
            (item for item in data_sources if str(item.get("type") or "").lower() == "tushare"),
            None,
        )
        new_key = None if clear_token else (str(token).strip() if _is_valid_secret(token) else None)
        if matched is None and new_key:
            data_sources.append(
                {
                    "name": "Tushare",
                    "type": "tushare",
                    "api_key": new_key,
                    "api_secret": None,
                    "endpoint": "http://api.tushare.pro",
                    "timeout": 30,
                    "rate_limit": 200,
                    "enabled": True,
                    "priority": 2,
                    "config_params": {},
                    "description": "由 Vibe-Trading 设置同步",
                    "market_categories": [],
                    "is_free": False,
                    "display_name": "Tushare",
                    "provider": "tushare",
                    "created_at": now,
                    "updated_at": now,
                }
            )
        elif matched is not None:
            if clear_token:
                matched["api_key"] = None
            elif new_key:
                matched["api_key"] = new_key
            matched["updated_at"] = now
            matched.pop("_id", None)

        _bump_system_doc(db, doc, {"data_source_configs": data_sources})
        _invalidate_host_config_cache()
        logger.info("Vibe→host sync: Tushare token %s", "cleared" if clear_token else "updated")
        return True
    except Exception as exc:
        logger.warning("Failed to mirror Vibe data-source settings into host config: %s", exc)
        return False
    finally:
        client.close()


__all__ = [
    "sync_host_config_to_vibe",
    "apply_vibe_llm_settings_to_host",
    "apply_vibe_data_source_settings_to_host",
]
