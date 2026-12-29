"""Unit tests for the vendor-neutral provider compatibility layer."""

from __future__ import annotations

import ast
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest

from olympus.providers.auth import (
    CredentialPool,
    EndpointTarget,
    PooledProvider,
    apply_url_rewrites,
    read_env_file,
    resolve_env_mapping,
)
from olympus.providers.dialects import (
    AnthropicMessagesDialect,
    OpenAIChatCompat,
    OpenAIChatDialect,
)
from olympus.providers.factory import (
    AnthropicProvider,
    OpenAICompatibleProvider,
    build_provider,
)
from olympus.providers.registry import ProviderRegistry
from olympus.providers.types import (
    ChatMessage,
    HttpStatusError,
    LLMProvider,
    ProviderError,
    ToolCall,
    ToolSpec,
)

_FORBIDDEN_PROVIDER_IMPORTS = (
    "olympus.core",
    "olympus.tools",
    "olympus.harness",
    "olympus.stages",
    "olympus.cli",
)

# Split so this guard test does not match its own source file.
_VENDOR_MARKERS = (
    "bai" + "lian",
    "dash" + "scope",
    "bai" + "lian_api_key",
    "qwen" + "3.8",
)


def _write_providers(path: Path, providers: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"providers": providers}), encoding="utf-8")
    return path


def _build(
    tmp_path: Path,
    *,
    environ: Mapping[str, str],
    providers: Any | None = None,
    **kwargs: Any,
) -> LLMProvider:
    project_path = tmp_path / ".olympus" / "providers.json"
    if providers is not None:
        _write_providers(project_path, providers)
    return build_provider(
        user_providers_path=None,
        project_providers_path=project_path,
        environ=environ,
        **kwargs,
    )


def test_base_module_reexports_neutral_contracts() -> None:
    from olympus.providers import base

    for name in (
        "ChatMessage",
        "LLMProvider",
        "LLMResponse",
        "MockLLMProvider",
        "ToolCall",
        "ToolSpec",
        "UsageStats",
        "canonical_tool_specs",
    ):
        assert hasattr(base, name), name
    assert not hasattr(base, "serialize_tool_schemas_openai")


def test_read_env_file_parses_dotenv_syntax(tmp_path: Path) -> None:
    env_path = tmp_path / "provider.env"
    env_path.write_text(
        "\n".join(
            [
                "# comment",
                'export PRIMARY_KEY="sk-one"',
                "SECONDARY_KEY='sk-two'",
                "BROKEN_LINE",
                "",
                "EMPTY_VALUE=",
            ]
        ),
        encoding="utf-8",
    )
    parsed = read_env_file(env_path)
    assert parsed == {
        "PRIMARY_KEY": "sk-one",
        "SECONDARY_KEY": "sk-two",
        "EMPTY_VALUE": "",
    }
    assert read_env_file(tmp_path / "absent.env") == {}


def test_resolve_env_mapping_precedence(tmp_path: Path) -> None:
    provider_file = tmp_path / "provider.env"
    provider_file.write_text("SHARED=provider\nPROVIDER_ONLY=1\n", encoding="utf-8")
    cwd = tmp_path / "work"
    cwd.mkdir()
    (cwd / ".env").write_text("SHARED=cwd\nCWD_ONLY=1\n", encoding="utf-8")
    override_file = tmp_path / "override.env"
    override_file.write_text("SHARED=override\nOVERRIDE_ONLY=1\n", encoding="utf-8")

    layered = resolve_env_mapping(
        provider_env_file=provider_file,
        cwd=cwd,
        environ={"OLYMPUS_ENV_FILE": str(override_file)},
    )
    assert layered["SHARED"] == "override"
    assert layered["PROVIDER_ONLY"] == "1"
    assert layered["CWD_ONLY"] == "1"
    assert layered["OVERRIDE_ONLY"] == "1"

    local = resolve_env_mapping(provider_env_file=provider_file, cwd=cwd, environ={})
    assert local["SHARED"] == "cwd"

    process = resolve_env_mapping(
        provider_env_file=provider_file,
        cwd=cwd,
        environ={"SHARED": "process", "OLYMPUS_ENV_FILE": str(override_file)},
    )
    assert process["SHARED"] == "process"


def test_apply_url_rewrites_is_suffix_based() -> None:
    rewrites = {"/api/v1": "/compatible-mode/v1"}
    assert (
        apply_url_rewrites("https://host.example.com/api/v1/", rewrites)
        == "https://host.example.com/compatible-mode/v1"
    )
    assert (
        apply_url_rewrites("https://host.example.com/v1", rewrites)
        == "https://host.example.com/v1"
    )
    assert apply_url_rewrites("https://host.example.com/v1/", {}) == "https://host.example.com/v1"


