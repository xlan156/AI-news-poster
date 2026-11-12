"""Phase 7 connection, catalog, and adapter regressions with simulated providers."""

import json
from dataclasses import asdict
from datetime import datetime, timezone
from unittest.mock import Mock

import httpx
import pytest

from ai_news_desktop.config import LLMConfig, load_config
from ai_news_desktop.credentials import LEGACY_REFERENCE
from ai_news_desktop.desktop_service import DesktopService, config_json
from ai_news_desktop.ingestion import ArticleContent
from ai_news_desktop.models import NewsItem


class Vault:
    def __init__(self):
        self.entries = {}

    def set_password(self, service, user, key):
        self.entries[service, user] = key

    def get_password(self, service, user):
        return self.entries.get((service, user))

    def delete_password(self, service, user):
        del self.entries[service, user]


@pytest.fixture
def vault(monkeypatch):
    instance = Vault()
    monkeypatch.setattr("ai_news_desktop.credentials._keyring", lambda: instance)
    return instance


def http(monkeypatch, handler):
    original = httpx.Client
    monkeypatch.setattr("ai_news_desktop.llm.httpx.Client",
                        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))


def settle(service):
    service.inbox.get(timeout=4)()


def configure(service, provider, **params):
    state = service.dispatch("configure_byok", {"provider": provider, **params})
    assert state["status"] == "running"
    while (operation := service.dispatch("get_byok", {})["operation"])["status"] == "running":
        settle(service)
    return operation


def chat(text="OK"):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}],
                                    "usage": {"prompt_tokens": 8, "completion_tokens": 1}})


def test_byok_switch_update_and_shared_analysis(tmp_path, monkeypatch, vault, caplog):
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append((request.url.host, request.headers["Authorization"], body["model"], body))
        if request.headers["Authorization"] == "Bearer incorrect-secret":
            return httpx.Response(401, json={"error": "incorrect-secret"})
        if body["messages"][0]["content"].startswith("Reply with"):
            return chat()
        return chat('{"summary":"团队公布了新的评测方法。"}')

    http(monkeypatch, respond)
    monkeypatch.setattr("ai_news_desktop.desktop_service.fetch_article_body",
                        lambda _: ArticleContent(("New evaluation methodology " * 100,), True))
    service = DesktopService(tmp_path)
    try:
        deep = service.dispatch("get_byok_catalog", {"provider": "deepseek"})
        assert deep["source"] == "preset" and deep["models"][0]["id"] == "deepseek-flash"
        assert configure(service, "deepseek", api_key="deepseek-secret")["status"] == "complete"
        assert service.config.llm.mode == "byok"
        assert requests[-1][:3] == ("api.deepseek.com", "Bearer deepseek-secret", "deepseek-flash")
        assert requests[-1][3]["thinking"] == {"type": "disabled"}

        qwen = service.dispatch("get_byok_catalog", {"provider": "qwen"})
        assert {"qwen-plus", "qwen-flash", "qwen-max"} <= {model["id"] for model in qwen["models"]}
        assert configure(service, "qwen", region="beijing", api_key="qwen-secret")["status"] == "complete"
        assert requests[-1][:3] == ("dashscope.aliyuncs.com", "Bearer qwen-secret", "qwen-plus")
        assert requests[-1][3]["enable_thinking"] is False

        before = len(requests)
        service.dispatch("activate_byok", {"provider": "deepseek"})
        assert len(requests) == before
        assert service.config.llm.provider == "deepseek"
        disk = service.config_file.read_bytes()
        assert configure(service, "qwen", api_key="incorrect-secret")["status"] == "failed"
        assert service.config_file.read_bytes() == disk
        assert service.config.llm.provider == "deepseek"
        assert len(vault.entries) == 2

        with pytest.raises(ValueError, match="地域"):
            service.dispatch("configure_byok", {"provider": "qwen", "region": "singapore"})
        assert len(requests) == before + 1
        assert configure(service, "qwen", model="qwen-flash")["status"] == "complete"
        assert requests[-1][:3] == ("dashscope.aliyuncs.com", "Bearer qwen-secret", "qwen-flash")

        article = NewsItem("phase7", "New model", "New technical report", "Lab", "https://example.org/new",
                           datetime.now(timezone.utc))
        service.store.save_feed("https://example.org/feed", [article])
        assert service.dispatch("analyze_article", {"id": article.id})["status"] == "running"
        while service.article_jobs:
            settle(service)
        assert service.dispatch("get_article_analysis", {"id": article.id})["summary"] == "团队公布了新的评测方法。"
        assert requests[-1][:3] == ("dashscope.aliyuncs.com", "Bearer qwen-secret", "qwen-flash")

        assert configure(service, "qwen", api_key="replacement-secret")["status"] == "complete"
        assert "qwen-secret" not in vault.entries.values()
        public = json.dumps(service.dispatch("get_byok", {}))
        assert "api_key_ref" not in public
        for secret in ("deepseek-secret", "qwen-secret", "incorrect-secret", "replacement-secret"):
            assert secret not in service.config_file.read_text(encoding="utf-8")
            assert secret not in public
            assert secret not in caplog.text

        service.dispatch("save_config", {"patch": {"llm": {"mode": "free"}}})
        assert service.config.llm.mode == "free"
        assert service.config.llm.provider == "openrouter"
        assert len(service.byok.connections) == 2
        service.dispatch("activate_byok", {"provider": "qwen"})
        service.dispatch("delete_byok", {"provider": "qwen"})
        assert service.config.llm.mode == "disabled"
        assert list(vault.entries.values()) == ["deepseek-secret"]
    finally:
        service.close()


