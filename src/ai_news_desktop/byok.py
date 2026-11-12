"""Validate and activate desktop BYOK connections without replacing working credentials first."""

import math
from dataclasses import asdict, replace
from datetime import datetime, timezone

from .config import Connection, LLMConfig
from .credentials import delete_owned_key, resolve_key, save_key
from .llm import ProviderError, make_provider, validate_base_url
from .model_catalog import MODEL_ID
from .providers import PROVIDERS


PROFILE_FIELDS = ("provider", "model", "api_key_ref", "base_url", "request_timeout")


class ConnectionManager:
    def __init__(self, raw: dict):
        self.connections = {provider: Connection(**values) for provider, values in raw.get("connections", {}).items()
                            if provider in PROVIDERS}
        self.active = raw.get("active")
        self.operation = {}

    def migrate(self, llm: LLMConfig) -> LLMConfig:
        provider, region, override = llm.provider, "", llm.base_url
        if provider in {"qwen", "compatible"}:
            for region_id, _, endpoint in PROVIDERS["qwen"].regions:
                if override.rstrip("/") == endpoint and (provider == "qwen" or llm.model.startswith("qwen")):
                    provider, region, override = "qwen", region_id, ""
                    break
            if provider == "qwen":
                region = region or PROVIDERS[provider].default_region
        self.connections[provider] = Connection(llm.model, llm.api_key_ref, override, region, llm.request_timeout)
        self.active = provider if llm.mode == "byok" else None
        defaults = LLMConfig()
        return replace(llm, mode="disabled", **{field: getattr(defaults, field) for field in PROFILE_FIELDS})

    def state(self) -> dict:
        return {provider: {key: value for key, value in asdict(connection).items() if key != "api_key_ref"}
                for provider, connection in self.connections.items()}

    def document(self, active: str | None, connections: dict[str, Connection]) -> dict:
        return {"active": active, "connections": {provider: asdict(connection) for provider, connection in connections.items()}}

    def check_idle(self) -> None:
        if self.operation.get("status") == "running":
            raise ValueError("请等待当前连接验证完成。")

    def candidate(self, provider: str, params: dict) -> tuple[Connection, str]:
        preset = PROVIDERS[provider]
        old = self.connections.get(provider)
        if preset.legacy and not old:
            raise ValueError("此服务商仅支持已有连接。")
        previous = old or Connection(preset.default_model, "", region=preset.default_region)
        model = params.get("model", previous.model)
        region = params.get("region", previous.region) or preset.default_region
        override = params.get("base_url", previous.base_url)
        timeout = params.get("request_timeout", previous.request_timeout)
        key = params.get("api_key", "")
        if not all(isinstance(value, str) for value in (model, region, override, key)):
            raise ValueError("连接设置无效。")
        model, override, key = model.strip(), override.strip(), key.strip()
        if not MODEL_ID.fullmatch(model):
            raise ValueError("请输入有效的模型 ID。")
        if type(timeout) not in {int, float} or not math.isfinite(timeout) or not 1 <= timeout <= 120:
            raise ValueError("请求超时必须为 1–120 秒。")
        if len(key) > 2048 or any(not 33 <= ord(character) <= 126 for character in key):
            raise ValueError("API Key 格式无效。")
        override = validate_base_url(override) if override else ""
        endpoint = override or preset.endpoint(region)
        if not endpoint:
            raise ValueError("自定义连接需要填写 HTTPS Base URL。")
        preset.endpoint(region)
        if not key and (not old or region != (old.region or preset.default_region)
                        or endpoint != (old.base_url or preset.endpoint(old.region))):
            raise ValueError("首次连接或更换地址、地域时，请输入对应的 API Key。")
        return Connection(model, previous.api_key_ref, override, region, timeout), key

    def start(self, provider, params, defaults, submit, commit, usage, retire) -> dict:
        self.check_idle()
        candidate, entered_key = self.candidate(provider, params)
        old = self.connections.get(provider)
        settings = candidate.settings(provider, defaults)
        operation = {"provider": provider, "status": "running"}
        self.operation = operation

        def work():
            key = entered_key or resolve_key(settings.api_key_ref)
            if key in settings.model or key in settings.base_url or key in PROVIDERS[provider].endpoint(candidate.region):
                raise ValueError("API Key 只能填写在密钥输入框中。")
            return make_provider(replace(settings, max_output_tokens=32), api_key=key).generate(
                "Reply with the single word OK.", probe=True
            )

        def complete(response, error):
            if error:
                operation.update(status="failed", message=connection_error(error))
                return
            new_reference = None
            try:
                usage(settings, response)
                if entered_key:
                    new_reference = save_key(entered_key)
                connection = replace(candidate, api_key_ref=new_reference or candidate.api_key_ref,
                                     verified_at=datetime.now(timezone.utc).isoformat())
                commit(provider, {**self.connections, provider: connection})
            except Exception:
                if new_reference:
                    retire(new_reference)
                operation.update(status="failed", message="无法保存连接。原连接仍然有效。")
                return
            if new_reference and old:
                retire(old.api_key_ref)
            operation.update(status="complete")

        submit(work, complete)
        return dict(operation)


def connection_error(error: Exception) -> str:
    if isinstance(error, ProviderError):
        if error.status in {401, 403}:
            return "服务商拒绝访问。请检查 API Key、模型权限和地域。"
        if error.status == 429:
            return "服务商限制了请求。请检查额度或稍后再试。"
        if error.status in {400, 404}:
            return "服务商未接受该请求。请检查模型和 API 地址。"
        if error.transient:
            return "服务商暂时无法连接。请检查网络或稍后再试。"
        return "服务商没有返回可用文本。请检查模型。"
    if isinstance(error, ValueError):
        # Keep unexpected errors and values from request libraries out of IPC.
        return "无法验证 API Key 或连接设置。请检查密钥和模型。"
    return "连接验证失败。请重试。"