def test_registry_loads_dict_and_list_formats(tmp_path: Path) -> None:
    user_path = tmp_path / "user.json"
    _write_providers(
        user_path,
        {
            "gateway": {
                "dialect": "openai-chat",
                "aliases": ["GW"],
                "default_model": "gateway-model",
                "endpoints": [
                    {
                        "base_url": "https://gateway.example.com/api/v1",
                        "api_key_env": "GATEWAY_API_KEY",
                        "url_suffix_rewrite": {"/api/v1": "/v1"},
                        "headers": {"X-Tenant": "alpha"},
                    }
                ],
            }
        },
    )
    project_path = tmp_path / "project.json"
    _write_providers(
        project_path,
        [
            {"id": "local", "default_model": "local-model", "base_url": "http://127.0.0.1:8000/v1"},
            {"id": "second", "default_model": "second-model", "default": True},
        ],
    )

    registry = ProviderRegistry.load(
        user_providers_path=user_path,
        project_providers_path=project_path,
        environ={},
    )
    spec = registry.get("gateway")
    assert spec is not None
    assert spec.default_model == "gateway-model"
    assert spec.endpoints[0].url_suffix_rewrite == {"/api/v1": "/v1"}
    assert registry.get("gw") is spec
    assert registry.list_ids() == ["anthropic", "gateway", "local", "openai", "second"]
    assert registry.choose_auto({}) == "second"


def test_registry_external_spec_overrides_builtin(tmp_path: Path) -> None:
    user_path = tmp_path / "user.json"
    _write_providers(
        user_path,
        [
            {
                "id": "OpenAI",
                "default_model": "proxy-model",
                "base_url": "https://proxy.example.com/v1",
                "api_key_env": "PROXY_API_KEY",
                "compat": {"max_tokens_field": "max_completion_tokens"},
            }
        ],
    )
    registry = ProviderRegistry.load(
        user_providers_path=user_path,
        project_providers_path=tmp_path / "missing.json",
        environ={},
    )
    spec = registry.get("openai")
    assert spec is not None
    assert spec.id == "openai"
    assert spec.default_model == "proxy-model"
    assert spec.compat == {"max_tokens_field": "max_completion_tokens"}
    assert registry.get("openai-compatible") is None


def test_registry_project_default_beats_user_default(tmp_path: Path) -> None:
    user_path = tmp_path / "user.json"
    project_path = tmp_path / "project.json"
    _write_providers(
        user_path,
        [{"id": "user-default", "default_model": "u", "api_key_env": "U_KEY", "default": True}],
    )
    _write_providers(
        project_path,
        [
            {
                "id": "project-default",
                "default_model": "p",
                "api_key_env": "P_KEY",
                "default": True,
            }
        ],
    )
    registry = ProviderRegistry.load(
        user_providers_path=user_path,
        project_providers_path=project_path,
        environ={},
    )
    assert registry.choose_auto({}) == "project-default"


def test_registry_invalid_spec_does_not_leak_secret_values(tmp_path: Path) -> None:
    bad_path = tmp_path / "bad.json"
    _write_providers(
        bad_path,
        [{"id": "broken", "default_model": "m", "unexpected": "sk-should-not-leak"}],
    )
    with pytest.raises(ProviderError) as excinfo:
        ProviderRegistry.load(
            user_providers_path=bad_path,
            project_providers_path=tmp_path / "missing.json",
            environ={},
        )
    assert "unexpected" in str(excinfo.value)
    assert "sk-should-not-leak" not in str(excinfo.value)


def test_build_provider_auto_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    providers = [
        {
            "id": "gateway",
            "default_model": "gateway-model",
            "base_url": "https://gateway.example.com/v1",
            "api_key_env": "GATEWAY_API_KEY",
        },
        {
            "id": "fallback",
            "default_model": "fallback-model",
            "base_url": "https://fallback.example.com/v1",
            "api_key_env": "FALLBACK_API_KEY",
            "default": True,
        },
    ]

    explicit = _build(
        tmp_path,
        environ={"OLYMPUS_PROVIDER": "anthropic", "OPENAI_API_KEY": "sk-openai"},
        providers=providers,
    )
    assert explicit.model_name == "claude-3-7-sonnet-latest"

    ad_hoc = _build(
        tmp_path,
        environ={
            "OLYMPUS_BASE_URL": "https://adhoc.example.com/v1",
            "OLYMPUS_API_KEY": "sk-adhoc",
        },
        providers=providers,
    )
    assert ad_hoc.model_name == "gpt-4o-mini"
    assert ad_hoc.pool.endpoints == (
        EndpointTarget(api_key="sk-adhoc", base_url="https://adhoc.example.com/v1"),
    )

    keyless_ad_hoc = _build(
        tmp_path / "keyless",
        environ={"OLYMPUS_BASE_URL": "http://127.0.0.1:11434/v1"},
        providers=providers,
    )
    assert keyless_ad_hoc.pool.endpoints == (
        EndpointTarget(api_key="", base_url="http://127.0.0.1:11434/v1"),
    )

    by_process_key = _build(
        tmp_path,
        environ={"GATEWAY_API_KEY": "sk-gateway"},
        providers=providers,
    )
    assert by_process_key.model_name == "gateway-model"
    assert by_process_key.pool.endpoints[0].base_url == "https://gateway.example.com/v1"

    by_default = _build(tmp_path, environ={}, providers=providers)
    assert by_default.model_name == "fallback-model"
    assert by_default.pool.endpoints == ()

    fallback = _build(tmp_path / "clean", environ={})
    assert fallback.model_name == "gpt-4o-mini"


