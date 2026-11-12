"""Private newline-delimited JSON IPC for the desktop shell. One worker owns SQLite."""

import json
import logging
import queue
import sys
import time
from concurrent.futures import Future
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Thread

import httpx

from .benchmarks import SOURCES, fetch_benchmark
from .byok import ConnectionManager, PROFILE_FIELDS
from .config import (FREE_PROVIDERS, Config, LLMConfig, atomic_json, default_db_path,
                     load_config, openrouter_free_model, parse_config)
from .credentials import delete_owned_key, resolve_key, save_key
from .analysis import Analyzer, cache_key, cached_full_article, full_article_key
from .ingestion import ArticleContent, ArticleUnavailable, FeedFetcher, article_content_key, fetch_article_body, readable_body
from .llm import make_provider
from .models import NewsItem
from .model_catalog import ModelCatalog
from .pipeline import refresh
from .providers import PROVIDERS, public_providers
from .storage import Store

log = logging.getLogger(__name__)
DATA_DIR = default_db_path().parent
CONFIG_FILE = DATA_DIR / "desktop.json"
PREFS_FILE = DATA_DIR / "preferences.json"
DEFAULT_PREFS = {"theme": "dark", "language": "zh-CN", "start_minimized": False,
                 "minimize_to_tray": True, "quiet_start": "", "quiet_end": "",
                 "daily_digest": False, "start_at_login": False}


def public_config(config: Config, prefs: dict) -> dict:
    value = asdict(config)
    value["sources"] = value.pop("feeds")
    value["notifications"] = {"categories": value.pop("notification_categories"),
                              "exclude_keywords": value.pop("exclude_keywords"),
                              "sources": value.pop("notification_sources"), "research": value.pop("research_notifications")}
    value["llm"]["has_api_key"] = config.llm.mode == "byok" or config.llm.api_key_ref.startswith("keyring:")
    value["llm"].pop("api_key_ref")
    value["preferences"] = prefs
    return value


def config_json(config: Config) -> dict:
    value = asdict(config)
    value["sources"] = value.pop("feeds")
    value["notifications"] = {"categories": value.pop("notification_categories"),
                              "exclude_keywords": value.pop("exclude_keywords"),
                              "sources": value.pop("notification_sources"), "research": value.pop("research_notifications")}
    return value


def in_quiet_hours(prefs: dict, now: datetime | None = None) -> bool:
    start, end = prefs.get("quiet_start"), prefs.get("quiet_end")
    if not start or not end or start == end:
        return False
    current = (now or datetime.now()).strftime("%H:%M")
    return start <= current < end if start < end else current >= start or current < end


class WorkerStore:
    """Marshal public Store operations back to the service's SQLite thread."""

    def __init__(self, store, inbox):
        self.store = store
        self.inbox = inbox

    def __getattr__(self, name):
        method = getattr(self.store, name)
        if name.startswith("_") or not callable(method):
            raise AttributeError(name)

        def call(*args, **kwargs):
            result = Future()

            def on_owner():
                try:
                    result.set_result(method(*args, **kwargs))
                except Exception as exc:
                    result.set_exception(exc)

            self.inbox.put(on_owner)
            return result.result()

        return call


