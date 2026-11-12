"""Article retrieval regressions; no public network or paid API requests."""

import json
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import Mock

import httpx
import pytest

from ai_news_desktop import desktop_service, ingestion
from ai_news_desktop.config import Connection, load_config
from ai_news_desktop.desktop_service import DesktopService
from ai_news_desktop.ingestion import ArticleContent, ArticleUnavailable, article_content_key, extract_article_body, parse_feed
from ai_news_desktop.llm import ProviderError
from ai_news_desktop.models import NewsItem
from test_phase6 import drain_until


SHORT = "The team released model weights today. The release includes an evaluation report and usage restrictions."


def setup_article(tmp_path, monkeypatch, body=None):
    service = DesktopService(tmp_path)
    service.dispatch("save_config", {"patch": {"llm": {"mode": "free", "max_retries": 0}}})
    item = NewsItem("retrieval", "Model release", SHORT, "Test", "https://example.com/news",
                    datetime.now(timezone.utc), article_body=body or ())
    service.store.save_feed("https://example.com/rss", [item])
    provider = Mock()
    provider.generate.return_value = Mock(text='{"summary":"团队发布了模型权重，并提供了评估报告和使用限制。"}', input_tokens=100, output_tokens=25)
    monkeypatch.setattr("ai_news_desktop.analysis.make_provider", lambda settings: provider)
    return service, item, provider


def run_analysis(service, item):
    service.dispatch("analyze_article", {"id": item.id})
    drain_until(service, lambda: all(value["status"] != "running" for value in service.article_jobs.values()))
    return service.dispatch("get_article_analysis", {"id": item.id})


def test_rss_content_survives_storage_and_bypasses_web(tmp_path, monkeypatch):
    feed = load_config().feeds[0]
    raw = f'''<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
    <item><title>RSS model release</title><link>https://example.com/rss-news</link>
    <pubDate>Tue, 10 Nov 2026 10:00:00 GMT</pubDate><description>A short excerpt.</description>
    <content:encoded><![CDATA[<p>{SHORT}</p>]]></content:encoded></item></channel></rss>'''
    item = parse_feed(raw.encode(), feed)[0]
    assert item.article_body == (SHORT,)
    service, _, provider = setup_article(tmp_path, monkeypatch)
    service.store.save_feed(feed.url, [item])
    fetch = Mock(side_effect=AssertionError("RSS full body must be used"))
    monkeypatch.setattr(desktop_service, "fetch_article_body", fetch)
    try:
        assert run_analysis(service, item)["content_origin"] == "feed"
        assert SHORT in provider.generate.call_args.args[0]
        fetch.assert_not_called()
    finally:
        service.close()


def test_rss_description_is_never_full_body():
    feed = load_config().feeds[0]
    raw = f'''<rss version="2.0"><channel><item><title>Model release</title><link>https://example.com/news</link>
    <pubDate>Tue, 10 Nov 2026 10:00:00 GMT</pubDate><description>{SHORT * 8}</description></item></channel></rss>'''
    item = parse_feed(raw.encode(), feed)[0]
    assert not item.article_body
    assert len(item.summary) == 500


@pytest.mark.parametrize("wrapper", ["article", 'div class="post-content"', 'div class="prose"', "main"])
def test_short_body_and_noise(wrapper):
    tag = wrapper.split()[0]
    page = f'<nav><p>{"Menu " * 1000}</p></nav><{wrapper}><p>{SHORT}</p>' \
           f'<aside><p>Related stories. {SHORT * 20}</p></aside><div class="advertisement"><p>Advertisement.</p></div></{tag}>'
    result = extract_article_body(page)
    assert result.paragraphs == (SHORT,)
    assert result.scoped == (tag != "main")


