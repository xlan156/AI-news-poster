"""Phase 6 regressions using temporary databases and mocked network/provider calls."""

import json
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest.mock import Mock

import httpx
import pytest

from ai_news_desktop import benchmarks, desktop_service, ingestion
from ai_news_desktop.analysis import Analyzer, cache_key
from ai_news_desktop.config import Connection
from ai_news_desktop.desktop_service import DesktopService
from ai_news_desktop.ingestion import ArticleContent, ArticleUnavailable, extract_article_body
from ai_news_desktop.models import NewsItem


BODY = "The team published a new evaluation protocol and documented its experimental limitations. " * 4


def sample_article(feed):
    return NewsItem("phase6", "New model announcement", "Original excerpt", feed.name,
                    "https://example.com/article", datetime.now(timezone.utc), feed.organization)


def drain_until(service, done):
    deadline = time.monotonic() + 3
    while not done():
        callback = service.inbox.get(timeout=max(0, deadline - time.monotonic()))
        callback()


def test_empty_start_is_non_blocking_deduplicated_and_silent(tmp_path, monkeypatch):
    service = DesktopService(tmp_path)
    entered = Event()
    release = Event()
    feed = next(feed for feed in service.config.feeds if feed.enabled)
    service.config = replace(service.config, feeds=(feed,))
    article = sample_article(feed)
    service.store.save_feed(feed.url, [])

    def fetch(_self, actual_feed):
        assert actual_feed == feed
        entered.set()
        assert release.wait(3)
        return [article]

    monkeypatch.setattr(ingestion.FeedFetcher, "fetch", fetch)
    try:
        service.start()
        assert entered.wait(2)
        for _ in range(3):
            service.start()
            state = service.dispatch("get_state", {})
            assert state["status"]["initial_fetch"]
            assert state["status"]["refresh_state"] == "running"
            assert service.dispatch("get_news", {})["total"] == 0
            assert service.dispatch("refresh", {})["refresh_state"] == "running"
            assert service.jobs.empty()
        release.set()
        drain_until(service, lambda: service.refresh_state != "running")
        assert service.status()["last_result"]["notified"] == 0
        assert service.store.article(article.id)["status"] == "baseline"
        assert service.dispatch("get_news", {})["total"] == 1
    finally:
        release.set()
        service.close()
    reopened = DesktopService(tmp_path)
    try:
        reopened.start()
        assert reopened.refresh_state == "idle"
        assert reopened.worker is None
        assert reopened.store.count() == 1
    finally:
        reopened.close()


def test_empty_start_failure_can_retry_without_restarting(tmp_path, monkeypatch):
    service = DesktopService(tmp_path)
    feed = next(feed for feed in service.config.feeds if feed.enabled)
    service.config = replace(service.config, feeds=(feed,))
    fetch = Mock(side_effect=[OSError("offline"), [sample_article(feed)]])
    monkeypatch.setattr(ingestion.FeedFetcher, "fetch", fetch)
    try:
        service.start()
        drain_until(service, lambda: service.refresh_state != "running")
        assert service.status()["refresh_error"]
        service.start()
        assert fetch.call_count == 1
        service.dispatch("refresh", {})
        drain_until(service, lambda: service.refresh_state != "running")
        assert service.store.count() == 1
        assert not service.status()["refresh_error"]
    finally:
        service.close()


