"""Provider-specific model discovery and last successful desktop snapshots."""

import json
import re
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from .config import Connection, LLMConfig, atomic_json
from .llm import ProviderError, make_provider
from .providers import Model, PROVIDERS, VERIFIED_AT


MODEL_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./:+-]{0,199}")
NON_CHAT = re.compile(r"audio|tts|realtime|transcri|embedding|image|video|search|codex|moderation|live|computer-use|robotics")
MAX_PAGES = 8


def discover_models(settings: LLMConfig) -> list[dict]:
    client = make_provider(settings)
    protocol = PROVIDERS[settings.provider].discovery
    path = "/models/user" if protocol == "openrouter" else "/models"
    params = {"limit": 100} if protocol == "anthropic" else {"pageSize": 100} if protocol == "gemini" else {}
    recommended = {model.id: model for model in PROVIDERS[settings.provider].models}
    models = {}
    cursors = set()
    for _ in range(MAX_PAGES):
        payload = client.request("GET", path, params=params)
        entries = payload.get("models" if protocol == "gemini" else "data")
        if not isinstance(entries, list):
            raise ProviderError("invalid model list")
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            model = listed_model(protocol, entry, recommended)
            if model and client.api_key not in model.id and client.api_key not in model.name:
                models[model.id] = asdict(model)
        if protocol == "anthropic" and payload.get("has_more"):
            cursor_field, cursor = "after_id", payload.get("last_id")
        elif protocol == "gemini" and payload.get("nextPageToken"):
            cursor_field, cursor = "pageToken", payload["nextPageToken"]
        else:
            if not models:
                raise ProviderError("no text models were returned")
            ordered_ids = [key for key in recommended if key in models]
            ordered_ids.extend(sorted(models.keys() - recommended.keys()))
            return [models[model_id] for model_id in ordered_ids]
        if not isinstance(cursor, str) or not cursor or cursor in cursors or client.api_key in cursor:
            raise ProviderError("invalid model list pagination")
        cursors.add(cursor)
        params[cursor_field] = cursor
    raise ProviderError("model list exceeded the pagination limit")


def listed_model(protocol: str, entry: dict, recommended: dict) -> Model | None:
    model_id = entry.get("name" if protocol == "gemini" else "id")
    if not isinstance(model_id, str):
        return None
    if protocol == "gemini":
        model_id = model_id.removeprefix("models/")
    if not MODEL_ID.fullmatch(model_id):
        return None
    capabilities = ["text"]
    if protocol == "openrouter":
        architecture = entry.get("architecture") or {}
        if (not isinstance(architecture, dict) or "text" not in (architecture.get("input_modalities") or [])
                or "text" not in (architecture.get("output_modalities") or [])):
            return None
        supported = entry.get("supported_parameters") or []
        capabilities += [name for param, name in (("reasoning", "reasoning"), ("structured_outputs", "structured"))
                         if param in supported]
    elif protocol == "gemini":
        if ("generateContent" not in (entry.get("supportedGenerationMethods") or [])
                or not model_id.startswith("gemini-") or NON_CHAT.search(model_id)):
            return None
        if entry.get("thinking"):
            capabilities.append("reasoning")
    elif protocol == "anthropic":
        if not model_id.startswith("claude-") or entry.get("lifecycle") in {"deprecated", "retired"}:
            return None
        supported = entry.get("capabilities") or {}
        capabilities += [name for param, name in (("thinking", "reasoning"), ("structured_outputs", "structured"))
                         if supported.get(param, {}).get("supported")]
    elif protocol == "openai":
        # This endpoint does not declare modalities or supported generation endpoints.
        if (not re.match(r"^(?:gpt-[3456](?:[.0-9-]|$)|o[134](?:-|$)|chatgpt-4o-)", model_id)
                or NON_CHAT.search(model_id) or re.search(r"-pro(?:-|$)", model_id)):
            return None
    elif protocol == "deepseek":
        inputs, outputs = entry.get("input_modalities"), entry.get("output_modalities")
        if isinstance(inputs, list) and "text" not in inputs:
            return None
        if isinstance(outputs, list):
            if "text" not in outputs:
                return None
        elif model_id not in recommended and model_id not in {"deepseek-chat", "deepseek-reasoner"}:
            return None
    if model_id in recommended:
        return recommended[model_id]
    label = entry.get("displayName" if protocol == "gemini" else "display_name" if protocol == "anthropic" else "name")
    if not isinstance(label, str) or not label.strip() or protocol == "gemini" and label.startswith("models/"):
        label = model_id
    return Model(model_id, label.strip()[:120], "", "官方 API 返回的文本模型", tuple(capabilities))