def test_plain_div_body_and_chinese_brief():
    result = extract_article_body(f'<div class="post-content">{SHORT}</div>')
    assert result.paragraphs == (SHORT,)
    assert extract_article_body('<article><p>团队今天正式发布了新模型的权重，同时公布了完整的评估报告、许可条件和使用限制。</p></article>').scoped
    for page in ('<div><p>Menu Products About Contact</p></div>', '<article><p>Enable JavaScript to continue.</p></article>'):
        with pytest.raises(ArticleUnavailable):
            extract_article_body(page)
    # Legacy pages without semantic wrappers are partial, never full coverage.
    assert not extract_article_body(f'<div><p>{SHORT}</p></div>').scoped
    with pytest.raises(ArticleUnavailable):
        extract_article_body(f'<div><p><a href="/other">{SHORT}</a></p></div>')


@pytest.mark.parametrize("failure", [ArticleUnavailable("denied", "http", 403), ArticleUnavailable("timed out", "timeout")])
def test_fetch_failure_generates_explicit_excerpt_with_cooldown(tmp_path, monkeypatch, failure):
    service, item, provider = setup_article(tmp_path, monkeypatch)
    fetch = Mock(side_effect=failure)
    monkeypatch.setattr(desktop_service, "fetch_article_body", fetch)
    try:
        result = run_analysis(service, item)
        assert result["coverage"] == "excerpt" and result["content_origin"] == "excerpt"
        assert "Only a source excerpt" in provider.generate.call_args.args[0]
        assert run_analysis(service, item)["coverage"] == "excerpt"
        assert fetch.call_count == provider.generate.call_count == 1
        # A different model may summarize the excerpt but must not hammer the publisher.
        service.config = replace(service.config, llm=replace(service.config.llm, model="different-model"))
        assert run_analysis(service, item)["coverage"] == "excerpt"
        assert fetch.call_count == 1
        assert provider.generate.call_count == 2
    finally:
        service.close()


def test_api_failure_keeps_full_body_for_retry_and_provider_switch(tmp_path, monkeypatch):
    service, item, provider = setup_article(tmp_path, monkeypatch)
    fetch = Mock(return_value=ArticleContent((SHORT,), True))
    monkeypatch.setattr(desktop_service, "fetch_article_body", fetch)
    good = provider.generate.return_value
    provider.generate.side_effect = ProviderError("API unavailable", transient=False)
    try:
        result = run_analysis(service, item)
        assert result == {"status": "failed", "reason": "response"}
        provider.generate.side_effect = None
        provider.generate.return_value = good
        for name, model in (("deepseek", "deepseek-chat"), ("qwen", "qwen-plus")):
            service.commit_byok(name, {**service.byok.connections, name: Connection(model, "env:TEST_KEY")})
            assert run_analysis(service, item)["coverage"] == "full"
        assert fetch.call_count == 1
        assert provider.generate.call_count == 3
        row = dict(service.store.article(item.id))
        assert json.loads(service.store.cache_get(article_content_key(row)))["paragraphs"] == [SHORT]
    finally:
        service.close()


def test_english_language_has_separate_cache(tmp_path, monkeypatch):
    service, item, provider = setup_article(tmp_path, monkeypatch, (SHORT,))
    try:
        assert run_analysis(service, item)["language"] == "zh-CN"
        service.dispatch("save_config", {"patch": {"news_filter": {"language": "en"}}})
        provider.generate.return_value.text = '{"summary":"The team released model weights and an evaluation report with usage restrictions."}'
        result = run_analysis(service, item)
        assert result["language"] == "en"
        assert "in English" in provider.generate.call_args.args[0]
        assert provider.generate.call_count == 2
        assert run_analysis(service, item) == result
    finally:
        service.close()


def test_feed_body_change_invalidates_summary_without_metadata_revision(tmp_path, monkeypatch):
    service, item, provider = setup_article(tmp_path, monkeypatch, (SHORT,))
    try:
        original = run_analysis(service, item)
        changed = replace(item, article_body=(SHORT + " The updated release also provides training code.",))
        service.store.save_feed("https://example.com/rss", [changed])
        assert service.dispatch("get_article_analysis", {"id": item.id})["status"] == "idle"
        updated = run_analysis(service, item)
        assert updated["body_version"] != original["body_version"]
        assert provider.generate.call_count == 2
        assert "training code" in provider.generate.call_args.args[0]
    finally:
        service.close()