@pytest.mark.parametrize("mode", ["free", "byok"])
def test_full_analysis_is_explicit_background_and_persists(tmp_path, monkeypatch, mode):
    service = DesktopService(tmp_path)
    if mode == "byok":
        connection = Connection("openrouter/free", "env:OPENROUTER_API_KEY")
        service.commit_byok("openrouter", {"openrouter": connection})
    else:
        service.dispatch("save_config", {"patch": {"llm": {"mode": mode}}})
    feed = next(feed for feed in service.config.feeds if feed.enabled)
    article = sample_article(feed)
    service.store.save_feed(feed.url, [article])
    old_key = cache_key(article, service.config.llm)
    service.store.cache_put_many({old_key: '{"chinese_summary":"旧通知摘要"}'})
    release = Event()
    entered = Event()

    def get_body(url):
        assert url == article.url
        entered.set()
        assert release.wait(3)
        return ArticleContent((BODY, "The experiment used the public dataset."), True)

    provider = Mock()
    provider.generate.return_value = Mock(text='{"summary":"团队发布了一项新的评测协议。\\n\\n作者也报告了实验限制。"}',
                                         input_tokens=120, output_tokens=35)
    monkeypatch.setattr(desktop_service, "fetch_article_body", get_body)
    monkeypatch.setattr("ai_news_desktop.analysis.make_provider", lambda _settings: provider)
    params = {"id": article.id}
    try:
        assert service.dispatch("get_article_analysis", params)["status"] == "idle"
        assert not entered.is_set()
        assert service.dispatch("analyze_article", params)["status"] == "running"
        # Body-cache lookup is marshalled to the SQLite owner before networking.
        service.inbox.get(timeout=2)()
        assert entered.wait(2)
        assert service.dispatch("get_news", {})["total"] == 1
        assert service.dispatch("analyze_article", params)["status"] == "running"
        release.set()
        drain_until(service, lambda: not service.article_jobs)
        result = service.dispatch("get_article_analysis", params)
        assert result["coverage"] == "full"
        assert "团队发布" in result["summary"]
        assert BODY in provider.generate.call_args.args[0]
        assert service.status()["usage"]["requests_today"] == 1
        assert service.store.cache_get(old_key) == '{"chinese_summary":"旧通知摘要"}'
    finally:
        release.set()
        service.close()
    reopened = DesktopService(tmp_path)
    try:
        assert reopened.dispatch("analyze_article", params) == result
        assert provider.generate.call_count == 1
        with reopened.store.db:
            reopened.store.db.execute("UPDATE articles SET updated_at = ? WHERE id = ?",
                                      (datetime.now(timezone.utc).isoformat(), article.id))
        assert reopened.dispatch("get_article_analysis", params)["status"] == "idle"
    finally:
        reopened.close()


def test_full_analysis_handles_disabled_limit_truncation_and_invalid_output(tmp_path):
    service = DesktopService(tmp_path)
    feed = next(feed for feed in service.config.feeds if feed.enabled)
    article = sample_article(feed)
    service.store.save_feed(feed.url, [article])
    provider = Mock()
    provider.generate.return_value = Mock(text='{"summary":"原文介绍了新的评测协议。"}',
                                         input_tokens=120, output_tokens=20)
    row = dict(service.store.article(article.id))
    content = ArticleContent((BODY * 15, "This section must not appear in the prompt."), True)
    try:
        assert service.dispatch("analyze_article", {"id": article.id})["reason"] == "disabled"
        assert service.worker is None
        settings = replace(service.config.llm, mode="free", max_input_tokens=1100, max_requests_per_day=1, cache_enabled=False)
        analyzer = Analyzer(replace(service.config, llm=settings), service.store, provider)
        assert analyzer.analyze_full(row, content)["coverage"] == "partial"
        prompt = provider.generate.call_args.args[0]
        assert len(prompt.encode("utf-8")) <= 1100
        assert "must not appear" not in prompt
        assert analyzer.analyze_full(row, content)["reason"] == "quota"
        assert provider.generate.call_count == 1
        settings = replace(settings, max_requests_per_day=2)
        provider.generate.return_value.text = '{"summary":42}'
        result = Analyzer(replace(service.config, llm=settings), service.store, provider).analyze_full(row, content)
        assert result == {"status": "failed", "reason": "response"}
        provider.reset_mock()
        settings = replace(settings, mode="byok", max_requests_per_day=5, monthly_budget_usd=0,
                           input_usd_per_million=1, output_usd_per_million=1)
        limited = Analyzer(replace(service.config, llm=settings), service.store, provider)
        assert limited.analyze_full(row, content)["reason"] == "quota"
        provider.generate.assert_not_called()
    finally:
        service.close()


