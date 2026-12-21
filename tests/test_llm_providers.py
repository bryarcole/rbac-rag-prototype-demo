import sys
import types

from llm_provider import OpenAIProvider


class _FakeCompletions:
    """Records the kwargs chat.completions.create receives, and rejects any the real SDK doesn't accept."""

    ACCEPTED = {"model", "messages", "temperature", "max_tokens"}

    def __init__(self):
        self.kwargs = None

    def create(self, **kwargs):
        unexpected = set(kwargs) - self.ACCEPTED
        if unexpected:
            raise TypeError(f"create() got unexpected keyword argument(s) {sorted(unexpected)}")
        self.kwargs = kwargs
        message = types.SimpleNamespace(content="Answer [DOC-1]")
        usage = types.SimpleNamespace(prompt_tokens=10, completion_tokens=4)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)], usage=usage)


def test_openai_sends_system_prompt_as_first_message(monkeypatch):
    completions = _FakeCompletions()
    fake_client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=completions))
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=lambda api_key, **kwargs: fake_client))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    answer, in_tok, out_tok, _ = OpenAIProvider().generate_answer("Q?", "ctx", "SYSTEM RULES")

    assert (answer, in_tok, out_tok) == ("Answer [DOC-1]", 10, 4)
    first, second = completions.kwargs["messages"]
    assert first == {"role": "system", "content": "SYSTEM RULES"}
    assert second["role"] == "user" and "ctx" in second["content"] and "Q?" in second["content"]


# ---- model_id override and guarded replies -------------------------------------------------------
import types as _types

import pytest

from llm_provider import BedrockProvider, GeminiProvider, ProviderResponseError


def _bedrock(response):
    provider = BedrockProvider.__new__(BedrockProvider)   # skip __init__: no boto3 client / AWS call
    provider.chat_model_id, provider.input_cost_per_1m, provider.output_cost_per_1m = "default-model", 0.0, 0.0
    calls = []
    provider.bedrock = _types.SimpleNamespace(converse=lambda **kw: calls.append(kw) or response)
    return provider, calls


def test_bedrock_model_id_override_is_used_and_default_otherwise():
    reply = {"output": {"message": {"content": [{"text": "ok"}]}}, "usage": {}}
    provider, calls = _bedrock(reply)
    provider.generate_answer("q", "ctx", "sys")
    provider.generate_answer("q", "ctx", "sys", model_id="other-model")
    assert [c["modelId"] for c in calls] == ["default-model", "other-model"]


def test_bedrock_skips_reasoning_block_and_finds_text():
    reply = {"output": {"message": {"content": [{"reasoningContent": {}}, {"text": "the answer"}]}}, "usage": {}}
    provider, _ = _bedrock(reply)
    assert provider.generate_answer("q", "ctx", "sys")[0] == "the answer"


@pytest.mark.parametrize("reply", [
    {"output": {"message": {"content": []}}, "stopReason": "content_filtered"},
    {"output": {"message": {"content": [{"reasoningContent": {}}]}}},
    {},
])
def test_bedrock_reply_without_text_raises_provider_response_error(reply):
    provider, _ = _bedrock(reply)
    with pytest.raises(ProviderResponseError):
        provider.generate_answer("q", "ctx", "sys")


def test_gemini_blocked_response_raises_provider_response_error(monkeypatch):
    class Blocked:
        @property
        def text(self):
            raise ValueError("response was blocked")

    chosen = []

    class FakeModel:
        def __init__(self, model_id, **kwargs):
            chosen.append(model_id)

        def generate_content(self, *args, **kwargs):
            return Blocked()

    # Patch the real module's attributes (rather than replacing the module) so the code's own
    # `from google.api_core.exceptions import ResourceExhausted` import still resolves.
    import google.generativeai as genai

    monkeypatch.setattr(genai, "GenerativeModel", FakeModel)
    monkeypatch.setattr(genai.types, "GenerationConfig", lambda **kw: kw)
    provider = GeminiProvider.__new__(GeminiProvider)
    provider.chat_model_id, provider.input_cost_per_1m, provider.output_cost_per_1m = "gem-default", 0.0, 0.0
    with pytest.raises(ProviderResponseError):
        provider.generate_answer("q", "ctx", "sys", model_id="gem-other")
    assert chosen == ["gem-other"]


def test_openai_none_content_raises_provider_response_error(monkeypatch):
    class NoText:
        def create(self, **kwargs):
            message = _types.SimpleNamespace(content=None)
            usage = _types.SimpleNamespace(prompt_tokens=1, completion_tokens=0)
            return _types.SimpleNamespace(choices=[_types.SimpleNamespace(message=message)], usage=usage)

    client = _types.SimpleNamespace(chat=_types.SimpleNamespace(completions=NoText()))
    monkeypatch.setitem(sys.modules, "openai", _types.SimpleNamespace(OpenAI=lambda api_key, **kw: client))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    with pytest.raises(ProviderResponseError):
        OpenAIProvider().generate_answer("q", "ctx", "sys")
