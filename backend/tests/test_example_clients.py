"""The example adapters in examples/ honour the client interfaces, with no network."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from examples.chat_completions_client import ChatCompletionsLLM  # noqa: E402
from ff.ai.functions import AI  # noqa: E402
from ff.providers.llm import LLMClient, LLMError, LLMRequest, Message  # noqa: E402
from ff.providers.registry import load_llm, load_speech  # noqa: E402

MODELS = {"strong": "m-strong", "cheap": "m-cheap", "small": "m-small"}


def fake_transport(reply: dict, seen: list):
    def send(req, timeout):
        seen.append((req, timeout))
        return json.dumps(reply).encode()
    return send


def test_registry_loads_the_template():
    assert isinstance(load_llm("examples.template_client:make_llm"), LLMClient)
    load_speech("examples.template_client:make_speech")


def test_chat_completions_request_shape():
    seen: list = []
    client = ChatCompletionsLLM("https://example.invalid/v1/", "k", MODELS, "json_schema",
                                transport=fake_transport({"choices": [{"message": {"content": "{}"}}],
                                                          "usage": {"prompt_tokens": 7, "completion_tokens": 2}}, seen))
    out = client.complete(LLMRequest(function="router.intent", tier="small",
                                     messages=[Message("system", "s"), Message("user", "DATA: {}")],
                                     json_schema={"type": "object"}, images=[b"\xff\xd8"]))
    req, timeout = seen[0]
    body = json.loads(req.data)
    assert req.full_url == "https://example.invalid/v1/chat/completions"
    assert req.get_header("Authorization") == "Bearer k"
    assert body["model"] == "m-small" and body["response_format"]["type"] == "json_schema"
    assert body["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert timeout == 30.0 and (out.input_tokens, out.output_tokens) == (7, 2)


def test_chat_completions_through_the_ai_layer():
    """A real AI function, end to end: schema in the prompt, JSON out, validated."""
    seen: list = []
    reply = {"choices": [{"message": {"content": json.dumps({"intent": "ledger"})}}]}
    ai = AI(ChatCompletionsLLM("https://x.invalid/v1", None, MODELS, transport=fake_transport(reply, seen)))
    out = ai.router_intent("aaj 20 thali biki", "hi")
    assert out.intent == "ledger"
    body = json.loads(seen[0][0].data)
    assert "JSON Schema" in body["messages"][0]["content"] and body["response_format"] == {"type": "json_object"}
    assert seen[0][0].get_header("Authorization") is None


def test_bad_reply_is_an_llm_error():
    client = ChatCompletionsLLM("https://x.invalid/v1", None, MODELS, transport=fake_transport({"oops": 1}, []))
    with pytest.raises(LLMError):
        client.complete(LLMRequest(function="f", tier="cheap", messages=[Message("system", "s")], json_schema={}))


def test_missing_settings_fail_loudly():
    with pytest.raises(ValueError):
        ChatCompletionsLLM("", None, MODELS)
    with pytest.raises(ValueError):
        ChatCompletionsLLM("https://x", None, {**MODELS, "cheap": ""})