def test_extract_article_prefers_body_excludes_navigation_and_obeys_restrictions():
    page = f"<nav><p>{'menu ' * 100}</p></nav><main><article><p>{BODY}Keep <em>Pass@1</em>.</p>" \
           f"<aside><p>{'sidebar ' * 100}</p></aside><p>Second paragraph.</p></article>" \
           "<article><p>Related story.</p></article></main>"
    result = extract_article_body(page)
    assert result.scoped
    assert result.paragraphs == (BODY + "Keep Pass@1.", "Second paragraph.")
    with pytest.raises(ArticleUnavailable):
        extract_article_body('<meta name="robots" content="noai">' + page)
    with pytest.raises(ArticleUnavailable):
        extract_article_body('<script type="application/ld+json">{"isAccessibleForFree":false}</script>' + page)


def test_article_redirect_validation_and_robots_are_checked_before_body(monkeypatch):
    attempted = []
    real_client = httpx.Client

    def lookup(host, port, **_kwargs):
        address = "127.0.0.1" if host == "private.test" else "93.184.215.14"
        return [(None, None, None, None, (address, port))]

    def respond(request):
        attempted.append((request.url.path, request.headers["host"], request.extensions["sni_hostname"]))
        assert request.url.host == "93.184.215.14"
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /denied\n")
        return httpx.Response(302, headers={"location": "https://private.test/admin"})

    monkeypatch.setattr(ingestion.socket, "getaddrinfo", lookup)
    monkeypatch.setattr(ingestion.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(respond), **kwargs))
    with pytest.raises(ArticleUnavailable, match="disallows"):
        ingestion.fetch_article_body("https://public.test/denied")
    assert attempted == [("/robots.txt", "public.test", "public.test")]
    with pytest.raises(ArticleUnavailable, match="public addresses"):
        ingestion.fetch_article_body("https://public.test/redirect")
    assert [path for path, *_ in attempted] == ["/robots.txt", "/robots.txt", "/redirect"]


def test_swe_keeps_harness_and_verification_cohorts_separate():
    rows = [
        {"name": "A", "agent": "mini-SWE-agent", "mini-swe-agent_version": "2.0.0", "resolved": 70.5, "checked": None},
        {"name": "B", "agent": "mini-SWE-agent", "mini-swe-agent_version": "2.0.0", "resolved": 60},
        {"name": "C", "agent": "mini-SWE-agent", "mini-swe-agent_version": "1.2.0", "resolved": 90},
        {"name": "D", "agent": "Other agent", "resolved": 99, "checked": True},
        {"name": "E", "agent": "mini-SWE-agent", "mini-swe-agent_version": "2.0.0", "resolved": 80, "checked": True},
    ]
    cohorts = benchmarks.DECODERS["swe_verified"](json.dumps({"leaderboards":[{"name":"Verified","results":rows}]}))
    assert [row["model"] for row in cohorts[0]["records"]] == ["A", "B"]
    assert len(cohorts) == 3
    rows[0]["resolved"] = "nan"
    with pytest.raises(ValueError):
        benchmarks.DECODERS["swe_verified"](json.dumps([{"name":"Verified","results":rows}]))


def test_livecode_compares_identical_question_sets_and_averages():
    epoch = 1_700_000_000_000
    payload = {
        "date_marks": [epoch, epoch + 1000],
        "models": [{"model_repr": model, "release_date": epoch - 1000} for model in ("A", "B", "C")],
        "performances": [{"model": model, "question_id": question, "pass@1": score, "date": epoch}
                         for model, question, score in [("A", "1", 100), ("A", "2", 50), ("B", "1", 40),
                                                        ("B", "2", 60), ("C", "1", 95), ("C", "3", 90)]],
    }
    cohorts = benchmarks.DECODERS["livecodebench"](json.dumps(payload))
    assert [row["score"] for row in cohorts[0]["records"]] == [75, 50]
    assert cohorts[1]["records"][0]["model"] == "C"