def test_no_readable_excerpt_does_not_call_api(tmp_path, monkeypatch):
    service, item, provider = setup_article(tmp_path, monkeypatch)
    monkeypatch.setattr(desktop_service, "fetch_article_body", Mock(side_effect=ArticleUnavailable("no body")))
    try:
        with service.store.db:
            service.store.db.execute("UPDATE articles SET summary='Read the original article.' WHERE id=?", (item.id,))
        result = run_analysis(service, item)
        assert result["reason"] == "content" and result["status"] == "unavailable"
        provider.generate.assert_not_called()
    finally:
        service.close()


def test_cached_excerpt_expires_and_full_text_recovers(tmp_path, monkeypatch):
    service, item, provider = setup_article(tmp_path, monkeypatch)
    fetch = Mock(side_effect=[ArticleUnavailable("slow", "timeout"), ArticleContent((SHORT,), True)])
    monkeypatch.setattr(desktop_service, "fetch_article_body", fetch)
    try:
        assert run_analysis(service, item)["coverage"] == "excerpt"
        from ai_news_desktop import analysis
        real_time = analysis.time.time
        monkeypatch.setattr(analysis.time, "time", lambda: real_time() + 301)
        assert run_analysis(service, item)["coverage"] == "full"
        assert fetch.call_count == provider.generate.call_count == 2
    finally:
        service.close()


def test_description_to_http_body_to_summary_survives_restart(tmp_path, monkeypatch):
    service, item, provider = setup_article(tmp_path, monkeypatch)
    real_client = httpx.Client
    requests = []
    monkeypatch.setattr(ingestion.socket, "getaddrinfo", lambda host, port, **kw: [(None, None, None, None, ("93.184.215.14", port))])
    def respond(request):
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                              text=f'<nav><p>Products. Careers. Contact us.</p></nav><main><article><p>{SHORT}</p>'
                                   '<p>The team documented the evaluation methodology and its limitations.</p></article></main>')
    monkeypatch.setattr(ingestion.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    try:
        result = run_analysis(service, item)
        assert result["coverage"] == "full"
        assert "evaluation methodology" in provider.generate.call_args.args[0]
        assert "Careers" not in provider.generate.call_args.args[0]
    finally:
        service.close()
    reopened = DesktopService(tmp_path)
    try:
        assert reopened.dispatch("analyze_article", {"id": item.id}) == result
        assert requests == ["/robots.txt", "/news"]
        assert provider.generate.call_count == 1
        assert reopened.worker is None
    finally:
        reopened.close()


@pytest.mark.parametrize("mode", ["403", "timeout", "redirect-encoding", "meta-encoding"])
def test_real_transport_boundary(monkeypatch, caplog, mode):
    real_client = httpx.Client
    attempted = []
    monkeypatch.setattr(ingestion.socket, "getaddrinfo", lambda host, port, **kw: [(None, None, None, None, ("93.184.215.14", port))])
    def respond(request):
        attempted.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if mode == "403":
            return httpx.Response(403)
        if mode == "timeout":
            raise httpx.ReadTimeout("publisher is slow")
        if request.url.path == "/news":
            return httpx.Response(302, headers={"location": "/article"})
        charset = "" if mode == "meta-encoding" else "; charset=iso-8859-1"
        return httpx.Response(200, headers={"content-type": "text/html" + charset},
                              content=f'<meta charset="iso-8859-1"><article><p>{SHORT} Café.</p></article>'.encode("iso-8859-1"))
    monkeypatch.setattr(ingestion.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    if mode in {"redirect-encoding", "meta-encoding"}:
        result = ingestion.fetch_article_body("https://public.test/news")
        assert "Café" in result.paragraphs[0]
        assert attempted == ["/robots.txt", "/news", "/article"]
    else:
        with pytest.raises(ArticleUnavailable) as info:
            ingestion.fetch_article_body("https://public.test/news")
        assert info.value.reason == ("http" if mode == "403" else "timeout")
        assert "domain=public.test" in caplog.text
        assert "http_status=403" in caplog.text if mode == "403" else "exception=ReadTimeout" in caplog.text
