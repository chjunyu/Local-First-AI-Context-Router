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


def test_luhn_bankcard_and_gb11643_idcard_checksum_validation():
    vault = PIIVault()
    # 110105199003071239 is GB11643-1999 valid; 110105199003071230 is invalid
    # 4532015112830366 is Luhn valid; 4532015112830367 is Luhn invalid
    raw = (
        "身份证: 110105199003071239，假编号: 110105199003071230，"
        "银行卡: 4532015112830366，流水号: 4532015112830367，"
        "password=SuperSecret99"
    )
    masked = vault.mask_text(raw)

    assert "110105199003071239" not in masked
    assert "<IDCARD_1>" in masked
    assert "110105199003071230" in masked  # invalid checksum not falsely masked

    assert "4532015112830366" not in masked
    assert "<BANKCARD_1>" in masked
    assert "4532015112830367" in masked  # invalid Luhn not falsely masked

    assert "SuperSecret99" not in masked
    assert "password=<SECRET_1>" in masked
    assert vault.rehydrate_text(masked) == raw


def test_mask_messages_covers_tool_calls_and_streaming_bankcard():
    vault = PIIVault()
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "verify_card",
                        "arguments": '{"card": "4532015112830366", "ip": "10.20.30.40"}',
                    },
                }
            ],
        }
    ]
    masked = vault.mask_messages(messages)
    args = masked[0]["tool_calls"][0]["function"]["arguments"]
    assert "<BANKCARD_1>" in args
    assert "<IPV4_1>" in args

    rehydrator = StreamingRehydrator(vault.mapping)
    chunks = ["Card ", "<BANK", "CARD_1>", " on ", "<IP", "V4_1>"]
    out = "".join(rehydrator.feed(c) for c in chunks) + rehydrator.flush()
    assert out == "Card 4532015112830366 on 10.20.30.40"

