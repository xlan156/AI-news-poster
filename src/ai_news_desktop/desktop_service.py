"""Private newline-delimited JSON IPC for the desktop shell. One worker owns SQLite."""

import json
import logging
import os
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
from .config import Config, default_db_path, load_config
from .analysis import Analyzer, cache_key, cached_full_article, full_article_key
from .ingestion import ArticleUnavailable, FeedFetcher, fetch_article_body
from .llm import make_provider
from .models import NewsItem
from .pipeline import refresh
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
    value["llm"]["has_api_key"] = value["llm"]["api_key_ref"].startswith("keyring:")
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


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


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
        self.config = load_config(self.config_file if self.config_file.exists() else None)
        if self.config_file.exists():
            optional_urls = {"https://research.google/blog/rss/", "https://huggingface.co/blog/feed.xml",
                             "https://export.arxiv.org/api/query?search_query=cat:cs.AI&sortBy=submittedDate&sortOrder=descending&max_results=100"}
            existing = {feed.url for feed in self.config.feeds}
            additions = tuple(feed for feed in load_config().feeds if feed.url in optional_urls and feed.url not in existing)
            if additions:
                self.config = replace(self.config, feeds=self.config.feeds + additions)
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
        key = full_article_key(article, settings)
        cached = cached_full_article(self.store, key) if settings.cache_enabled else None
        if cached:
            return cached
        current = self.article_jobs.get(key, {"status": "idle"})
        if not start or current["status"] == "running":
            return current
        if sum(job["status"] == "running" for job in self.article_jobs.values()) >= 8:
            return {"status": "unavailable", "reason": "busy"}

        def work():
            try:
                content = fetch_article_body(article["canonical_url"])
            except (ArticleUnavailable, ValueError, OSError, httpx.HTTPError):
                return {"status": "unavailable", "reason": "content"}
            return Analyzer(config, self.worker_store).analyze_full(article, content)

        def complete(result, error):
            if result and result["status"] == "complete" and settings.cache_enabled:
                self.article_jobs.pop(key, None)
            else:
                self.article_jobs[key] = result if not error else {"status": "failed", "reason": "response"}
            if len(self.article_jobs) > 64:
                old = next(job_key for job_key, job in self.article_jobs.items() if job["status"] != "running")
                del self.article_jobs[old]

        self.article_jobs[key] = {"status": "running"}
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
            raw = config_json(self.config)
            patch = params.get("patch", {})
            allowed = {"refresh_minutes", "max_notifications_per_cycle", "notifications_enabled", "home_source_quota",
                       "default_view", "default_sort", "benchmark_refresh_hours", "llm", "news_filter", "notifications", "sources"}
            if not isinstance(patch, dict) or set(patch) - allowed:
                raise ValueError("Invalid configuration fields")
            for key, value in patch.items():
                if key in {"llm", "news_filter", "notifications"}:
                    if not isinstance(value, dict):
                        raise ValueError("Invalid settings group")
                    raw[key].update(value)
                else:
                    raw[key] = value
            key = raw["llm"].pop("api_key", "")
            if key:
                raw["llm"]["api_key_ref"] = "keyring:AI News Desktop:llm"
            temp = self.config_file.with_suffix(".validate.json")
            atomic_json(temp, raw)
            try:
                validated = load_config(temp)
            finally:
                temp.unlink(missing_ok=True)
            if key:
                import keyring
                keyring.set_password("AI News Desktop", "llm", key)
            atomic_json(self.config_file, raw)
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