class ModelCatalog:
    def __init__(self, path: Path):
        self.path = path
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            self.snapshots = {key: value for key, value in loaded.items() if isinstance(value, dict)
                              and isinstance(value.get("models"), list)
                              and isinstance(value.get("synced_at"), str)} if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            self.snapshots = {}
        self.jobs = {}

    def available(self, provider: str, connection: Connection | None) -> bool:
        preset = PROVIDERS[provider]
        return bool(preset.discovery and connection and
                    (not connection.base_url or connection.base_url == preset.endpoint(connection.region)))

    def view(self, provider: str, connection: Connection | None) -> dict:
        preset = PROVIDERS[provider]
        available = self.available(provider, connection)
        scope = self.scope(provider, connection) if available else None
        snapshot = self.snapshots.get(provider, {})
        cached = snapshot.get("scope") == scope and isinstance(snapshot.get("models"), list)
        job = self.jobs.get(provider, {}) if available else {}
        return {
            "models": snapshot["models"] if cached else [asdict(model) for model in preset.models],
            "source": ("cache" if job.get("error") or not job.get("synced") else "official") if cached else "preset",
            "synced_at": snapshot["synced_at"] if cached else None,
            "verified_at": VERIFIED_AT if preset.models else None,
            "can_refresh": available,
            "loading": job.get("loading", False),
            "error": job.get("error"),
        }

    def begin(self, provider: str, connection: Connection | None, defaults: LLMConfig, submit, *, manual: bool) -> None:
        if not self.available(provider, connection):
            return
        scope = self.scope(provider, connection)
        job = self.jobs.setdefault(provider, {})
        snapshot = self.snapshots.get(provider, {})
        if job.get("loading") or monotonic() < job.get("retry_at", 0):
            return
        if not manual and (snapshot.get("scope") == scope or job.get("error")):
            return
        job.update(loading=True, error=None)

        def complete(models, error):
            if self.jobs.get(provider) is not job:
                return
            job["loading"] = False
            if error:
                status = getattr(error, "status", None)
                retry = getattr(error, "retry_after", None)
                if status == 429:
                    job["retry_at"] = monotonic() + max(1, retry if retry is not None else 30)
                job["error"] = ("模型目录同步频率受限，请稍后重试。" if status == 429 else
                                "无法同步官方模型目录，已保留可用列表。")
                return
            timestamp = datetime.now(timezone.utc).isoformat()
            self.snapshots[provider] = {"scope": scope, "models": models, "synced_at": timestamp}
            job["synced"] = True
            try:
                atomic_json(self.path, self.snapshots)
            except OSError:
                job["error"] = "已同步模型，但无法保存到本地缓存。"

        submit(lambda: discover_models(connection.settings(provider, defaults)), complete)

    def scope(self, provider: str, connection: Connection) -> list[str]:
        return [connection.api_key_ref, PROVIDERS[provider].endpoint(connection.region)]

    def forget(self, provider: str) -> None:
        self.jobs.pop(provider, None)
        if self.snapshots.pop(provider, None) is not None:
            try:
                atomic_json(self.path, self.snapshots)
            except OSError:
                pass
