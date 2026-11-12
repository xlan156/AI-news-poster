"""Fetch RSS/Atom and turn valid entries into NewsItem values."""

import hashlib
import html
import ipaddress
import json
import logging
import re
import socket
import time
from calendar import timegm
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser
from typing import Protocol

import feedparser
import httpx

from .config import Feed
from .models import NewsItem, validate_url
from .priorities import classify

logger = logging.getLogger(__name__)
_TRACKING = {"fbclid", "gclid", "mc_cid", "mc_eid"}


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _plain_text(value: str) -> str:
    parser = _Text()
    parser.feed(value)
    return re.sub(r"\s+", " ", html.unescape(" ".join(parser.parts))).strip()


def canonical_url(url: str) -> str:
    validate_url(url)
    parts = urlsplit(url)
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    netloc = host if port is None or (parts.scheme == "https" and port == 443) or (parts.scheme == "http" and port == 80) else f"{host}:{port}"
    query = urlencode(sorted((key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if not key.lower().startswith("utm_") and key.lower() not in _TRACKING))
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", query, ""))


def parse_feed(content: bytes, feed: Feed) -> list[NewsItem]:
    parsed = feedparser.parse(content)
    if not parsed.entries and (parsed.bozo or not parsed.version):
        raise ValueError(f"malformed feed: {feed.name}: {parsed.bozo_exception}" if parsed.bozo else f"no entries found in {feed.name}")
    if not parsed.entries:
        return []
    items = []
    for entry in parsed.entries:
        try:
            if feed.official_authors:
                author = str(entry.get("author", "")).casefold().strip()
                link_path = urlsplit(str(entry.get("link", ""))).path.casefold()
                if not any(author == candidate.casefold() or link_path.startswith("/blog/" + candidate.casefold() + "/")
                           for candidate in feed.official_authors):
                    continue
            title = _plain_text(entry.get("title", ""))
            url = canonical_url(entry.get("link", ""))
            stamp = entry.get("published_parsed") or (entry.get("updated_parsed") if not feed.name.lower().startswith("arxiv") else None)
            if not title or not stamp:
                raise ValueError("missing title or publication date")
            published = datetime.fromtimestamp(timegm(stamp), timezone.utc)
            summary = _plain_text(entry.get("summary") or entry.get("description") or "")[:500] or "Read the original article."
            identifier = hashlib.sha256(url.encode("utf-8")).hexdigest()
            revision = entry.get("updated_parsed") if entry.get("updated") else None
            updated = datetime.fromtimestamp(timegm(revision), timezone.utc) if revision else None
            body = ()
            # Only explicit RSS content/Atom content is a full-body candidate.
            # A description (including a long abstract) remains an excerpt.
            for value in entry.get("content", []):
                try:
                    fragment = value.get("value", "")
                    if value.get("type") == "text/plain":
                        fragment = "<p>" + html.escape(fragment) + "</p>"
                    candidate = extract_article_body("<article>" + fragment + "</article>")
                    text = " ".join(candidate.paragraphs)
                    if (len(text) > 500 or text != _plain_text(entry.get("summary", ""))) and not re.search(r"(?:…|\.\.\.|read more|continue reading)\s*$", text, re.I):
                        body = candidate.paragraphs
                        break
                except ArticleUnavailable:
                    pass
            items.append(NewsItem(identifier, title, summary, feed.name, url, published, feed.organization or feed.name, classify(title, summary, feed.category), updated, body))
        except (ValueError, TypeError, OverflowError) as exc:
            logger.warning("Skipping malformed entry from %s: %s", feed.name, exc)
    if not items and not feed.official_authors:
        raise ValueError(f"no usable entries found in {feed.name}")
    return items


class SourceAdapter(Protocol):
    def fetch(self, source: Feed) -> list[NewsItem]: ...


class RSSAdapter:
    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout

    def fetch(self, feed: Feed) -> list[NewsItem]:
        with httpx.Client(timeout=self.timeout, follow_redirects=True, headers={"User-Agent": "ai-news-desktop/0.2 (+RSS reader)"}) as client:
            response = client.get(feed.url)
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError(f"unexpected HTTP {response.status_code} from {feed.name}")
            return parse_feed(response.content, feed)


class _CardParser(HTMLParser):
    def __init__(self, source: Feed) -> None:
        super().__init__()
        self.source = source
        self.cards: list[tuple[str, str, str, str]] = []
        self.depth = 0
        self.stack: list[str] = []
        self.href = ""
        self.title_href = ""
        self.anchor_href = ""
        self.titles: list[str] = []
        self.paragraphs: list[str] = []
        self.words: list[str] = []
        self.capture_title: list[str] | None = None
        self.capture_paragraph: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if not self.depth:
            classes = set((attributes.get("class") or "").split())
            matches = tag == self.source.card_tag and (
                (self.source.card_attribute and self.source.card_attribute in attributes)
                or bool(classes.intersection(self.source.card_classes))
            )
            if not matches:
                return
            self.depth = 1
            self.stack = [tag]
            self.href = ""
            self.title_href = ""
            self.anchor_href = ""
            self.titles = []
            self.paragraphs = []
            self.words = []
        else:
            self.depth += 1
            self.stack.append(tag)
        if tag == "a" and not self.href:
            href = attributes.get("href") or ""
            if href.startswith(self.source.link_prefix):
                self.href = href
        if tag == "a":
            self.anchor_href = attributes.get("href") or ""
        if tag in {"h1", "h2", "h3"}:
            self.capture_title = []
        elif tag == "p":
            self.capture_paragraph = []

    def handle_data(self, data: str) -> None:
        if not self.depth:
            return
        self.words.append(data)
        if self.capture_title is not None:
            self.capture_title.append(data)
        if self.capture_paragraph is not None:
            self.capture_paragraph.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self.depth:
            return
        if tag in {"h1", "h2", "h3"} and self.capture_title is not None:
            if not self.titles and self.anchor_href:
                self.title_href = self.anchor_href
            self.titles.append(_plain_text(" ".join(self.capture_title)))
            self.capture_title = None
        elif tag == "p" and self.capture_paragraph is not None:
            self.paragraphs.append(_plain_text(" ".join(self.capture_paragraph)))
            self.capture_paragraph = None
        if tag == "a":
            self.anchor_href = ""
        self.depth -= 1
        if self.stack:
            self.stack.pop()
        if self.depth == 0:
            body = " ".join(self.words)
            date = re.search(r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2},\s+\d{4}\b", body)
            summary = next((text for text in self.paragraphs if len(text) >= 25 and not re.match(r"^(?:News|Research)\b", text)), "")
            self.cards.append((self.title_href or self.href, self.titles[0] if self.titles else "", summary, date.group(0) if date else ""))


def parse_webpage(content: str, source: Feed) -> list[NewsItem]:
    parser = _CardParser(source)
    parser.feed(content)
    if not parser.cards:
        raise ValueError(f"no article cards matched {source.name}; page structure may have changed")
    items = []
    for href, title, summary, date in parser.cards:
        try:
            if not href or not title or not date:
                raise ValueError("missing article link, title, or date")
            url = canonical_url(urljoin(source.url, href))
            if urlsplit(url).hostname != urlsplit(source.url).hostname:
                raise ValueError("article URL leaves source domain")
            published = None
            for fmt in ("%b %d, %Y", "%B %d, %Y"):
                try:
                    published = datetime.strptime(date, fmt).replace(tzinfo=timezone.utc)
                    break
                except ValueError:
                    pass
            if published is None:
                raise ValueError("invalid publication date")
            identifier = hashlib.sha256(url.encode("utf-8")).hexdigest()
            items.append(NewsItem(identifier, title, summary or "Read the original article.", source.name, url, published, source.organization or source.name, classify(title, summary, source.category)))
        except ValueError as exc:
            logger.warning("Skipping malformed webpage card from %s: %s", source.name, exc)
    if not items:
        raise ValueError(f"no usable articles found on {source.name}")
    return items


class WebpageAdapter:
    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout

    def fetch(self, source: Feed) -> list[NewsItem]:
        parts = urlsplit(source.url)
        robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
        with httpx.Client(timeout=self.timeout, follow_redirects=True, headers={"User-Agent": "ai-news-desktop/0.2 (+RSS reader)"}) as client:
            robots = client.get(robots_url)
            robots.raise_for_status()
            if robots.status_code != 200:
                raise ValueError(f"unexpected HTTP {robots.status_code} from robots.txt")
            rules = RobotFileParser()
            rules.parse(robots.text.splitlines())
            if not rules.can_fetch("ai-news-desktop", source.url):
                raise PermissionError(f"robots.txt disallows {source.url}")
            response = client.get(source.url)
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError(f"unexpected HTTP {response.status_code} from {source.name}; page may be temporarily unavailable")
            return parse_webpage(response.text, source)


class FeedFetcher:
    """Compatibility facade for the Phase 2 pipeline."""

    def __init__(self, timeout: float = 15.0) -> None:
        self.rss = RSSAdapter(timeout)
        self.webpage = WebpageAdapter(timeout)

    def fetch(self, source: Feed) -> list[NewsItem]:
        adapter: SourceAdapter = self.webpage if source.type == "webpage" else self.rss
        return adapter.fetch(source)


def bounded_body(response: httpx.Response, max_bytes: int, deadline: float) -> bytes:
    body = bytearray()
    for chunk in response.iter_bytes(chunk_size=16384):
        if len(body) + len(chunk) > max_bytes or time.monotonic() > deadline:
            raise ValueError("response exceeded download limits")
        body.extend(chunk)
    return bytes(body)


class ArticleUnavailable(ValueError):
    def __init__(self, message: str, reason: str = "extraction", status_code: int | None = None):
        super().__init__(message)
        self.reason = reason
        self.status_code = status_code


@dataclass(frozen=True)
class ArticleContent:
    paragraphs: tuple[str, ...]
    scoped: bool
    origin: str = "web"

    @property
    def version(self) -> str:
        return hashlib.sha256(json.dumps([self.paragraphs, self.scoped, self.origin], ensure_ascii=False).encode()).hexdigest()


def article_content_key(article: dict) -> str:
    identity = [article.get(field) for field in ("id", "canonical_url", "title", "summary", "updated_at")]
    return "body:v2:" + hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def readable_body(text: str) -> bool:
    """Accept brief announcements, but reject menus, empty shells and challenges."""
    letters = sum(char.isalpha() for char in text)
    minimum = 20 if re.search(r"[\u4e00-\u9fff]", text) else 40
    return (letters >= minimum and letters / max(1, len(text)) > .45
            and bool(re.search(r"[.!?。！？]", text))
            and not re.search(r"(?:verify you are human|enable javascript|checking your browser|access denied|just a moment)", text, re.I))


class _ArticleBody(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
    SKIP = {"aside", "button", "dialog", "footer", "form", "head", "header", "iframe", "nav", "noscript", "script", "style", "svg", "template"}
    BLOCK = {"blockquote", "dd", "h2", "h3", "h4", "li", "p", "pre", "tr"}

    def __init__(self):
        super().__init__()
        self.stack: list[tuple[str, bool, tuple[int, int]]] = []
        self.current: list[str] = []
        self.blocks: dict[tuple[int, int], list[str]] = {}
        self.section_count = 0
        self.restricted = False
        self.link_chars: dict[tuple[int, int], int] = {}

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        marker = " ".join(attributes.get(key) or "" for key in ("id", "class")).lower()
        if tag == "meta":
            name = (attributes.get("name") or attributes.get("property") or attributes.get("itemprop") or "").lower()
            value = (attributes.get("content") or "").lower()
            self.restricted |= (
                (name in {"robots", "ai-news-desktop"} and bool(re.search(r"\b(?:noai|noarchive)\b", value)))
                or (name == "isaccessibleforfree" and value == "false")
            )
        if tag in {"div", "section", "form", "dialog", "iframe"} and re.search(r"(?:^|[\s_-])(?:paywall|captcha)(?:$|[\s_-])", marker):
            self.restricted = True
        if tag in self.VOID:
            if tag == "br":
                self.current.append(" ")
            return
        if tag in self.BLOCK:
            self.handle_endtag(tag)
        if len(self.stack) >= 128:
            raise ArticleUnavailable("publisher markup is too deeply nested")
        _, hidden, scope = self.stack[-1] if self.stack else ("", False, (0, 0))
        hidden |= (tag in self.SKIP or "hidden" in attributes or attributes.get("aria-hidden") == "true"
                   or attributes.get("role") in {"navigation", "complementary"}
                   or bool(re.search(r"(?:^|[\s_-])(?:cookie|related|sidebar|newsletter|advertisement)(?:$|[\s_-])", marker)))
        rank = 2 if tag == "article" or attributes.get("itemprop") == "articleBody" or re.search(r"(?:^|[\s_-])(?:article-body|article-content|post-content|entry-content|rich-text|markdown|prose)(?:$|[\s_])", marker) else (
            1 if tag == "main" or attributes.get("role") == "main" else 0)
        if rank > scope[0]:
            self.section_count += 1
            scope = (rank, self.section_count)
        self.stack.append((tag, hidden, scope))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.stack and not self.stack[-1][1] and (self.stack[-1][2][0] > 0 or any(frame[0] in self.BLOCK for frame in self.stack)):
            self.current.append(data)
            if any(frame[0] == "a" for frame in self.stack):
                scope = self.stack[-1][2]
                self.link_chars[scope] = self.link_chars.get(scope, 0) + len(data.strip())

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] != tag:
                continue
            if any(frame[0] in self.BLOCK for frame in self.stack[index:]) or (tag in {"div", "section", "article", "main"} and self.current and not any(frame[0] in self.BLOCK for frame in self.stack[:index])):
                text = " ".join("".join(self.current).split())
                if text:
                    scope = self.stack[-1][2]
                    self.blocks.setdefault(scope, []).append(text)
                self.current.clear()
            del self.stack[index:]
            break


def extract_article_body(page: str) -> ArticleContent:
    parser = _ArticleBody()
    parser.feed(page)
    parser.close()
    if parser.restricted or re.search(r'["\']isAccessibleForFree["\']\s*:\s*(?:false|["\']false["\'])', page, re.I):
        raise ArticleUnavailable("publisher has restricted access", "restricted")
    candidates = [(scope[0], sum(map(len, unique)), unique) for scope, blocks in parser.blocks.items()
                  if (unique := tuple(dict.fromkeys(blocks)))
                  and parser.link_chars.get(scope, 0) < sum(map(len, unique)) / 2]
    if candidates:
        rank, _, paragraphs = max((candidate for candidate in candidates
                                   if readable_body(" ".join(candidate[2]))),
                                  default=(0, 0, ()), key=lambda candidate: candidate[:2])
        if paragraphs:
            return ArticleContent(paragraphs, scoped=rank == 2)
    raise ArticleUnavailable("no readable article body")


def _public_target(url: str) -> tuple[httpx.URL, str]:
    validate_url(url)
    parts = urlsplit(url)
    port = 443 if parts.scheme == "https" else 80
    if parts.port not in {None, port} or "\\" in url or "%" in parts.netloc:
        raise ArticleUnavailable("unsupported article URL")
    target = httpx.URL(url)
    if not target.host:
        raise ArticleUnavailable("missing article host")
    hostname = target.raw_host.decode("ascii")
    addresses = dict.fromkeys(ipaddress.ip_address(entry[4][0]) for entry in
                              socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM))
    nat64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))
    if not addresses or any(not ip.is_global or ip.is_multicast or
                            (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo
                                                  or any(ip in network for network in nat64)))
                            for ip in addresses):
        raise ArticleUnavailable("article URL does not resolve exclusively to public addresses")
    # Connect to the checked address without resolving again. Preserve the original
    # hostname for certificate verification and virtual-host routing.
    address = min(addresses, key=lambda ip: ip.version)
    return target.copy_with(host=str(address)), hostname


