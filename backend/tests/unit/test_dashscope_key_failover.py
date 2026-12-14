"""DashScope three-key failover. Dummy keys only; never use real credentials."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.errors import AgentOutputError
from app.llm.dashscope_keys import is_quota_or_balance_error
from app.llm.providers import DashScopeProvider
from app.settings import get_settings, load_models


class StatusError(Exception):
    def __init__(self, status: int, text: str = "", *, code: str = "", body: dict | None = None) -> None:
        self.status_code = status
        self.code = code
        self.body = body
        super().__init__(text or code or f"status {status}")


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (StatusError(403, "Access denied, please make sure your account is in good standing.", code="Arrearage"), True),
        (StatusError(400, "insufficient balance", code="isv.OUT_OF_SERVICE"), True),
        (StatusError(403, "The free tier of the model has been exhausted.", code="AllocationQuota.FreeTierOnly"), True),
        (StatusError(429, "You exceeded your current quota, please check your plan and billing details.", code="insufficient_quota"), True),
        (StatusError(429, "Allocated quota exceeded, please increase your quota limit.", code="Throttling.AllocationQuota"), True),
        (StatusError(402, "payment required"), True),
        (StatusError(429, "Requests rate limit exceeded, please try again later.", code="Throttling.RateQuota"), False),
        (StatusError(401, "Invalid API-key provided.", code="InvalidApiKey"), False),
        (StatusError(403, "Access denied", code="AccessDenied"), False),
        (StatusError(400, "InvalidParameter: messages missing", code="InvalidParameter"), False),
        (TimeoutError("read timed out talking to dashscope"), False),
        (ConnectionError("Connection refused to api.dashscope.aliyuncs.com"), False),
    ],
)
def test_quota_classifier_only_matches_balance_and_quota(exc: BaseException, expected: bool) -> None:
    assert is_quota_or_balance_error(exc) is expected


def _completion(text: str = "{}"):
    message = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        model="qwen-max",
    )


class _Stream:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self._result = result or _completion()
        self._error = error

    async def __aenter__(self):
        if self._error is not None:
            raise self._error
        return self

    async def __aexit__(self, *args):
        return None

    async def get_final_completion(self):
        return self._result


class _Client:
    def __init__(self, error: Exception | None = None, text: str = "{}") -> None:
        self.error = error
        self.text = text
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(stream=self._stream))
        self.embeddings = SimpleNamespace(create=self._embed)

    def _stream(self, **kwargs):
        self.calls += 1
        return _Stream(result=_completion(self.text), error=self.error)

    async def _embed(self, **kwargs):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return SimpleNamespace(data=[SimpleNamespace(embedding=[0.1, 0.2])])


def _provider_with_clients(
    monkeypatch: pytest.MonkeyPatch,
    primary: _Client,
    backup: _Client | None = None,
    third: _Client | None = None,
    *,
    primary_key: str = "sk-test-primary",
    backup_key: str = "sk-test-backup",
    third_key: str = "sk-test-third",
) -> DashScopeProvider:
    settings = get_settings()
    monkeypatch.setattr(settings, "dashscope_api_key", primary_key)
    monkeypatch.setattr(settings, "dashscope_api_key_2", backup_key if backup is not None else "")
    monkeypatch.setattr(settings, "dashscope_api_key_3", third_key if third is not None else "")
    provider = DashScopeProvider(load_models())
    clients = {primary_key: primary}
    if backup is not None:
        clients[backup_key] = backup
    if third is not None:
        clients[third_key] = third
    monkeypatch.setattr(provider, "_client_obj", lambda: primary)
    monkeypatch.setattr(provider, "_client_for_key", lambda key: clients.get(key, primary))
    return provider


@pytest.mark.asyncio
async def test_complete_retries_backup_key_on_quota_error(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    primary = _Client(error=StatusError(403, "account is in good standing", code="Arrearage"))
    backup = _Client(text='{"ok":true}')
    provider = _provider_with_clients(monkeypatch, primary, backup)
    with caplog.at_level("WARNING"):
        result = await provider.complete("flagship", [{"role": "user", "content": "hi"}])
    assert result.parsed == {"ok": True}
    assert primary.calls == 1
    assert backup.calls == 1
    blob = caplog.text
    assert "DASHSCOPE_API_KEY_2" in blob
    assert "sk-test-primary" not in blob
    assert "sk-test-backup" not in blob


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        StatusError(401, "Invalid API-key provided.", code="InvalidApiKey"),
        StatusError(400, "InvalidParameter", code="InvalidParameter"),
        TimeoutError("read timed out"),
        ConnectionError("connection refused"),
        StatusError(429, "Requests rate limit exceeded", code="Throttling.RateQuota"),
    ],
)
async def test_complete_does_not_switch_on_non_quota_errors(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    primary = _Client(error=error)
    backup = _Client()
    provider = _provider_with_clients(monkeypatch, primary, backup)
    with pytest.raises(AgentOutputError) as caught:
        await provider.complete("flagship", [{"role": "user", "content": "hi"}])
    assert primary.calls == 1
    assert backup.calls == 0
    blob = str(caught.value)
    assert "sk-test-primary" not in blob
    assert "sk-test-backup" not in blob


@pytest.mark.asyncio
async def test_complete_returns_backup_failure_without_leaking_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    primary = _Client(error=StatusError(429, "exceeded your current quota", code="insufficient_quota"))
    backup = _Client(error=StatusError(403, "account is in good standing sk-test-backup", code="Arrearage"))
    provider = _provider_with_clients(monkeypatch, primary, backup)
    with pytest.raises(AgentOutputError) as caught:
        await provider.complete("flagship", [{"role": "user", "content": "hi"}])
    assert primary.calls == 1
    assert backup.calls == 1
    blob = str(caught.value)
    assert "sk-test-primary" not in blob
    assert "sk-test-backup" not in blob


@pytest.mark.asyncio
async def test_bot_endpoint_does_not_switch_to_workbench_backup(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "dashscope_api_key", "sk-test-primary")
    monkeypatch.setattr(settings, "dashscope_api_key_2", "sk-test-backup")
    monkeypatch.setattr(settings, "dashscope_api_key_3", "sk-test-third")
    provider = DashScopeProvider(load_models())
    seen: list[str] = []

    class _Completions:
        async def create(self, **kwargs):
            seen.append("bot")
            raise StatusError(403, "account is in good standing", code="Arrearage")

    monkeypatch.setattr(
        provider,
        "_bot_client",
        lambda base_url, api_key: SimpleNamespace(chat=SimpleNamespace(completions=_Completions())),
    )
    monkeypatch.setattr(provider, "_client_for_key", lambda key: pytest.fail("must not switch bot calls to workbench backup"))
    with pytest.raises(AgentOutputError):
        await provider.complete(
            "flagship",
            [{"role": "user", "content": "hi"}],
            endpoint={"base_url": load_models().base_url, "api_key": "sk-bot-own-key"},
        )
    assert seen == ["bot"]


@pytest.mark.asyncio
async def test_embed_retries_backup_key_on_quota_error(monkeypatch: pytest.MonkeyPatch) -> None:
    primary = _Client(error=StatusError(403, "free tier exhausted", code="AllocationQuota.FreeTierOnly"))
    backup = _Client()
    provider = _provider_with_clients(monkeypatch, primary, backup)
    vectors = await provider.embed(["hello"])
    assert vectors == [[0.1, 0.2]]
    assert primary.calls == 1
    assert backup.calls == 1


def test_gateway_redacts_backup_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.llm.gateway import _redact

    settings = get_settings()
    monkeypatch.setattr(settings, "dashscope_api_key", "sk-test-primary")
    monkeypatch.setattr(settings, "dashscope_api_key_2", "sk-test-backup")
    monkeypatch.setattr(settings, "dashscope_api_key_3", "sk-test-third")
    red = _redact([{"content": "sk-test-primary and sk-test-backup and sk-test-third"}])
    blob = str(red)
    assert "sk-test-primary" not in blob
    assert "sk-test-backup" not in blob
    assert "sk-test-third" not in blob


@pytest.mark.asyncio
async def test_complete_walks_three_keys_in_order(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    primary = _Client(error=StatusError(403, "account is in good standing", code="Arrearage"))
    backup = _Client(error=StatusError(429, "exceeded your current quota", code="insufficient_quota"))
    third = _Client(text='{"ok":true}')
    provider = _provider_with_clients(monkeypatch, primary, backup, third)
    with caplog.at_level("WARNING"):
        result = await provider.complete("flagship", [{"role": "user", "content": "hi"}])
    assert result.parsed == {"ok": True}
    assert primary.calls == 1
    assert backup.calls == 1
    assert third.calls == 1
    blob = caplog.text
    assert "DASHSCOPE_API_KEY_2" in blob
    assert "DASHSCOPE_API_KEY_3" in blob
    assert "sk-test-primary" not in blob
    assert "sk-test-backup" not in blob
    assert "sk-test-third" not in blob


@pytest.mark.asyncio
async def test_complete_skips_unset_second_key(monkeypatch: pytest.MonkeyPatch) -> None:
    primary = _Client(error=StatusError(403, "free tier exhausted", code="AllocationQuota.FreeTierOnly"))
    third = _Client(text='{"ok":true}')
    provider = _provider_with_clients(monkeypatch, primary, None, third)
    result = await provider.complete("flagship", [{"role": "user", "content": "hi"}])
    assert result.parsed == {"ok": True}
    assert primary.calls == 1
    assert third.calls == 1


@pytest.mark.asyncio
async def test_complete_starts_at_second_key_when_primary_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    backup = _Client(text='{"from":"second"}')
    third = _Client()
    settings = get_settings()
    monkeypatch.setattr(settings, "dashscope_api_key", "")
    monkeypatch.setattr(settings, "dashscope_api_key_2", "sk-test-backup")
    monkeypatch.setattr(settings, "dashscope_api_key_3", "sk-test-third")
    provider = DashScopeProvider(load_models())
    monkeypatch.setattr(provider, "_client_obj", lambda: backup)
    monkeypatch.setattr(provider, "_client_for_key", lambda key: third if key == "sk-test-third" else backup)
    result = await provider.complete("flagship", [{"role": "user", "content": "hi"}])
    assert result.parsed == {"from": "second"}
    assert backup.calls == 1
    assert third.calls == 0


@pytest.mark.asyncio
async def test_complete_returns_third_key_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    primary = _Client(error=StatusError(403, "account is in good standing", code="Arrearage"))
    backup = _Client(error=StatusError(429, "exceeded your current quota", code="insufficient_quota"))
    third = _Client(error=StatusError(403, "account is in good standing sk-test-third", code="Arrearage"))
    provider = _provider_with_clients(monkeypatch, primary, backup, third)
    with pytest.raises(AgentOutputError) as caught:
        await provider.complete("flagship", [{"role": "user", "content": "hi"}])
    assert primary.calls == 1
    assert backup.calls == 1
    assert third.calls == 1
    blob = str(caught.value)
    assert "sk-test-primary" not in blob
    assert "sk-test-backup" not in blob
    assert "sk-test-third" not in blob


def test_configured_key_order_skips_empty_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.llm.dashscope_keys import configured_dashscope_keys

    settings = get_settings()
    monkeypatch.setattr(settings, "dashscope_api_key", "sk-test-primary")
    monkeypatch.setattr(settings, "dashscope_api_key_2", "")
    monkeypatch.setattr(settings, "dashscope_api_key_3", "sk-test-third")
    assert [name for name, _key in configured_dashscope_keys()] == ["DASHSCOPE_API_KEY", "DASHSCOPE_API_KEY_3"]