def test_build_provider_ad_hoc_base_url_without_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    provider = build_provider(
        base_url="http://127.0.0.1:8080/v1/",
        api_key="sk-local",
        user_providers_path=None,
        project_providers_path=tmp_path / "missing.json",
        env_file=None,
        environ={},
    )
    assert provider.model_name == "gpt-4o-mini"
    assert provider.pool.endpoints == (
        EndpointTarget(api_key="sk-local", base_url="http://127.0.0.1:8080/v1"),
    )

    keyless = build_provider(
        base_url="http://127.0.0.1:11434/v1",
        user_providers_path=None,
        project_providers_path=tmp_path / "missing.json",
        environ={},
    )
    assert keyless.pool.endpoints == (
        EndpointTarget(api_key="", base_url="http://127.0.0.1:11434/v1"),
    )


def test_build_provider_applies_endpoint_url_rewrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    providers = [
        {
            "id": "gateway",
            "default_model": "gateway-model",
            "endpoints": [
                {
                    "base_url": "https://gateway.example.com/api/v1",
                    "api_key_env": "GATEWAY_API_KEY",
                    "url_suffix_rewrite": {"/api/v1": "/compatible-mode/v1"},
                }
            ],
        }
    ]
    provider = _build(tmp_path, environ={"GATEWAY_API_KEY": "sk-key"}, providers=providers)
    assert provider.pool.endpoints[0].base_url == (
        "https://gateway.example.com/compatible-mode/v1"
    )


def test_build_provider_unknown_name_lists_registry_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ProviderError) as excinfo:
        _build(tmp_path, environ={}, provider="does-not-exist")
    message = str(excinfo.value)
    assert "does-not-exist" in message
    assert "openai" in message
    assert "anthropic" in message


def test_build_provider_without_credentials_fails_on_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    provider = _build(tmp_path, environ={})
    with pytest.raises(ProviderError, match="No credentials"):
        provider.complete(messages=[ChatMessage(role="user", content="hi")])


def test_credential_pool_failover_classification() -> None:
    pool = CredentialPool([])
    assert pool.should_failover(HttpStatusError(401, "u", "")) is True
    assert pool.should_failover(HttpStatusError(402, "u", "")) is True
    assert pool.should_failover(HttpStatusError(403, "u", "")) is True
    assert pool.should_failover(HttpStatusError(429, "u", "")) is True
    assert pool.should_failover(HttpStatusError(400, "u", "Insufficient quota")) is True
    assert pool.should_failover(HttpStatusError(400, "u", "exceeded balance")) is True
    assert pool.should_failover(HttpStatusError(400, "u", "invalid temperature")) is False
    assert pool.should_failover(HttpStatusError(404, "u", "quota")) is False
    assert pool.should_failover(HttpStatusError(500, "u", "quota")) is False


def _completion_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "wire-model",
            "choices": [{"message": {"role": "assistant", "content": "OK"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        },
    )


def _mock_client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _request_body(request: httpx.Request) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(request.content)
    return body


def test_pooled_provider_sticky_failover_across_endpoints() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        authorization = request.headers.get("Authorization", "")
        calls.append((str(request.url), authorization))
        if authorization == "Bearer sk-primary":
            return httpx.Response(429, json={"error": {"message": "Quota exceeded"}})
        if str(request.url).startswith("https://second.example.com/"):
            return httpx.Response(403, json={"error": {"message": "access denied"}})
        return _completion_response()

    pool = CredentialPool(
        [
            EndpointTarget(api_key="sk-primary", base_url="https://first.example.com/v1"),
            EndpointTarget(api_key="sk-backup", base_url="https://second.example.com/v1"),
            EndpointTarget(api_key="sk-final", base_url="https://third.example.com/v1"),
        ]
    )
    provider = PooledProvider(
        model_name="wire-model",
        dialect=OpenAIChatDialect(http_client=_mock_client(handler)),
        pool=pool,
    )

    first = provider.complete(messages=[ChatMessage(role="user", content="hi")])
    assert first.content == "OK"
    assert first.usage.input_tokens == 10
    assert first.raw_model == "wire-model"
    assert pool.active_index == 2
    assert len(calls) == 3

    second = provider.complete(messages=[ChatMessage(role="user", content="again")])
    assert second.content == "OK"
    assert len(calls) == 4
    assert calls[-1] == ("https://third.example.com/v1/chat/completions", "Bearer sk-final")


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (401, {"error": {"message": "invalid api key"}}),
        (402, {"error": {"message": "payment required"}}),
        (403, {"error": {"message": "forbidden"}}),
        (400, {"error": {"message": "Insufficient quota for this key"}}),
    ],
)
def test_pooled_provider_failover_on_credential_and_quota_failures(
    status: int, body: dict[str, Any]
) -> None:
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(str(request.url))
        if str(request.url).startswith("https://first.example.com/"):
            return httpx.Response(status, json=body)
        return _completion_response()

    pool = CredentialPool(
        [
            EndpointTarget(api_key="sk-primary", base_url="https://first.example.com/v1"),
            EndpointTarget(api_key="sk-backup", base_url="https://second.example.com/v1"),
        ]
    )
    provider = PooledProvider(
        model_name="wire-model",
        dialect=OpenAIChatDialect(http_client=_mock_client(handler)),
        pool=pool,
    )

    response = provider.complete(messages=[ChatMessage(role="user", content="hi")])
    assert response.content == "OK"
    assert pool.active_index == 1
    assert attempts == [
        "https://first.example.com/v1/chat/completions",
        "https://second.example.com/v1/chat/completions",
    ]


