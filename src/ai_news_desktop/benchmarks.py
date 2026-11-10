"""Deterministic adapters for maintainers' public benchmark results."""

import hashlib
import json
import re
import shlex
import time
from collections import defaultdict
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from statistics import fmean

import httpx

from .ingestion import bounded_body


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _date(value):
    value = _text(value)
    if value and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return None


def _percent(value):
    if type(value) not in {int, float, str}:
        raise ValueError("invalid score")
    score = float(value)
    if not 0 <= score <= 100:
        raise ValueError("percentage out of range")
    return score


def _row(model, score, *, version=None, evaluated_at=None, configuration=None, verification="maintainer_published"):
    model = _text(model)
    if not model:
        raise ValueError("missing model name")
    return {"model": model, "model_version": _text(version), "score": _percent(score),
            "evaluated_at": _date(evaluated_at), "configuration": _text(configuration), "verification_type": verification}


def _cohorts(groups):
    cohorts = []
    for key, rows in groups.items():
        if not rows:
            continue
        rows.sort(key=lambda row: (-row["score"], row["model"], row["evaluated_at"] or ""))
        cohorts.append({"id": key, "label": rows[0]["cohort_label"], "records": rows})
        for row in rows:
            del row["cohort_label"]
    if not any(len({(row["model"], row["model_version"]) for row in group["records"]}) >= 2 for group in cohorts):
        raise ValueError("source has no comparable multi-model cohort")
    return sorted(cohorts, key=lambda group: (-len(group["records"]), group["label"]))


def _swe_bench(body):
    payload = json.loads(body)
    boards = payload["leaderboards"] if isinstance(payload, dict) else payload
    verified = next(board["results"] for board in boards if board["name"].casefold() == "verified")
    groups = defaultdict(list)
    for entry in verified:
        if entry.get("agent") != "mini-SWE-agent" or entry.get("warning") or entry.get("resolved") is None:
            continue
        version = _text(entry.get("mini-swe-agent_version"))
        if not version or version == "0.0.0":
            continue
        limits = [f"{label} {entry[field]}" for field, label in
                  (("cost_limit", "预算"), ("step_limit", "步数")) if entry.get(field) is not None]
        checked = entry.get("checked") is True
        label = " · ".join([f"mini-SWE-agent {version}", *limits, "已核验" if checked else "维护方收录"])
        model = entry.get("model_display")
        if not model or model == "Undisclosed":
            model = entry.get("name")
        run = [label, *filter(None, (entry.get("reasoning_effort"), entry.get("folder")))]
        row = _row(model, entry["resolved"], version=entry.get("model"), evaluated_at=entry.get("date"),
                   configuration=" · ".join(run), verification="maintainer_checked" if checked else "maintainer_published")
        row["cohort_label"] = label
        if row not in groups[label]:
            groups[label].append(row)
    return _cohorts(groups)


def _live_code(body):
    payload = json.loads(body)
    dates = sorted(set(payload["date_marks"]))
    if len(dates) < 2 or not all(type(mark) is int for mark in dates):
        raise ValueError("invalid LiveCodeBench dates")
    # Follow the official code-generation page's default date window.
    start = dates[min(15 if len(dates) > 12 else 4, len(dates) - 2)]
    end = dates[-1]
    window = " – ".join(datetime.fromtimestamp(value / 1000, timezone.utc).date().isoformat()
                        for value in (start, end))
    models = defaultdict(dict)
    invalid = set()
    for entry in payload["performances"]:
        if start <= entry["date"] <= end:
            name = entry["model"]
            question = entry["question_id"]
            key = (entry.get("platform") or "", str(question))
            if question is None or key in models[name]:
                invalid.add(name)
                continue
            models[name][key] = _percent(entry["pass@1"])
    groups = defaultdict(list)
    for model in payload["models"]:
        name = model["model_repr"]
        results = models.get(name)
        if not results or name in invalid:
            continue
        identity = hashlib.sha256(json.dumps(sorted(results)).encode()).hexdigest()[:12]
        release = model.get("release_date")
        cutoff = "可能污染" if isinstance(release, (int, float)) and release >= start else (
            "早于题目窗口" if isinstance(release, (int, float)) else "污染状态未知")
        label = f"{window} · {len(results)} 题 · {cutoff} · {identity[:5]}"
        # Match the published one-decimal precision of the source page.
        row = _row(name, round(fmean(results.values()), 1), version=model.get("model_name"),
                   configuration=f"Code Generation · {window} · {len(results)} 题 · {cutoff}")
        row["cohort_label"] = label
        if row not in groups[label]:
            groups[label].append(row)
    return _cohorts(groups)


