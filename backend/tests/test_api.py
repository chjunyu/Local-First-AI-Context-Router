import json
from fastapi.testclient import TestClient

from main import app, semantic_cache


client = TestClient(app)


def test_health_and_models():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"

    models_resp = client.get("/v1/models")
    assert models_resp.status_code == 200
    ids = [m["id"] for m in models_resp.json()["data"]]
    assert "auto" in ids
    assert "local" in ids
    assert "cloud" in ids


def test_non_streaming_chat_completion_with_pii_and_cache():
    semantic_cache.clear()
    payload = {
        "model": "auto",
        "messages": [
            {
                "role": "user",
                "content": "联系人: 张三，邮箱 zhangsan@example.com，请帮忙分析这个 Traceback 报错。",
            }
        ],
        "stream": False,
    }
    resp = client.post("/v1/chat/completions", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    # Rehydrated values must be restored for the caller
    assert "张三" in content
    assert "zhangsan@example.com" in content
    assert "<PERSON_1>" not in content

    # Second request with different PII but identical structure should hit masked semantic cache
    payload2 = {
        "model": "auto",
        "messages": [
            {
                "role": "user",
                "content": "联系人: 李四，邮箱 lisi@example.com，请帮忙分析这个 Traceback 报错。",
            }
        ],
        "stream": False,
    }
    resp2 = client.post("/v1/chat/completions", json=payload2)
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["model"] == "semantic-cache"
    content2 = data2["choices"][0]["message"]["content"]
    assert "李四" in content2
    assert "lisi@example.com" in content2
    assert "张三" not in content2


def test_streaming_chat_completion_rehydrates_split_chunks():
    semantic_cache.clear()
    payload = {
        "model": "auto",
        "messages": [
            {
                "role": "user",
                "content": "姓名: 王五，请帮我 debug 这段代码里的 192.168.1.99 连接问题。",
            }
        ],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    with client.stream("POST", "/v1/chat/completions", json=payload) as resp:
        assert resp.status_code == 200
        collected = []
        saw_done = False
        saw_usage = False
        for line in resp.iter_lines():
            if not line or not line.startswith("data:"):
                continue
            raw = line[len("data:") :].strip()
            if raw == "[DONE]":
                saw_done = True
                continue
            chunk = json.loads(raw)
            delta = chunk["choices"][0].get("delta", {})
            if "content" in delta:
                collected.append(delta["content"])
            if "usage" in chunk:
                saw_usage = True

    full_text = "".join(collected)
    assert saw_done
    assert saw_usage
    assert "王五" in full_text
    assert "192.168.1.99" in full_text
    assert "<PERSON_1>" not in full_text
    assert "<IPV4_1>" not in full_text
