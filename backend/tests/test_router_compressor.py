from core.cache import SemanticCache
from core.compressor import ContextCompressor
from core.router import RuleBasedRouter


def test_router_routes_simple_query_to_local():
    router = RuleBasedRouter(threshold=50)
    decision = router.route([{"role": "user", "content": "把今天天气很好翻译成英文"}])
    assert decision.target == "LOCAL"
    assert decision.score < 50


def test_router_routes_complex_debug_prompt_to_cloud():
    router = RuleBasedRouter(threshold=50)
    prompt = "请帮我 debug 这段异步 Python 代码的架构问题：\n```python\nasync def run(): pass\n```"
    decision = router.route([{"role": "user", "content": prompt}])
    assert decision.target == "CLOUD"
    assert decision.score >= 50


def test_compressor_deduplicates_logs_and_preserves_placeholders():
    compressor = ContextCompressor(min_chars=50)
    repeated = "\n".join(["ERROR connection timeout at 10.0.0.1 for <PERSON_1>"] * 10)
    text = "# ==================\n" + repeated + "\n\n\n\nEnd of log for <EMAIL_1>"
    compressed = compressor.compress_text(text)

    assert len(compressed) < len(text)
    assert "<PERSON_1>" in compressed
    assert "<EMAIL_1>" in compressed
    assert "repeated 9 more times" in compressed


def test_semantic_cache_hits_on_masked_prompt():
    cache = SemanticCache(threshold=0.85)
    cache.set("请总结 <PERSON_1> 的报错日志", "这是 <PERSON_1> 的日志摘要。")
    hit = cache.get("请总结 <PERSON_1> 的报错日志")
    assert hit is not None
    assert "<PERSON_1>" in hit.response_text


def test_compressor_collapses_deep_stack_frames_without_losing_placeholders():
    compressor = ContextCompressor(min_chars=50)
    frames = [f'  File "app/mod_{i}.py", line {10 + i}' for i in range(16)]
    frames[8] = '  File "app/mod_8.py", line 18'
    text = "Traceback (most recent call last):\n" + "\n".join(frames) + "\nValueError: bad <SECRET_1>"
    compressed = compressor.compress_text(text)

    assert "stack frames omitted" in compressed
    assert "<SECRET_1>" in compressed
    assert len(compressed) < len(text)