class _AiderResults(HTMLParser):
    def __init__(self):
        super().__init__()
        self.entries = []
        self.entry = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr" and re.fullmatch(r"details-\d+", dict(attrs).get("id") or ""):
            self.entry = {}
        if tag == "li" and self.entry is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == "li" and self.cell is not None:
            key, sep, value = "".join(self.cell).partition(":")
            if sep:
                self.entry[" ".join(key.lower().split())] = value.strip()
            self.cell = None
        if tag == "tr" and self.entry is not None:
            self.entries.append(self.entry)
            self.entry = None
            self.cell = None


def _aider(body):
    parser = _AiderResults()
    parser.feed(body.decode("utf-8"))
    parser.close()
    groups = defaultdict(list)
    for entry in parser.entries:
        if entry.get("test cases") != "225" or entry.get("total tests") != "225":
            continue
        edit_format = _text(entry.get("edit format"))
        if not edit_format:
            continue
        label = f"{edit_format} · 225 题 · 最多两次尝试"
        config = f"{label} · Aider {entry.get('versions', '版本未知')}"
        if entry.get("reasoning effort"):
            config += f" · {entry['reasoning effort']}"
        version = None
        try:
            command = shlex.split(entry.get("command", ""))
            version = command[command.index("--model") + 1]
        except (ValueError, IndexError):
            pass
        row = _row(entry["model"], entry["pass rate 2"], version=version,
                   evaluated_at=entry.get("date"), configuration=config)
        row["cohort_label"] = label
        if row not in groups[label]:
            groups[label].append(row)
    return _cohorts(groups)


SOURCES = {
    "swe_verified": {
        "name": "SWE-bench Verified", "dataset_version": "Verified · 500 instances", "metric": "% Resolved",
        "description": "真实 GitHub 问题的解决比例。按 mini-SWE-agent 版本及来源提供的运行上限分组。",
        "source_organization": "SWE-bench", "verification_type": "maintainer_published",
        "source_url": "https://raw.githubusercontent.com/SWE-bench/swe-bench.github.io/master/data/leaderboards.json",
        "leaderboard_url": "https://www.swebench.com/",
    },
    "livecodebench": {
        "name": "LiveCodeBench", "dataset_version": "Code Generation · 官方默认日期窗口", "metric": "Pass@1",
        "description": "官方代码生成结果逐题取平均。仅在同一题集和同一污染标记内比较。",
        "source_organization": "LiveCodeBench", "verification_type": "maintainer_published",
        "source_url": "https://livecodebench.github.io/performances_generation.json",
        "leaderboard_url": "https://livecodebench.github.io/leaderboard.html",
    },
    "aider_polyglot": {
        "name": "Aider Polyglot", "dataset_version": "Polyglot · 225 exercises", "metric": "Percent correct",
        "description": "六种语言的 Exercism 编辑题，最多两次尝试。按编辑格式分组，Aider 版本和推理设置可能因模型而异。",
        "source_organization": "Aider", "verification_type": "maintainer_published",
        "source_url": "https://aider.chat/docs/leaderboards/",
        "leaderboard_url": "https://aider.chat/docs/leaderboards/",
    },
}
DECODERS = {"swe_verified": _swe_bench, "livecodebench": _live_code, "aider_polyglot": _aider}


def fetch_benchmark(benchmark_id):
    source = SOURCES[benchmark_id]
    deadline = time.monotonic() + 20
    with httpx.Client(timeout=12, follow_redirects=False,
                      headers={"User-Agent": "ai-news-desktop/0.5", "Accept-Encoding": "identity"}) as client:
        with client.stream("GET", source["source_url"]) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError("unexpected benchmark response")
            body = bounded_body(response, 12_000_000, deadline)
    return {"id": benchmark_id, **source, "unit": "%", "direction": "higher",
            "retrieved_at": datetime.now(timezone.utc).isoformat(), "cohorts": DECODERS[benchmark_id](body)}