@pytest.mark.parametrize("status", [400, 404, 500])
def test_pooled_provider_does_not_failover_on_client_errors(status: int) -> None:
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(str(request.url))
        return httpx.Response(status, json={"error": {"message": "invalid parameter"}})

    pool = CredentialPool(
        [
            EndpointTarget(api_key="sk-primary", base_url="https://first.example.com/v1"),
            EndpointTarget(api_key="sk-backup", base_url="https://second.example.com/v1"),
        ]
    )
    provider = PooledProvider(
        model_name="wire-model",
        dialect=OpenAIChatDialect(http_client=_mock_client(handler)),
        pool=pool,
    )
    with pytest.raises(HttpStatusError) as excinfo:
        provider.complete(messages=[ChatMessage(role="user", content="hi")])
    assert excinfo.value.status_code == status
    assert len(attempts) == 1
    assert pool.active_index == 0


def test_pooled_provider_fails_over_anthropic_dialect() -> None:
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(str(request.url))
        if len(attempts) == 1:
            return httpx.Response(401, json={"error": {"message": "invalid x-api-key"}})
        return httpx.Response(
            200,
            json={"model": "claude-test", "content": [{"type": "text", "text": "OK"}]},
        )

    pool = CredentialPool(
        [
            EndpointTarget(api_key="sk-primary", base_url="https://first.example.com"),
            EndpointTarget(api_key="sk-backup", base_url="https://second.example.com"),
        ]
    )
    provider = PooledProvider(
        model_name="claude-test",
        dialect=AnthropicMessagesDialect(http_client=_mock_client(handler)),
        pool=pool,
    )
    response = provider.complete(messages=[ChatMessage(role="user", content="hi")])
    assert response.content == "OK"
    assert pool.active_index == 1
    assert attempts == [
        "https://first.example.com/v1/messages",
        "https://second.example.com/v1/messages",
    ]


def test_openai_dialect_default_compat_omits_optional_fields() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = request.headers
        captured["body"] = _request_body(request)
        return _completion_response()

    dialect = OpenAIChatDialect(http_client=_mock_client(handler))
    dialect.send(
        EndpointTarget(
            api_key="sk-key",
            base_url="https://host.example.com/v1",
            headers={"X-Trace": "trace-1"},
        ),
        model="wire-model",
        messages=[
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=(ToolCall(id="call-1", name="read_file", arguments={"path": "a"}),),
            )
        ],
    )
    body = captured["body"]
    headers = captured["headers"]
    assert headers["Authorization"] == "Bearer sk-key"
    assert headers["X-Trace"] == "trace-1"
    assert body["messages"][0]["content"] is None
    assert body["messages"][0]["tool_calls"][0]["function"]["arguments"] == '{"path": "a"}'
    assert "max_tokens" not in body
    assert "max_completion_tokens" not in body


def test_openai_dialect_keyless_endpoint_omits_authorization_header() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = request.headers
        return _completion_response()

    dialect = OpenAIChatDialect(http_client=_mock_client(handler))
    response = dialect.send(
        EndpointTarget(api_key="", base_url="http://127.0.0.1:11434/v1"),
        model="local-model",
        messages=[ChatMessage(role="user", content="hi")],
    )
    assert response.content == "OK"
    assert "authorization" not in captured["headers"]
    assert "Bearer" not in str(captured["headers"])


def test_openai_dialect_keyless_endpoint_preserves_explicit_authorization_header() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = request.headers
        return _completion_response()

    dialect = OpenAIChatDialect(http_client=_mock_client(handler))
    dialect.send(
        EndpointTarget(
            api_key="",
            base_url="http://127.0.0.1:11434/v1",
            headers={"Authorization": "Bearer custom-token"},
        ),
        model="local-model",
        messages=[ChatMessage(role="user", content="hi")],
    )
    assert captured["headers"]["Authorization"] == "Bearer custom-token"


def test_openai_dialect_compat_flags_shape_payload() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = _request_body(request)
        return _completion_response()

    dialect = OpenAIChatDialect(
        compat=OpenAIChatCompat(
            max_tokens_field="max_completion_tokens",
            include_tool_result_name=True,
            non_null_assistant_content=True,
        ),
        max_tokens=256,
        http_client=_mock_client(handler),
    )
    tools = (ToolSpec(name="read_file", description="Read", parameters={"type": "object"}),)
    dialect.send(
        EndpointTarget(api_key="sk-key", base_url="https://host.example.com/v1"),
        model="wire-model",
        messages=[
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=(ToolCall(id="call-1", name="read_file", arguments={"path": "a"}),),
            ),
            ChatMessage(role="tool", content="body", tool_call_id="call-1", name="read_file"),
        ],
        tools=tools,
    )
    body = captured["body"]
    assert body["max_completion_tokens"] == 256
    assert body["messages"][0]["content"] == ""
    assert body["messages"][1]["name"] == "read_file"
    assert body["tools"][0]["function"]["name"] == "read_file"


