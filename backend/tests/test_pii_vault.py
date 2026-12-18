from core.pii_vault import PIIVault, StreamingRehydrator


def test_mask_and_rehydrate_structured_pii():
    vault = PIIVault()
    raw = (
        "联系人: 张三，邮箱 zhangsan@example.com，电话 13812345678，"
        "服务器 192.168.10.25，API Key: sk-proj-1234567890abcdef123456"
    )
    masked = vault.mask_text(raw)

    assert "张三" not in masked
    assert "zhangsan@example.com" not in masked
    assert "13812345678" not in masked
    assert "192.168.10.25" not in masked
    assert "sk-proj-1234567890abcdef123456" not in masked
    assert "<PERSON_1>" in masked
    assert "<EMAIL_1>" in masked
    assert "<PHONE_1>" in masked
    assert "<IPV4_1>" in masked
    assert "<SECRET_1>" in masked

    assert vault.rehydrate_text(masked) == raw


def test_mask_messages_covers_full_history_deterministically():
    vault = PIIVault()
    messages = [
        {"role": "system", "content": "处理用户 zhangsan@example.com 的工单"},
        {"role": "user", "content": "请把 zhangsan@example.com 的日志发到 10.0.0.1"},
    ]
    masked = vault.mask_messages(messages)

    assert "<EMAIL_1>" in masked[0]["content"]
    assert "<EMAIL_1>" in masked[1]["content"]
    assert "<IPV4_1>" in masked[1]["content"]
    # Original input must remain untouched
    assert "zhangsan@example.com" in messages[0]["content"]


def test_streaming_rehydrator_split_across_chunks():
    vault = PIIVault()
    vault.mask_text("姓名: 张三，邮箱: alice@example.com")

    rehydrator = StreamingRehydrator(vault.mapping)
    chunks = ["你好 ", "<PE", "RSON", "_1>", "，你的邮箱 ", "<EMA", "IL_1", "> 已确认。"]
    out = "".join(rehydrator.feed(c) for c in chunks) + rehydrator.flush()

    assert out == "你好 张三，你的邮箱 alice@example.com 已确认。"


def test_streaming_rehydrator_does_not_stall_code_operators_or_html():
    vault = PIIVault()
    vault.mask_text("姓名: 李四")

    rehydrator = StreamingRehydrator(vault.mapping)
    # Normal '<' in code and HTML tags must pass through cleanly
    chunks = ["if a < ", "b and ", "<div>", "<PER", "SON_1>", "</div>:", " pass"]
    out = "".join(rehydrator.feed(c) for c in chunks) + rehydrator.flush()

    assert out == "if a < b and <div>李四</div>: pass"