class DesktopService:
    def __init__(self, data_dir: Path = DATA_DIR):
        self.data_dir = data_dir
        self.config_file = data_dir / "desktop.json"
        self.prefs_file = data_dir / "preferences.json"
        raw = json.loads(self.config_file.read_text(encoding="utf-8")) if self.config_file.exists() else None
        self.config = parse_config(raw) if raw is not None else load_config()
        self.byok = ConnectionManager(raw.get("byok", {}) if raw is not None else {})
        self.base_llm = LLMConfig(**raw.get("llm", {})) if raw is not None else self.config.llm
        self.model_catalog = ModelCatalog(data_dir / "byok-models.json")
        self.credential_warning = None
        if raw is not None:
            optional_urls = {"https://research.google/blog/rss/", "https://huggingface.co/blog/feed.xml",
                             "https://export.arxiv.org/api/query?search_query=cat:cs.AI&sortBy=submittedDate&sortOrder=descending&max_results=100"}
            existing = {feed.url for feed in self.config.feeds}
            additions = tuple(feed for feed in load_config().feeds if feed.url in optional_urls and feed.url not in existing)
            if additions:
                self.config = replace(self.config, feeds=self.config.feeds + additions)
        legacy = self.config.llm
        disabled_paid_profile = legacy.mode == "disabled" and (
            legacy.provider not in FREE_PROVIDERS
            or legacy.provider == "openrouter" and not openrouter_free_model(legacy.model)
        )
        if (raw is None or "byok" not in raw) and (legacy.mode == "byok" or disabled_paid_profile):
            self.base_llm = self.byok.migrate(legacy)
            active = self.byok.active
            self.config = replace(self.config, llm=self.byok.connections[active].settings(active, self.base_llm)
                                  if active else self.base_llm)
            try:
                self.commit_byok(active, self.byok.connections)
            except OSError:
                self.credential_warning = "旧连接已在本次会话载入，暂时无法保存迁移设置。"
        self.prefs = {**DEFAULT_PREFS, **(json.loads(self.prefs_file.read_text(encoding="utf-8")) if self.prefs_file.exists() else {})}
        self.store = Store(data_dir / "news.sqlite3")
        self.inbox = queue.Queue()
        self.jobs = queue.Queue()
        self.worker = None
        self.worker_store = WorkerStore(self.store, self.inbox)
        self.article_jobs = {}
        self.benchmark_jobs = {}
        self.monitoring = True
        successes = [state["last_success"] for state in self.store.source_status().values() if state["last_success"]]
        self.last_refresh = max(successes) if successes else None
        self.last_result = None
        self.refresh_state = "idle"
        self.refresh_error = ""
        self.initial_fetch = False
        self.next_refresh = datetime.now().astimezone() + timedelta(minutes=self.config.refresh_minutes)

    def close(self):
        self.jobs.put(None)
        self.store.close()

    def commit_byok(self, active, connections, *, base_llm=None):
        base_llm = base_llm or self.base_llm
        raw = config_json(replace(self.config, llm=base_llm))
        raw["byok"] = self.byok.document(active, connections)
        # Serialization normalizes the tuples used by the Config dataclass.
        validated = parse_config(json.loads(json.dumps(raw)))
        atomic_json(self.config_file, raw)
        for provider in self.byok.connections.keys() | connections.keys():
            old, new = self.byok.connections.get(provider), connections.get(provider)
            if old and (not new or (old.api_key_ref, old.base_url, old.region) != (new.api_key_ref, new.base_url, new.region)):
                self.model_catalog.forget(provider)
        self.byok.connections, self.byok.active = connections, active
        self.base_llm, self.config = base_llm, validated

    def retire_key(self, reference):
        if reference == self.base_llm.api_key_ref or any(c.api_key_ref == reference for c in self.byok.connections.values()):
            return

        def complete(_, error):
            if error:
                self.credential_warning = "旧密钥未能从系统凭据管理器删除。"

        # Any already queued article/refresh still holds its original connection snapshot.
        if self.refresh_state == "running" or any(job["status"] == "running" for job in self.article_jobs.values()):
            self.submit(lambda: delete_owned_key(reference), complete)
        else:
            try:
                delete_owned_key(reference)
            except ValueError as error:
                complete(None, error)

    def submit_byok(self, work, complete):
        def run():
            try:
                result = work()
            except Exception as exc:
                # Provider responses and request diagnostics are untrusted and may echo a key.
                self.inbox.put(lambda error=exc: complete(None, error))
            else:
                self.inbox.put(lambda: complete(result, None))

        Thread(target=run, daemon=True, name="byok-request").start()

    def byok_command(self, method, params):
        if method == "get_byok":
            return {"providers": public_providers(self.byok.connections), "connections": self.byok.state(),
                    "active": self.byok.active, "operation": dict(self.byok.operation),
                    "credential_warning": self.credential_warning}
        provider = params.get("provider")
        if not isinstance(provider, str) or provider not in PROVIDERS:
            raise ValueError("无效的服务商。")
        saved = self.byok.connections.get(provider)
        if method == "get_byok_catalog":
            self.model_catalog.begin(provider, saved, self.base_llm, self.submit_byok, manual=params.get("refresh") is True)
            return self.model_catalog.view(provider, saved)
        if method == "configure_byok":
            def usage(settings, response):
                self.store.usage_record(settings.provider, settings.model, response.input_tokens,
                                        response.output_tokens, None, "success", [])

            return self.byok.start(provider, params, self.base_llm, self.submit_byok, self.commit_byok, usage, self.retire_key)
        self.byok.check_idle()
        if not saved:
            raise ValueError("尚未保存该连接。")
        if method == "activate_byok":
            resolve_key(saved.api_key_ref)
            self.commit_byok(provider, self.byok.connections)
        else:
            connections = {key: value for key, value in self.byok.connections.items() if key != provider}
            active = self.byok.active
            base = self.base_llm
            if active == provider:
                active = None
                base = replace(base, mode="disabled")
            self.commit_byok(active, connections, base_llm=base)
            self.retire_key(saved.api_key_ref)
        self.byok.operation = {}
        return {"ok": True}

    def submit(self, work, complete):
        if self.worker is None:
            def run():
                while (job := self.jobs.get()) is not None:
                    job()

            self.worker = Thread(target=run, daemon=True, name="news-and-llm")
            self.worker.start()
        self.jobs.put(lambda: self.run_job(work, complete))

    def run_job(self, work, complete):
        try:
            result = work()
        except Exception as exc:
            log.exception("Background operation failed")
            self.inbox.put(lambda error=exc: complete(None, error))
        else:
            self.inbox.put(lambda: complete(result, None))

    def start(self):
        if self.refresh_state == "idle" and not self.store.count():
            self.run_refresh()

    def status(self):
        return {"monitoring": self.monitoring, "last_refresh": self.last_refresh,
                "next_refresh": self.next_refresh.isoformat() if self.monitoring else None,
                "last_result": self.last_result, "article_count": self.store.count(),
                "new_count": self.store.db.execute("SELECT COUNT(*) FROM articles WHERE status = 'pending'").fetchone()[0],
                "usage": {k: v for k, v in self.store.usage_summary().items() if k != "article_keys_today"},
                "source_status": self.store.source_status(), "data_dir": str(self.data_dir),
                "refresh_state": self.refresh_state, "refresh_error": self.refresh_error,
                "initial_fetch": self.initial_fetch}

    def articles(self, rows=None):
        values = []
        for row in rows if rows is not None else self.store.latest(20):
            article = dict(row)
            article["organization"] = row["organization"] or row["source"] or "未知来源"
            if row["category"] == "company_news" and row["source"].lower().startswith("arxiv"):
                article["category"] = "research"
            if self.config.llm and self.config.llm.mode != "disabled":
                item = NewsItem(row["id"], row["title"], row["summary"], row["source"], row["canonical_url"],
                                datetime.fromisoformat(row["published_at"]), row["organization"], row["category"])
                cached = self.store.cache_get(cache_key(item, self.config.llm))
                if cached:
                    try:
                        analysis = json.loads(cached)
                        article["chinese_summary"] = analysis.get("chinese_summary")
                        article["importance_score"] = analysis.get("importance_score")
                    except (ValueError, TypeError):
                        pass
            values.append(article)
        return values

    def run_refresh(self, source_url=None):
        if self.refresh_state == "running":
            return self.status()
        config = self.config
        if source_url:
            matches = tuple(feed for feed in config.feeds if feed.url == source_url)
            if not matches:
                raise ValueError("Unknown source")
            config = replace(config, feeds=tuple(replace(feed, enabled=True) for feed in matches))
        self.initial_fetch = initial = not self.store.count()
        notify = not initial and not in_quiet_hours(self.prefs)
        self.refresh_state = "running"
        self.refresh_error = ""

        def complete(result, error):
            now = datetime.now().astimezone()
            self.next_refresh = now + timedelta(minutes=self.config.refresh_minutes)
            self.refresh_state = "complete"
            self.last_result = asdict(result) if result is not None else None
            if result and result.feeds_ok:
                self.last_refresh = now.isoformat()
            if error or (result.feeds_failed and (not result.feeds_ok or (initial and not self.store.count()))):
                self.refresh_state = "failed"
                self.refresh_error = "新闻更新失败。请检查信息源状态后重试。"

        self.submit(lambda: refresh(config, self.worker_store, FeedFetcher(), notify=notify, initial=initial), complete)
        return self.status()

    def article_analysis(self, article_id: str, start: bool):
        config = self.config
        settings = config.llm
        if not settings or settings.mode == "disabled":
            return {"status": "unavailable", "reason": "disabled"}
        row = self.store.article(article_id)
        if row is None:
            raise ValueError("Unknown article")
        article = dict(row)
        key = full_article_key(article, settings, config.news_filter.language)
        cached = cached_full_article(self.store, key) if settings.cache_enabled else None
        saved_body = json.loads(self.store.cache_get(article_content_key(article)) or "null")
        if cached and saved_body and "paragraphs" in saved_body:
            body = ArticleContent(tuple(saved_body["paragraphs"]), saved_body["scoped"], saved_body["origin"])
            if cached.get("body_version") != body.version:
                cached = None
        if cached:
            return cached
        current = self.article_jobs.get(key, {"status": "idle"})
        if not start or current["status"] == "running":
            return current
        if sum(job["status"] == "running" for job in self.article_jobs.values()) >= 8:
            return {"status": "unavailable", "reason": "busy"}

        def work():
            body_key = article_content_key(article)
            saved = json.loads(self.worker_store.cache_get(body_key) or "null")
            content = None
            content_reason = None
            if saved and "paragraphs" in saved:
                content = ArticleContent(tuple(saved["paragraphs"]), saved["scoped"], saved["origin"])
            elif saved and time.time() - saved.get("failed_at", 0) < 300:
                content_reason = saved["reason"]
            try:
                if content is None and content_reason is None:
                    content = fetch_article_body(article["canonical_url"])
                    self.worker_store.cache_put_many({body_key: json.dumps(asdict(content), ensure_ascii=False)})
            except (ArticleUnavailable, ValueError, OSError, httpx.HTTPError) as exc:
                content_reason = getattr(exc, "reason", "network")
                self.worker_store.cache_put_many({body_key: json.dumps({"failed_at": time.time(), "reason": content_reason})})
            if content is None:
                if not readable_body(article["summary"]):
                    return {"status": "unavailable", "reason": "content", "content_reason": content_reason}
                content = ArticleContent((article["summary"],), False, "excerpt")
            self.inbox.put(lambda: self.article_jobs[key].update(stage="analyzing", content_origin=content.origin))
            result = Analyzer(config, self.worker_store).analyze_full(article, content)
            if content_reason:
                result = {**result, "content_reason": content_reason}
            return result

        def complete(result, error):
            if result and result["status"] == "complete" and settings.cache_enabled:
                self.article_jobs.pop(key, None)
            else:
                self.article_jobs[key] = result if not error else {"status": "failed", "reason": "response"}
            if len(self.article_jobs) > 64:
                old = next(job_key for job_key, job in self.article_jobs.items() if job["status"] != "running")
                del self.article_jobs[old]

        self.article_jobs[key] = {"status": "running", "stage": "fetching"}
        self.submit(work, complete)
        return self.article_jobs[key]

    def benchmarks(self, refresh_id=None):
        if refresh_id is not None and refresh_id not in SOURCES:
            raise ValueError("Unknown benchmark")
        results = []
        for benchmark_id, source in SOURCES.items():
            snapshot = self.store.benchmark_snapshot(benchmark_id)
            age = datetime.now(timezone.utc) - datetime.fromisoformat(snapshot["retrieved_at"]) if snapshot else None
            stale = age is None or age.total_seconds() >= self.config.benchmark_refresh_hours * 3600
            job = self.benchmark_jobs.get(benchmark_id, {})
            automatic = stale and time.monotonic() >= job.get("retry_at", 0)
            if not job.get("loading") and (benchmark_id == refresh_id or automatic):
                job = {"loading": True}
                self.benchmark_jobs[benchmark_id] = job

                def complete(result, error, job=job):
                    if not error:
                        try:
                            self.store.save_benchmark_snapshot(result)
                        except Exception:
                            log.exception("Could not persist benchmark snapshot")
                            error = True
                    job.update(loading=False, failed=bool(error), retry_at=time.monotonic() + 300)

                work = lambda benchmark_id=benchmark_id: fetch_benchmark(benchmark_id)
                Thread(target=self.run_job, args=(work, complete), daemon=True, name=benchmark_id).start()
            results.append({"id": benchmark_id, **source, "snapshot": snapshot, "stale": stale,
                            "loading": job.get("loading", False), "failed": job.get("failed", False)})
        return results

    def dispatch(self, method: str, params: dict):
        if method in {"get_byok", "get_byok_catalog", "configure_byok", "activate_byok", "delete_byok"}:
            return self.byok_command(method, params)
        if method == "get_state":
            return {"status": self.status(), "config": public_config(self.config, self.prefs),
                    "articles": self.articles(self.store.search_news(sort=self.config.default_sort, limit=20,
                        view=self.config.default_view, enabled_sources=tuple(feed.name for feed in self.config.feeds if feed.enabled),
                        quota=self.config.home_source_quota if self.config.default_view == "official" else 0)[0])}
        if method == "get_status":
            return self.status()
        if method in {"get_article_analysis", "analyze_article"}:
            return self.article_analysis(str(params["id"]), start=method == "analyze_article")
        if method == "get_benchmarks":
            return self.benchmarks(params.get("refresh_id"))
        if method == "get_news":
            search = str(params.get("search", ""))[:200]
            organization = str(params.get("organization", "all"))[:200]
            category = str(params.get("category", "all"))[:100]
            sort = str(params.get("sort", "newest"))
            view = str(params.get("view", "history"))
            if view not in {"official", "research", "history"} or sort not in {"recommended", "newest", "oldest"}:
                raise ValueError("Invalid news view or sorting")
            limit = max(1, min(int(params.get("limit", 100)), 100))
            offset = max(0, int(params.get("offset", 0)))
            rows, total = self.store.search_news(search, organization, category, sort, limit, offset,
                view=view, enabled_sources=tuple(feed.name for feed in self.config.feeds if feed.enabled))
            return {"items": self.articles(rows), "total": total,
                    "organizations": self.store.organizations()}
        if method == "test_connection":
            if not self.config.llm or self.config.llm.mode == "disabled":
                raise ValueError("AI analysis is disabled")
            if self.refresh_state == "running" or any(job["status"] == "running" for job in self.article_jobs.values()):
                raise ValueError("Wait for the active news or AI job before testing the connection")
            response = make_provider(self.config.llm).generate("Reply with the single word OK.")
            self.store.usage_record(self.config.llm.provider, self.config.llm.model,
                                    response.input_tokens, response.output_tokens, None, "success", [])
            return {"ok": bool(response.text.strip())}
        if method == "refresh":
            return self.run_refresh(params.get("source_url"))
        if method == "set_monitoring":
            self.monitoring = bool(params["enabled"])
            self.next_refresh = datetime.now().astimezone()
            return self.status()
        if method == "set_read":
            self.store.set_read(str(params["id"]), bool(params["read"]))
            return {"ok": True}
        if method == "save_config":
            raw = config_json(replace(self.config, llm=self.base_llm))
            active = self.byok.active
            patch = params.get("patch", {})
            allowed = {"refresh_minutes", "max_notifications_per_cycle", "notifications_enabled", "home_source_quota",
                       "default_view", "default_sort", "benchmark_refresh_hours", "llm", "news_filter", "notifications", "sources"}
            if not isinstance(patch, dict) or set(patch) - allowed:
                raise ValueError("Invalid configuration fields")
            llm_patch = patch.get("llm", {})
            if not isinstance(llm_patch, dict) or "api_key_ref" in llm_patch:
                raise ValueError("Invalid LLM configuration fields")
            if "mode" in llm_patch:
                self.byok.check_idle()
                if llm_patch["mode"] not in {"free", "disabled"}:
                    raise ValueError("请通过已验证的 BYOK 连接启用自带 API Key 模式。")
                active = None
            if active and (set(llm_patch) & (set(PROFILE_FIELDS) | {"api_key"})):
                raise ValueError("请在 BYOK 连接中更改服务商、模型或密钥。")
            for key, value in patch.items():
                if key in {"llm", "news_filter", "notifications"}:
                    if not isinstance(value, dict):
                        raise ValueError("Invalid settings group")
                    raw[key].update(value)
                else:
                    raw[key] = value
            key = raw["llm"].pop("api_key", "")
            if not isinstance(key, str):
                raise ValueError("Invalid API Key")
            llm = raw["llm"]
            provider = llm["provider"]
            fallback = llm_patch.get("mode") == "free" and not ({"provider", "model"} & llm_patch.keys()) and (
                provider not in FREE_PROVIDERS or provider == "openrouter" and not openrouter_free_model(llm["model"])
            )
            if fallback:
                defaults = LLMConfig()
                llm.update(provider=defaults.provider, model=defaults.model, request_timeout=defaults.request_timeout)
                provider = defaults.provider
            if fallback or provider != self.base_llm.provider:
                if not isinstance(provider, str) or provider not in PROVIDERS:
                    raise ValueError("Invalid LLM provider")
                reference = "keyring:AI News Desktop:free-" + provider
                try:
                    resolve_key(reference)
                except ValueError:
                    reference = f"env:{provider.upper()}_API_KEY"
                llm.update(api_key_ref=reference, base_url="")
            if key:
                if raw["llm"]["mode"] != "free":
                    raise ValueError("请在 BYOK 连接中保存密钥。")
                raw["llm"]["api_key_ref"] = "keyring:AI News Desktop:free-" + raw["llm"]["provider"]
            raw["byok"] = self.byok.document(active, self.byok.connections)
            validated = parse_config(json.loads(json.dumps(raw)))
            if key:
                save_key(key, raw["llm"]["api_key_ref"])
            atomic_json(self.config_file, raw)
            self.byok.active = active
            self.base_llm = LLMConfig(**raw["llm"])
            self.config = validated
            if "refresh_minutes" in patch:
                self.next_refresh = datetime.now().astimezone() + timedelta(minutes=self.config.refresh_minutes)
            return public_config(self.config, self.prefs)
        if method == "save_preferences":
            patch = params.get("patch", {})
            if not isinstance(patch, dict) or set(patch) - set(DEFAULT_PREFS):
                raise ValueError("Invalid preferences")
            updated = {**self.prefs, **patch}
            for name in ("quiet_start", "quiet_end"):
                value = updated[name]
                if value and (not isinstance(value, str) or len(value) != 5 or value[2] != ":" or not ("00:00" <= value <= "23:59")):
                    raise ValueError("Quiet hours must use HH:MM")
            atomic_json(self.prefs_file, updated)
            self.prefs = updated
            return self.prefs
        raise ValueError("Unknown command")


def main():
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    service = DesktopService()
    requests = service.inbox

    def reader():
        for line in sys.stdin:
            try:
                requests.put(json.loads(line))
            except json.JSONDecodeError:
                pass
        requests.put(None)

    Thread(target=reader, daemon=True).start()
    try:
        service.start()
        while True:
            timeout = None
            if service.monitoring and service.refresh_state != "running":
                timeout = max(0, (service.next_refresh - datetime.now().astimezone()).total_seconds())
            try:
                request = requests.get(timeout=timeout)
            except queue.Empty:
                try:
                    service.run_refresh()
                except Exception:
                    log.exception("Scheduled refresh failed")
                    service.next_refresh = datetime.now().astimezone() + timedelta(minutes=service.config.refresh_minutes)
                continue
            if request is None:
                break
            if callable(request):
                request()
                continue
            request_id = request.get("id")
            try:
                result = service.dispatch(request["method"], request.get("params") or {})
                response = {"id": request_id, "result": result}
            except Exception as exc:
                log.exception("Desktop command failed")
                response = {"id": request_id, "error": str(exc)}
            print(json.dumps(response, ensure_ascii=False), flush=True)
    finally:
        service.close()


if __name__ == "__main__":
    main()