def test_openai_dialect_max_tokens_field_switch() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = _request_body(request)
        return _completion_response()

    dialect = OpenAIChatDialect(
        compat=OpenAIChatCompat(max_tokens_field="max_tokens"),
        max_tokens=128,
        http_client=_mock_client(handler),
    )
    dialect.send(
        EndpointTarget(api_key="sk-key", base_url="https://host.example.com/v1"),
        model="wire-model",
        messages=[ChatMessage(role="user", content="hi")],
    )
    assert captured["body"]["max_tokens"] == 128
    assert "max_completion_tokens" not in captured["body"]


def test_openai_chat_compat_extra_body_passthrough() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = _request_body(request)
        return _completion_response()

    compat = OpenAIChatCompat.from_mapping(
        {
            "non_null_assistant_content": True,
            "extra_body": {"enable_thinking": False, "model": "should-not-override"},
        }
    )
    dialect = OpenAIChatDialect(compat=compat, http_client=_mock_client(handler))
    dialect.send(
        EndpointTarget(api_key="sk-key", base_url="https://host.example.com/v1"),
        model="wire-model",
        messages=[ChatMessage(role="user", content="hello")],
    )
    body = captured["body"]
    assert body["enable_thinking"] is False
    assert body["model"] == "wire-model"
    assert body["messages"] == [{"role": "user", "content": "hello"}]


def test_openai_dialect_serializes_tools_canonically() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = _request_body(request)
        return _completion_response()

    dialect = OpenAIChatDialect(http_client=_mock_client(handler))
    tools = (
        ToolSpec(name="write_file", description="Write", parameters={"type": "object", "b": 1}),
        ToolSpec(name="read_file", description="Read", parameters={"type": "object", "a": 1}),
    )
    dialect.send(
        EndpointTarget(api_key="sk-key", base_url="https://host.example.com/v1"),
        model="wire-model",
        messages=[ChatMessage(role="user", content="hi")],
        tools=tools,
    )
    serialized = captured["body"]["tools"]
    assert [t["function"]["name"] for t in serialized] == ["read_file", "write_file"]
    assert serialized[0]["function"]["parameters"] == {"a": 1, "type": "object"}


def test_anthropic_dialect_serializes_messages_and_tools() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = request.headers
        captured["body"] = _request_body(request)
        return httpx.Response(
            200,
            json={
                "model": "claude-test",
                "content": [
                    {"type": "text", "text": "hello"},
                    {
                        "type": "tool_use",
                        "id": "tool-1",
                        "name": "read_file",
                        "input": {"path": "a"},
                    },
                ],
                "usage": {"input_tokens": 3, "output_tokens": 4},
            },
        )

    dialect = AnthropicMessagesDialect(max_tokens=512, http_client=_mock_client(handler))
    endpoint = EndpointTarget(
        api_key="sk-anthropic",
        base_url="https://anthropic.example.com/",
        headers={"X-Trace": "trace-1"},
    )
    tools = (ToolSpec(name="read_file", description="Read", parameters={"type": "object"}),)
    response = dialect.send(
        endpoint,
        model="claude-test",
        messages=[
            ChatMessage(role="system", content="be brief"),
            ChatMessage(role="user", content="hi"),
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=(ToolCall(id="tool-1", name="read_file", arguments={"path": "a"}),),
            ),
            ChatMessage(role="tool", content="file body", tool_call_id="tool-1"),
        ],
        tools=tools,
        temperature=0.2,
    )
    assert captured["url"] == "https://anthropic.example.com/v1/messages"
    assert captured["headers"]["x-api-key"] == "sk-anthropic"
    assert captured["headers"]["anthropic-version"] == "2023-06-01"
    assert captured["headers"]["X-Trace"] == "trace-1"

    body = captured["body"]
    assert body["max_tokens"] == 512
    assert body["system"] == "be brief"
    assert body["temperature"] == 0.2
    assert body["messages"][0] == {"role": "user", "content": "hi"}
    assert body["messages"][1]["content"][0]["type"] == "tool_use"
    assert body["messages"][2]["content"][0] == {
        "type": "tool_result",
        "tool_use_id": "tool-1",
        "content": "file body",
    }
    assert body["tools"][0]["input_schema"] == {"type": "object"}

    assert response.content == "hello"
    assert response.tool_calls[0].arguments == {"path": "a"}
    assert response.usage.input_tokens == 3
    assert response.usage.output_tokens == 4
    assert response.raw_model == "claude-test"


