#!/usr/bin/env python3
"""
50-prompt mixed benchmark for Local-First AI Context Router.
Tests:
  - 15 simple queries (LOCAL llama3.2:1b)
  - 15 repeated/paraphrased queries with varying PII (CACHE hits)
  - 20 complex debug/log/architecture prompts with PII & repeated stack lines (CLOUD + compression)

Usage:
  python scripts/benchmark_50.py --in-process
  python scripts/benchmark_50.py --base-url http://localhost:8000
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def build_50_prompts() -> list[dict[str, Any]]:
    prompts: list[dict[str, Any]] = []

    # 1. 15 simple queries -> LOCAL
    simple_topics = [
        "把今天天气真好翻译成英文",
        "用一句话解释什么是 HTTP 状态码 404",
        "把这段话改写得更礼貌：明天把报告发我",
        "Python 里 list 和 tuple 的主要区别是什么？",
        "给一个 30 秒的站会开场白模板",
        "把 'Hello World' 翻译成日语和韩语",
        "什么是 RESTful API 的幂等性？",
        "帮我写一个 Git 查看最近 5 条提交的命令",
        "解释一下 DNS 解析的基本流程",
        "把这段 SQL 转成通俗解释：SELECT COUNT(*) FROM users;",
        "Markdown 里如何插入代码块？",
        "JSON 和 YAML 各自适合什么场景？",
        "用一句话总结 CAP 定理",
        "Linux 下如何查看 8000 端口被哪个进程占用？",
        "什么是防抖（debounce）和节流（throttle）？",
    ]
    for q in simple_topics:
        prompts.append({"category": "simple_local", "prompt": q, "secrets": []})

    # 2. 15 repeated/paraphrased queries with different PII -> CACHE hits after 1st miss
    names = ["张三", "李四", "王五", "赵六", "陈七"]
    phones = ["13812345678", "13987654321", "13611112222", "13733334444", "13555556666"]
    for i in range(15):
        name = names[i % len(names)]
        phone = phones[i % len(phones)]
        variant = i // len(names)
        if variant == 0:
            text = f"总结一下联系人: {name}（手机 {phone}）今天的部署状态。"
        elif variant == 1:
            text = f"总结一下联系人: {name}（手机 {phone}）今天的部署状态。"
        else:
            text = f"请帮我总结一下联系人: {name}（手机 {phone}）今天的部署状态"
        prompts.append({"category": "cache_pii", "prompt": text, "secrets": [name, phone]})

    # 3. 20 complex debug/log/architecture prompts with PII & repeated logs -> CLOUD + compression
    for i in range(20):
        ip = f"10.20.{i}.100"
        api_key = f"sk-proj-benchmarkkey{i:02d}abcdefghij"
        person = f"工程师{chr(65 + (i % 10))}"
        repeated_logs = "\n".join(
            [f"2026-12-18 10:00:0{j % 9} ERROR ConnectionResetError connecting to {ip}:5432" for _ in range(12) for j in [i]]
        )
        frames = "\n".join([f'  File "src/worker_{f}.py", line {20 + f}' for f in range(15)])
        text = (
            f"请帮我 debug 并给出架构优化方案：\n"
            f"负责人: {person}，服务器 {ip}，API Key: {api_key}，银行卡 4532015112830366。\n"
            f"# ======================================\n"
            f"{repeated_logs}\n"
            f"Traceback (most recent call last):\n"
            f"{frames}\n"
            f"RuntimeError: upstream timeout on {ip}\n"
            f"```python\nasync def handle_batch(items):\n    return [await process(x) for x in items]\n```"
        )
        prompts.append(
            {
                "category": "complex_cloud",
                "prompt": text,
                "secrets": [ip, api_key, "4532015112830366"],
            }
        )

    assert len(prompts) == 50
    return prompts


def run_benchmark(base_url: str | None, in_process: bool, output_path: str | None) -> int:
    prompts = build_50_prompts()
    results: list[dict[str, Any]] = []
    t0 = time.perf_counter()

    if in_process:
        from fastapi.testclient import TestClient
        from main import app

        client = TestClient(app)

        def post_chat(payload: dict[str, Any]) -> dict[str, Any]:
            r = client.post("/v1/chat/completions", json=payload)
            r.raise_for_status()
            return r.json()

        def get_summary() -> dict[str, Any]:
            r = client.get("/api/metrics/summary")
            r.raise_for_status()
            return r.json()
    else:
        http_client = httpx.Client(base_url=base_url, timeout=60.0)

        def post_chat(payload: dict[str, Any]) -> dict[str, Any]:
            r = http_client.post("/v1/chat/completions", json=payload)
            r.raise_for_status()
            return r.json()

        def get_summary() -> dict[str, Any]:
            r = http_client.get("/api/metrics/summary")
            r.raise_for_status()
            return r.json()

    for idx, item in enumerate(prompts, start=1):
        req_t0 = time.perf_counter()
        data = post_chat(
            {
                "model": "auto",
                "messages": [{"role": "user", "content": item["prompt"]}],
                "stream": False,
            }
        )
        elapsed_ms = round((time.perf_counter() - req_t0) * 1000, 2)
        results.append(
            {
                "index": idx,
                "category": item["category"],
                "model": data.get("model"),
                "usage": data.get("usage", {}),
                "elapsed_ms": elapsed_ms,
            }
        )

    summary = get_summary()
    total_s = round(time.perf_counter() - t0, 2)

    # Verify zero secret leakage in cloud-visible masked previews
    leaks = 0
    for ev in summary.get("recent_events", []):
        masked_prev = ev.get("masked_preview", "")
        if "sk-proj-" in masked_prev or "4532015112830366" in masked_prev:
            leaks += 1

    print("\n=== Local-First AI Context Router · 50-Prompt Benchmark ===")
    print(f"Total requests       : {summary['total_requests']} (completed in {total_s}s)")
    print(f"Tier breakdown       : CACHE={summary['cache_hits']} | LOCAL={summary['local_routes']} | CLOUD={summary['cloud_routes']}")
    print(f"Baseline raw tokens  : {summary['total_raw_tokens']}")
    print(f"Actual sent tokens   : {summary['total_sent_tokens']}")
    print(f"Cloud tokens saved   : {summary['total_cloud_tokens_saved']} ({summary['overall_savings_pct']}%)")
    print(f"PII entities masked  : {summary['total_pii_masked']} (cloud leaks: {leaks})")

    if output_path:
        Path(output_path).write_text(
            json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"Saved report to      : {output_path}")

    return 0 if leaks == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 50-prompt mixed benchmark")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="Gateway base URL")
    parser.add_argument("--in-process", action="store_true", help="Run directly against FastAPI TestClient")
    parser.add_argument("--output", default="", help="Optional JSON output path")
    args = parser.parse_args()
    return run_benchmark(args.base_url, args.in_process, args.output or None)


if __name__ == "__main__":
    raise SystemExit(main())