def test_legacy_compatible_qwen_migrates_existing_key_and_restart(tmp_path, vault):
    vault.set_password("AI News Desktop", "llm", "legacy-secret")
    raw = config_json(load_config())
    raw["llm"] = asdict(LLMConfig(mode="byok", provider="compatible", model="qwen-plus", api_key_ref=LEGACY_REFERENCE,
                                 base_url="https://dashscope-intl.aliyuncs.com/compatible-mode/v1", request_timeout=35,
                                 max_articles_per_day=12))
    path = tmp_path / "desktop.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    for _ in range(2):
        service = DesktopService(tmp_path)
        try:
            byok = service.dispatch("get_byok", {})
            assert byok["active"] == "qwen"
            assert byok["connections"]["qwen"]["region"] == "singapore"
            assert byok["connections"]["qwen"]["verified_at"] is None
            assert service.config.llm.api_key_ref == LEGACY_REFERENCE
            assert service.config.llm.request_timeout == 35
            assert service.config.llm.max_articles_per_day == 12
            service.dispatch("activate_byok", {"provider": "qwen"})
        finally:
            service.close()
    assert load_config(path).llm.provider == "qwen"
    migrated = json.loads(path.read_text(encoding="utf-8"))
    assert migrated["llm"]["api_key_ref"] != LEGACY_REFERENCE
    assert "legacy-secret" not in path.read_text(encoding="utf-8")


def test_disabled_legacy_paid_profile_is_saved_but_not_enabled(tmp_path, vault):
    vault.set_password("AI News Desktop", "llm", "legacy-secret")
    raw = config_json(load_config())
    raw["llm"] = asdict(LLMConfig(mode="disabled", provider="deepseek", model="deepseek-v4-pro",
                                 api_key_ref=LEGACY_REFERENCE))
    (tmp_path / "desktop.json").write_text(json.dumps(raw), encoding="utf-8")
    service = DesktopService(tmp_path)
    try:
        state = service.dispatch("get_byok", {})
        assert state["active"] is None and service.config.llm.mode == "disabled"
        assert state["connections"]["deepseek"]["model"] == "deepseek-v4-pro"
        service.dispatch("activate_byok", {"provider": "deepseek"})
        assert service.config.llm.api_key_ref == LEGACY_REFERENCE
    finally:
        service.close()