def test_anthropic_dialect_keyless_endpoint_omits_api_key_header() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = request.headers
        return httpx.Response(
            200,
            json={"model": "claude-test", "content": [{"type": "text", "text": "ok"}]},
        )

    dialect = AnthropicMessagesDialect(http_client=_mock_client(handler))
    response = dialect.send(
        EndpointTarget(api_key="", base_url="http://127.0.0.1:8080"),
        model="local-claude",
        messages=[ChatMessage(role="user", content="hi")],
    )
    assert response.content == "ok"
    assert "x-api-key" not in captured["headers"]


def test_anthropic_dialect_keyless_endpoint_preserves_explicit_api_key_header() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = request.headers
        return httpx.Response(
            200,
            json={"model": "claude-test", "content": [{"type": "text", "text": "ok"}]},
        )

    dialect = AnthropicMessagesDialect(http_client=_mock_client(handler))
    dialect.send(
        EndpointTarget(
            api_key="",
            base_url="http://127.0.0.1:8080",
            headers={"X-Api-Key": "gateway-token"},
        ),
        model="local-claude",
        messages=[ChatMessage(role="user", content="hi")],
    )
    assert captured["headers"]["x-api-key"] == "gateway-token"


def test_anthropic_dialect_serializes_tools_canonically() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = _request_body(request)
        return httpx.Response(
            200,
            json={"model": "claude-test", "content": [{"type": "text", "text": "ok"}]},
        )

    dialect = AnthropicMessagesDialect(http_client=_mock_client(handler))
    tools = (
        ToolSpec(name="write_file", description="Write", parameters={"type": "object", "b": 1}),
        ToolSpec(name="read_file", description="Read", parameters={"type": "object", "a": 1}),
    )
    dialect.send(
        EndpointTarget(api_key="sk-anthropic", base_url="https://anthropic.example.com"),
        model="claude-test",
        messages=[ChatMessage(role="user", content="hi")],
        tools=tools,
    )
    serialized = captured["body"]["tools"]
    assert [t["name"] for t in serialized] == ["read_file", "write_file"]
    assert serialized[0]["input_schema"] == {"a": 1, "type": "object"}


def test_anthropic_dialect_raises_http_status_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid credential"}})

    dialect = AnthropicMessagesDialect(http_client=_mock_client(handler))
    with pytest.raises(HttpStatusError) as excinfo:
        dialect.send(
            EndpointTarget(api_key="sk-secret-value", base_url="https://anthropic.example.com"),
            model="claude-test",
            messages=[ChatMessage(role="user", content="hi")],
        )
    error = excinfo.value
    assert error.status_code == 401
    assert error.url == "https://anthropic.example.com/v1/messages"
    assert "invalid credential" in error.body_preview
    assert "sk-secret-value" not in str(error)


def test_providers_package_does_not_import_core_layers() -> None:
    providers_root = Path(__file__).resolve().parents[2] / "src" / "olympus" / "providers"
    modules = sorted(providers_root.rglob("*.py"))
    assert modules, "providers package must contain modules"

    offenders: list[str] = []
    for path in modules:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            imported: Sequence[str] = ()
            if isinstance(node, ast.Import):
                imported = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                imported = [node.module]
            for module in imported:
                if any(
                    module == forbidden or module.startswith(f"{forbidden}.")
                    for forbidden in _FORBIDDEN_PROVIDER_IMPORTS
                ):
                    offenders.append(f"{path.relative_to(providers_root)}: {module}")
    assert offenders == []


def test_no_vendor_specific_references_in_source_or_tests() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    scanned = sorted(
        path
        for base in (repo_root / "src", repo_root / "tests")
        for path in base.rglob("*.py")
    )
    assert scanned, "expected Python sources to scan"

    offenders: list[str] = []
    for path in scanned:
        text = path.read_text(encoding="utf-8").lower()
        for marker in _VENDOR_MARKERS:
            if marker in text:
                offenders.append(f"{path.relative_to(repo_root)}: {marker}")
    assert offenders == []


def test_convenience_providers_build_expected_dialects() -> None:
    openai_provider = OpenAICompatibleProvider(
        model="wire-model",
        endpoints=[EndpointTarget(api_key="sk-openai", base_url="https://openai.example.com/v1")],
    )
    anthropic_provider = AnthropicProvider(
        model="claude-test",
        endpoints=[EndpointTarget(api_key="sk-anthropic", base_url="https://anthropic.example.com")],
    )

    assert openai_provider.model_name == "wire-model"
    assert isinstance(openai_provider.dialect, OpenAIChatDialect)
    assert openai_provider.pool.endpoints == (
        EndpointTarget(api_key="sk-openai", base_url="https://openai.example.com/v1"),
    )

    assert anthropic_provider.model_name == "claude-test"
    assert isinstance(anthropic_provider.dialect, AnthropicMessagesDialect)
    assert anthropic_provider.dialect.max_tokens == 4096
    assert anthropic_provider.pool.endpoints == (
        EndpointTarget(api_key="sk-anthropic", base_url="https://anthropic.example.com"),
    )