def _fetch_article_body(url: str, timeout: float = 18.0) -> ArticleContent:
    deadline = time.monotonic() + timeout
    user_agent = "ai-news-desktop"
    robots: dict[tuple[str, str], RobotFileParser] = {}

    def request(client, target):
        pinned, hostname = _public_target(target)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ArticleUnavailable("publisher request timed out")
        client.cookies.clear()
        return client.stream("GET", pinned, headers={"Host": hostname},
                             extensions={"sni_hostname": hostname}, timeout=remaining)

    with httpx.Client(trust_env=False, follow_redirects=False,
                      limits=httpx.Limits(max_keepalive_connections=0),
                      headers={"User-Agent": user_agent, "Accept-Encoding": "identity"}) as client:
        for _ in range(5):
            validate_url(url)
            parts = urlsplit(url)
            origin = (parts.scheme, parts.netloc)
            if origin not in robots:
                rules = RobotFileParser()
                robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
                for _ in range(3):
                    with request(client, robots_url) as response:
                        if response.is_redirect and "location" in response.headers:
                            redirected = urlsplit(urljoin(robots_url, response.headers["location"]))
                            if (redirected.scheme, redirected.netloc) != origin:
                                raise ArticleUnavailable("robots.txt redirect leaves the publisher")
                            robots_url = redirected.geturl()
                            continue
                        if response.status_code == 200:
                            policy = bounded_body(response, 256_000, deadline).decode("utf-8-sig", "replace")
                            if re.search(r"(?im)^\s*content-signal\s*:[^\n]*\bai-input\s*=\s*no\b", policy):
                                raise ArticleUnavailable("publisher disallows AI input", "restricted")
                            rules.parse(policy.splitlines())
                        elif response.status_code in {404, 410}:
                            rules.parse([])
                        else:
                            raise ArticleUnavailable("publisher robots.txt unavailable", "robots", response.status_code)
                        break
                else:
                    raise ArticleUnavailable("too many robots.txt redirects")
                robots[origin] = rules
            if not robots[origin].can_fetch(user_agent, url):
                raise ArticleUnavailable("publisher robots.txt disallows extraction", "restricted")
            with request(client, url) as response:
                if response.is_redirect and "location" in response.headers:
                    destination = urljoin(url, response.headers["location"])
                    if parts.scheme == "https" and urlsplit(destination).scheme != "https":
                        raise ArticleUnavailable("insecure article redirect")
                    url = destination
                    continue
                media_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if (response.status_code != 200 or media_type not in {"text/html", "application/xhtml+xml"}
                        or re.search(r"\b(?:noai|noarchive)\b", response.headers.get("x-robots-tag", ""), re.I)
                        or re.search(r"\bai-input\s*=\s*no\b", response.headers.get("content-signal", ""), re.I)):
                    raise ArticleUnavailable("publisher page is unavailable or restricted", "http" if response.status_code != 200 else "restricted", response.status_code)
                raw = bounded_body(response, 3_000_000, deadline)
                charset = re.search(r"charset\s*=\s*([^;\s]+)", response.headers.get("content-type", ""), re.I)
                meta_charset = re.search(br'<meta\b[^>]*charset\s*=\s*["\']?([\w-]+)', raw[:4096], re.I)
                encoding = charset[1].strip('"\'') if charset else meta_charset[1].decode("ascii") if meta_charset else "utf-8-sig"
                try:
                    page = raw.decode(encoding, "replace")
                except LookupError:
                    page = raw.decode("utf-8-sig", "replace")
                return extract_article_body(page)
    raise ArticleUnavailable("too many article redirects")


def fetch_article_body(url: str, timeout: float = 18.0) -> ArticleContent:
    try:
        return _fetch_article_body(url, timeout)
    except (ValueError, OSError, httpx.HTTPError) as exc:
        reason = "timeout" if isinstance(exc, httpx.TimeoutException) else getattr(exc, "reason", "network")
        logger.warning("Article retrieval failed stage=%s domain=%s http_status=%s exception=%s",
                       reason, urlsplit(url).hostname, getattr(exc, "status_code", None), type(exc).__name__)
        if isinstance(exc, ArticleUnavailable):
            raise
        raise ArticleUnavailable("publisher request failed", reason) from exc