def test_aider_parses_published_rows_with_configuration_and_unknown_dates():
    entries = ""
    for index, (model, value) in enumerate([("Model A", "70.2"), ("Model B", "65.8")]):
        entries += f'<tr id="details-{index}"><td><ul><li><strong>Model :</strong> {model}</li>' \
                   f'<li>Test cases: 225</li><li>Total tests: 225</li><li>Edit format: diff</li>' \
                   f'<li>Pass rate 2: {value}</li><li>Versions: 0.86.2.dev</li>' \
                   f'<li>Command: <code>aider --model test/model-{index}</code></li></ul></td></tr>'
    rows = benchmarks.DECODERS["aider_polyglot"](entries.encode())[0]["records"]
    assert [(row["model"], row["score"], row["evaluated_at"]) for row in rows] == [
        ("Model A", 70.2, None), ("Model B", 65.8, None)]
    assert rows[0]["model_version"] == "test/model-0"


def test_benchmark_refresh_preserves_old_snapshot_on_failure(tmp_path, monkeypatch):
    service = DesktopService(tmp_path)
    old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    snapshot = {"id":"swe_verified", "retrieved_at":old, "cohorts":[{"id":"last-known"}]}
    service.store.save_benchmark_snapshot(snapshot)
    fetch = Mock(side_effect=OSError("offline"))
    monkeypatch.setattr(desktop_service, "fetch_benchmark", fetch)
    try:
        boards = service.dispatch("get_benchmarks", {})
        assert boards[0]["loading"] and boards[0]["stale"] and boards[0]["snapshot"] == snapshot
        service.dispatch("get_benchmarks", {"refresh_id":"swe_verified"})
        drain_until(service, lambda: all(not job["loading"] for job in service.benchmark_jobs.values()))
        boards = service.dispatch("get_benchmarks", {})
        assert boards[0]["failed"] and boards[0]["snapshot"] == snapshot
        assert fetch.call_count == len(benchmarks.SOURCES)
        service.dispatch("save_config", {"patch":{"benchmark_refresh_hours":72}})
        assert not service.dispatch("get_benchmarks", {})[0]["stale"]
    finally:
        service.close()
    reopened = DesktopService(tmp_path)
    try:
        assert reopened.store.benchmark_snapshot("swe_verified") == snapshot
    finally:
        reopened.close()


def test_benchmark_snapshot_fetch_validate_and_commit(tmp_path, monkeypatch):
    real_client = httpx.Client
    body = {"leaderboards":[{"name":"Verified", "results":[
        {"name":model, "agent":"mini-SWE-agent", "mini-swe-agent_version":"2.0.0", "resolved":score}
        for model, score in [("Test model A", 65), ("Test model B", 56)]
    ]}]}

    def respond(request):
        assert str(request.url) == benchmarks.SOURCES["swe_verified"]["source_url"]
        return httpx.Response(200, json=body)

    monkeypatch.setattr(benchmarks.httpx, "Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs))

    def fetch(benchmark_id):
        if benchmark_id != "swe_verified":
            raise OSError("other source offline")
        return benchmarks.fetch_benchmark(benchmark_id)

    monkeypatch.setattr(desktop_service, "fetch_benchmark", fetch)
    service = DesktopService(tmp_path)
    try:
        assert service.dispatch("get_benchmarks", {})[0]["loading"]
        drain_until(service, lambda: all(not job["loading"] for job in service.benchmark_jobs.values()))
        board = service.dispatch("get_benchmarks", {})[0]
        assert not board["failed"] and not board["stale"]
        assert board["snapshot"]["cohorts"][0]["records"][0]["score"] == 65
        assert service.store.count() == 0
    finally:
        service.close()