def test_dialects_preserve_credential_precedence_and_suppress_env_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_ORG_ID", "env-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "env-project")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "env-token")

    seen: list[tuple[list[str], list[str], str | None, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                request.headers.get_list("authorization"),
                request.headers.get_list("x-api-key"),
                request.headers.get("openai-organization"),
                request.headers.get("openai-project"),
            )
        )
        if request.url.path.endswith("/messages"):
            return httpx.Response(200, json={"content": [{"type": "text", "text": "ok"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = _mock_client(handler)
    OpenAIChatDialect(http_client=client).send(
        EndpointTarget("", "https://gateway.invalid", {"authorization": "Bearer explicit"}),
        model="m",
        messages=[ChatMessage(role="user", content="hi")],
    )
    OpenAIChatDialect(http_client=client).send(
        EndpointTarget("sk-endpoint", "https://gateway.invalid", {"Authorization": "Bearer other"}),
        model="m",
        messages=[ChatMessage(role="user", content="hi")],
    )
    AnthropicMessagesDialect(http_client=client).send(
        EndpointTarget("sk-endpoint", "https://gateway.invalid", {"x-api-key": "explicit"}),
        model="m",
        messages=[ChatMessage(role="user", content="hi")],
    )
    assert seen == [
        (["Bearer explicit"], [], None, None),
        (["Bearer sk-endpoint"], [], None, None),
        ([], ["explicit"], None, None),
    ]


def test_dialects_handle_gateway_quirks_and_unwrap_transport_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def openai_quirks(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "t1",
                                    "type": "function",
                                    "function": {"name": "f", "arguments": {"x": 1}},
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": "3"},
            },
        )

    openai_resp = OpenAIChatDialect(http_client=_mock_client(openai_quirks)).send(
        EndpointTarget("sk-test", "https://gateway.invalid"),
        model="m",
        messages=[ChatMessage(role="user", content="hi")],
    )
    assert openai_resp.tool_calls[0].arguments == {"x": 1}
    assert openai_resp.usage.input_tokens == 3
    assert openai_resp.usage.output_tokens == 0

    captured_system: list[Any] = []

    def anthropic_quirks(request: httpx.Request) -> httpx.Response:
        captured_system.append(json.loads(request.content).get("system"))
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "other"},
                    {"type": "text", "text": "ok"},
                    {"type": "tool_use", "id": "t2", "name": "g"},
                ],
                "usage": {"input_tokens": "4"},
            },
        )

    anthropic_resp = AnthropicMessagesDialect(http_client=_mock_client(anthropic_quirks)).send(
        EndpointTarget("sk-test", "https://gateway.invalid"),
        model="m",
        messages=[ChatMessage(role="system", content=""), ChatMessage(role="user", content="hi")],
    )
    assert captured_system == [""]
    assert anthropic_resp.content == "ok"
    assert anthropic_resp.tool_calls[0].arguments == {}
    assert anthropic_resp.usage.input_tokens == 4
    assert anthropic_resp.usage.output_tokens == 0

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(httpx.ReadTimeout) as openai_timeout:
        OpenAIChatDialect(http_client=_mock_client(timeout_handler)).send(
            EndpointTarget("sk-test", "https://gateway.invalid"),
            model="m",
            messages=[ChatMessage(role="user", content="hi")],
        )
    assert openai_timeout.value.__cause__ is None
    with pytest.raises(httpx.ReadTimeout) as anthropic_timeout:
        AnthropicMessagesDialect(http_client=_mock_client(timeout_handler)).send(
            EndpointTarget("sk-test", "https://gateway.invalid"),
            model="m",
            messages=[ChatMessage(role="user", content="hi")],
        )
    assert anthropic_timeout.value.__cause__ is None

    hosts: list[str] = []

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(307, headers={"Location": "https://other.invalid/v1/messages"})

    monkeypatch.setattr(
        httpx.Client,
        "_transport_for_url",
        lambda self, url: httpx.MockTransport(redirect_handler),
    )
    with pytest.raises(HttpStatusError) as excinfo:
        AnthropicMessagesDialect().send(
            EndpointTarget("sk-secret", "https://gateway.invalid"),
            model="m",
            messages=[ChatMessage(role="user", content="hi")],
        )
    assert excinfo.value.status_code == 307
    assert hosts == ["gateway.invalid"]


def test_keepalive_http_client_sets_socket_options_and_long_read_timeout() -> None:
    import socket

    from olympus.providers.dialects.http import (
        DEFAULT_READ_TIMEOUT_SECONDS,
        build_keepalive_httpx_client,
        tcp_keepalive_socket_options,
    )

    assert DEFAULT_READ_TIMEOUT_SECONDS >= 300.0
    opts = tcp_keepalive_socket_options()
    assert (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1) in opts
    idle_opt = getattr(socket, "TCP_KEEPIDLE", None) or getattr(socket, "TCP_KEEPALIVE", None)
    if idle_opt is not None:
        idle_values = [
            val for lvl, opt, val in opts if lvl == socket.IPPROTO_TCP and opt == idle_opt
        ]
        assert idle_values and 15 <= idle_values[0] <= 30

    client = build_keepalive_httpx_client()
    try:
        assert client.timeout.read is not None and client.timeout.read >= 300.0
        assert client.timeout.connect is not None and client.timeout.connect <= 30.0
        pool = getattr(client._transport, "_pool", None)
        assert pool is not None
        assert getattr(pool, "_socket_options", None) == opts
    finally:
        client.close()