def test_model_catalog_pagination_cache_restart_and_rate_limit(tmp_path, monkeypatch, vault):
    pages = []
    offline = False

    def respond(request):
        nonlocal offline
        assert request.headers["x-goog-api-key"] == "gemini-secret"
        assert "gemini-secret" not in str(request.url)
        if request.method == "POST":
            body = json.loads(request.content)
            assert "responseMimeType" not in body["generationConfig"]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [
                {"thought": True, "text": "thinking"}, {"text": "OK"}]}}]})
        if offline:
            return httpx.Response(429, headers={"Retry-After": "90"})
        page = request.url.params.get("pageToken")
        pages.append(page)
        data = ([{"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
                 {"name": "models/gemini-image", "supportedGenerationMethods": ["generateContent"]}]
                if not page else [{"name": "models/gemini-3.1-pro-preview", "supportedGenerationMethods": ["generateContent"]},
                                  {"name": "models/gemini-secret", "supportedGenerationMethods": ["generateContent"]},
                                  {"name": "models/gemini-embed", "supportedGenerationMethods": ["embedContent"]}])
        return httpx.Response(200, json={"models": data, **({} if page else {"nextPageToken": "next"})})

    http(monkeypatch, respond)
    service = DesktopService(tmp_path)
    params = {"provider": "gemini"}
    try:
        assert configure(service, "gemini", api_key="gemini-secret")["status"] == "complete"
        assert service.dispatch("get_byok_catalog", params)["loading"]
        settle(service)
        catalog = service.dispatch("get_byok_catalog", params)
        assert pages == [None, "next"]
        assert catalog["source"] == "official"
        assert {m["id"] for m in catalog["models"]} == {"gemini-3.8-flash", "gemini-3.1-pro-preview"}
        assert "gemini-secret" not in service.model_catalog.path.read_text(encoding="utf-8")
    finally:
        service.close()

    offline = True
    restarted = DesktopService(tmp_path)
    try:
        cached = restarted.dispatch("get_byok_catalog", params)
        assert cached["source"] == "cache" and not cached["loading"]
        assert restarted.dispatch("get_byok_catalog", {**params, "refresh": True})["loading"]
        settle(restarted)
        fallback = restarted.dispatch("get_byok_catalog", {**params, "refresh": True})
        assert not fallback["loading"] and fallback["error"]
        assert fallback["models"] == cached["models"]
        assert fallback["synced_at"] == cached["synced_at"]
        assert restarted.config.llm.provider == "gemini"
    finally:
        restarted.close()


@pytest.mark.parametrize(("provider", "params", "host", "path", "header", "models", "accepted"), [
    ("openai", {}, "api.openai.com", "/v1/models", "authorization",
     [{"id": "gpt-6-luna"}, {"id": "gpt-4o-realtime-preview"}, {"id": "gpt-image-1"}], "gpt-6-luna"),
    ("deepseek", {}, "api.deepseek.com", "/models", "authorization",
     [{"id": "deepseek-v4-pro", "output_modalities": ["text"]}, {"id": "deepseek-image", "output_modalities": ["image"]}],
     "deepseek-v4-pro"),
    ("openrouter", {}, "openrouter.ai", "/api/v1/models/user", "authorization",
     [{"id": "openai/gpt-6-luna", "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]}},
      {"id": "other/image", "architecture": {"input_modalities": ["text"], "output_modalities": ["image"]}}],
     "openai/gpt-6-luna"),
])
def test_official_model_list_protocols(tmp_path, monkeypatch, vault, provider, params, host, path, header, models, accepted):
    def respond(request):
        if request.method == "POST":
            return chat()
        assert request.url.host == host and request.url.path == path
        assert request.headers[header] == "Bearer provider-secret"
        return httpx.Response(200, json={"data": models})

    http(monkeypatch, respond)
    service = DesktopService(tmp_path)
    try:
        assert configure(service, provider, api_key="provider-secret", **params)["status"] == "complete"
        assert service.dispatch("get_byok_catalog", {"provider": provider})["loading"]
        settle(service)
        result = service.dispatch("get_byok_catalog", {"provider": provider})
        assert [m["id"] for m in result["models"]] == [accepted]
    finally:
        service.close()


def test_anthropic_pagination_and_custom_https(tmp_path, monkeypatch, vault):
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.host != "api.anthropic.com":
            return chat()
        assert request.headers["x-api-key"] == "anthropic-secret"
        assert request.headers["anthropic-version"] == "2023-06-01"
        if request.method == "POST":
            assert json.loads(request.content)["model"] == "claude-sonnet-5-5"
            return httpx.Response(200, json={"content": [{"type": "text", "text": "OK"}]})
        after = request.url.params.get("after_id")
        return httpx.Response(200, json={"data": [{"id": "claude-opus-5-5" if after else "claude-sonnet-5-5"}],
                                         "has_more": not after, "last_id": "claude-sonnet-5-5"})

    http(monkeypatch, respond)
    service = DesktopService(tmp_path)
    try:
        assert configure(service, "anthropic", api_key="anthropic-secret")["status"] == "complete"
        assert service.dispatch("get_byok_catalog", {"provider": "anthropic"})["loading"]
        settle(service)
        assert [m["id"] for m in service.dispatch("get_byok_catalog", {"provider": "anthropic"})["models"]] == [
            "claude-sonnet-5-5", "claude-opus-5-5"]
        assert requests[-1].url.params["after_id"] == "claude-sonnet-5-5"
        for endpoint in ("http://gateway.example.org", "https://user:key@gateway.example.org", "https://gateway.example.org?key=x"):
            with pytest.raises(ValueError, match="HTTPS"):
                service.dispatch("configure_byok", {"provider": "compatible", "api_key": "custom-secret",
                                                    "base_url": endpoint, "model": "lab/model"})
        assert configure(service, "compatible", model="lab/model", api_key="custom-secret",
                         base_url="https://gateway.example.org/v1/")["status"] == "complete"
        assert requests[-1].url.path == "/v1/chat/completions"
        assert not service.dispatch("get_byok_catalog", {"provider": "compatible", "refresh": True})["can_refresh"]
    finally:
        service.close()


def test_atomic_config_failure_discards_only_new_credential(tmp_path, monkeypatch, vault):
    http(monkeypatch, lambda request: chat())
    service = DesktopService(tmp_path)
    try:
        assert configure(service, "deepseek", api_key="working-secret")["status"] == "complete"
        disk = service.config_file.read_bytes()
        monkeypatch.setattr("ai_news_desktop.desktop_service.atomic_json", Mock(side_effect=OSError("disk unavailable")))
        assert configure(service, "deepseek", api_key="pending-secret")["status"] == "failed"
        assert service.config_file.read_bytes() == disk
        assert list(vault.entries.values()) == ["working-secret"]
    finally:
        service.close()


def test_provider_echo_of_key_is_not_exposed(tmp_path, monkeypatch, vault, caplog):
    caplog.set_level("INFO")
    http(monkeypatch, lambda request: chat("The supplied key was echo-secret"))
    service = DesktopService(tmp_path)
    try:
        operation = configure(service, "deepseek", api_key="echo-secret")
        assert operation["status"] == "failed"
        assert "echo-secret" not in json.dumps(operation)
        assert "echo-secret" not in caplog.text
        assert not vault.entries
    finally:
        service.close()


@pytest.mark.parametrize(("provider", "model"), [("qwen", "qwen-plus"), ("openrouter", "openai/gpt-6-luna")])
def test_switch_to_free_replaces_incompatible_profile(tmp_path, vault, provider, model):
    raw = config_json(load_config())
    raw["byok"] = {"active": None, "connections": {}}
    raw["llm"] = asdict(LLMConfig(mode="disabled", provider=provider, model=model, api_key_ref=LEGACY_REFERENCE,
                                 base_url="https://gateway.example.org/v1", max_requests_per_day=12))
    (tmp_path / "desktop.json").write_text(json.dumps(raw), encoding="utf-8")
    vault.set_password("AI News Desktop", "free-openrouter", "free-key")
    service = DesktopService(tmp_path)
    try:
        saved = service.dispatch("save_config", {"patch": {"llm": {"mode": "free"}}})["llm"]
        assert (saved["mode"], saved["provider"], saved["model"]) == ("free", "openrouter", "openrouter/free")
        assert not saved["base_url"] and saved["max_requests_per_day"] == 12
        assert service.config.llm.api_key_ref == "keyring:AI News Desktop:free-openrouter"
        assert load_config(service.config_file).llm == service.config.llm
    finally:
        service.close()