def test_openai_dialect_enable_thinking_false_streaming_and_fallback() -> None:
    seen_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_bodies.append(body)
        if body.get("stream"):
            sse = (
                'data: {"id":"1","object":"chat.completion.chunk","model":"m-stream",'
                '"choices":[{"index":0,"delta":{"role":"assistant",'
                '"content":"{\\"action\\": "}}]}\n\n'
                'data: {"id":"1","object":"chat.completion.chunk","model":"m-stream",'
                '"choices":[{"index":0,"delta":{"content":"\\"approve\\"}"}}],'
                '"usage":{"prompt_tokens":12,"completion_tokens":5}}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=sse)
        return httpx.Response(
            200,
            json={
                "model": "m-unary",
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        dialect = OpenAIChatDialect(http_client=client)
        endpoint = EndpointTarget("sk-test", "https://gateway.invalid/v1")

        # Default core call leaves thinking untouched (no enable_thinking injected).
        default_resp = dialect.send(
            endpoint,
            model="m",
            messages=[ChatMessage(role="user", content="plan")],
        )
        assert default_resp.content == "ok"
        assert "enable_thinking" not in seen_bodies[-1]
        assert seen_bodies[-1].get("stream") is not True

        # Classification call explicitly disables thinking and uses streaming.
        stream_resp = dialect.send(
            endpoint,
            model="m",
            messages=[ChatMessage(role="user", content="classify")],
            enable_thinking=False,
            stream=True,
            timeout=30.0,
        )
        assert stream_resp.content == '{"action": "approve"}'
        assert stream_resp.raw_model == "m-stream"
        assert stream_resp.usage.input_tokens == 12
        assert stream_resp.usage.output_tokens == 5
        assert seen_bodies[-1].get("enable_thinking") is False
        assert seen_bodies[-1].get("stream") is True
    finally:
        client.close()

    # Strict endpoint rejecting unknown enable_thinking retries cleanly without it.
    strict_bodies: list[dict[str, Any]] = []

    def strict_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        strict_bodies.append(body)
        if "enable_thinking" in body:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": "Unrecognized request argument supplied: enable_thinking"
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "model": "strict-m",
                "choices": [{"message": {"role": "assistant", "content": "fallback-ok"}}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 1},
            },
        )

    strict_client = httpx.Client(transport=httpx.MockTransport(strict_handler))
    try:
        resp = OpenAIChatDialect(http_client=strict_client).send(
            EndpointTarget("sk-test", "https://gateway.invalid/v1"),
            model="strict-m",
            messages=[ChatMessage(role="user", content="classify")],
            enable_thinking=False,
        )
        assert resp.content == "fallback-ok"
        assert len(strict_bodies) == 2
        assert strict_bodies[0].get("enable_thinking") is False
        assert "enable_thinking" not in strict_bodies[1]
    finally:
        strict_client.close()


def test_resolve_external_gateway_from_env_falls_back_to_default_base_urls() -> None:
    from olympus.providers.factory import resolve_external_gateway_from_env

    openai_only = resolve_external_gateway_from_env({"OPENAI_API_KEY": "sk-test"}, "gpt-5.4")
    assert openai_only is not None
    assert openai_only.api == "openai-completions"
    assert openai_only.base_url == "https://api.openai.com/v1"
    assert openai_only.api_key_env == "OPENAI_API_KEY"
    assert openai_only.model_id == "gpt-5.4"
    assert openai_only.is_custom_endpoint is False

    anthropic_only = resolve_external_gateway_from_env(
        {"ANTHROPIC_API_KEY": "sk-ant-test"}, "claude-sonnet-4"
    )
    assert anthropic_only is not None
    assert anthropic_only.api == "anthropic-messages"
    assert anthropic_only.base_url == "https://api.anthropic.com"
    assert anthropic_only.api_key_env == "ANTHROPIC_API_KEY"
    assert anthropic_only.model_id == "claude-sonnet-4"
    assert anthropic_only.is_custom_endpoint is False

    prefixed_anthropic = resolve_external_gateway_from_env(
        {"OPENAI_API_KEY": "sk-oai", "ANTHROPIC_API_KEY": "sk-ant"},
        "anthropic/claude-opus-4",
    )
    assert prefixed_anthropic is not None
    assert prefixed_anthropic.api == "anthropic-messages"
    assert prefixed_anthropic.base_url == "https://api.anthropic.com"
    assert prefixed_anthropic.model_id == "claude-opus-4"

    explicit_override = resolve_external_gateway_from_env(
        {"OPENAI_API_KEY": "sk-test", "OPENAI_BASE_URL": "https://proxy.local/v1"},
        "gpt-5.4",
    )
    assert explicit_override is not None
    assert explicit_override.base_url == "https://proxy.local/v1"

    assert resolve_external_gateway_from_env({}, "gpt-5.4") is None
