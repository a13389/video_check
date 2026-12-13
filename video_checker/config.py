"""集中保存服务商配置、密钥解析和请求常量。

把经常需要调整的地址、模型名和次数限制放在这里，可以避免在业务代码中
到处寻找“魔法数字”。需要新增服务商时，通常只需要修改 PROVIDERS。
"""

import os
from typing import Final, Literal, TypedDict

from .settings import (
    ConfigurationNotFoundError,
    ConfigurationValidationError,
    activate_configuration,
    load_configurations,
    save_configuration,
    save_settings,
)


ProviderName = Literal["dashscope", "gemini"]


class ProviderConfig(TypedDict):
    """描述一个服务商配置字典中应该包含哪些字段。

    TypedDict 只是类型提示，帮助编辑器和开发者发现字段名写错；
    程序运行时，配置仍然是普通字典，不会额外创建特殊对象。

    字段说明：
        base_url: OpenAI 兼容接口的地址。
        model: 默认使用的视觉模型名称。
        key_env: 保存该服务商 API 密钥的环境变量名称。
    """

    base_url: str
    model: str
    key_env: str


# PROVIDERS 的键就是命令行 --provider 可以填写的值。
# 两个服务商都兼容 OpenAI Chat Completions 协议，所以可以复用同一套请求代码。
# Final 是“请把这个名称当作常量”的提示，表示后续代码不应重新给整个变量赋值。
PROVIDERS: Final[dict[str, ProviderConfig]] = {
    # 阿里云百炼：国内网络通常可以直接访问。
    "dashscope": {
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen3-vl-plus",
        "key_env": "DASHSCOPE_API_KEY",
    },
    # Google Gemini：需要当前网络能够访问 Google。
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "model": "gemini-flash-latest",
        "key_env": "GEMINI_API_KEY",
    },
}

# 单次模型请求最多携带 16 张图片；超过时会均匀抽样，而不是直接截断末尾图片。
MAX_FRAMES_PER_CALL: Final = 16

# 单次 HTTP 请求最多等待 120 秒，避免网络异常时程序无限等待。
REQUEST_TIMEOUT: Final = 120

# 模型配置页的连通性测试只发一条最小消息，超时收紧到 30 秒，避免“测试中…”悬挂太久。
TEST_REQUEST_TIMEOUT: Final = 30

# /detect 的整个 multipart 请求体上限为 1 GiB，包含表单边界等开销。
MAX_VIDEO_UPLOAD_BYTES: Final = 1073741824

# 一个视频段最多尝试 3 次，包括第一次请求和后续重试。
MAX_ATTEMPTS: Final = 3

# 时间线会话一次分析的行为数与两类状态的心跳宽限期。
MAX_BEHAVIORS_PER_SESSION: Final = 8
SESSION_STALE_SECONDS: Final = 30
STOPPING_STALE_SECONDS: Final = 400


class ProviderConfigError(ValueError):
    """服务商不受支持或对应 API 密钥未配置。"""


def resolve_provider(provider: str, model: str | None = None) -> tuple[ProviderConfig, str]:
    """解析服务商配置和密钥，不直接终止进程，方便 CLI 与 Web 服务分别处理。"""
    if provider not in PROVIDERS:
        raise ProviderConfigError(f"不支持的服务商: {provider}")

    config = PROVIDERS[provider]
    api_key = os.environ.get(config["key_env"])
    if not api_key:
        raise ProviderConfigError(f"请先设置环境变量 {config['key_env']}")

    if model:
        config = {**config, "model": model}
    return config, api_key


def mask_api_key(api_key: str) -> str:
    """生成用于配置页展示的不可逆掩码，不返回完整密钥。"""
    if not api_key:
        return ""
    if len(api_key) <= 4:
        return "*" * len(api_key)
    if len(api_key) <= 8:
        return f"{api_key[0]}****{api_key[-1]}"
    return f"{api_key[:4]}****{api_key[-4:]}"


def get_web_settings() -> dict:
    """获取全部网页配置的安全表示，绝不包含 API Key 原文。"""
    active_id, stored = load_configurations()
    active = next((item for item in stored if item["id"] == active_id), None)
    if active is None and stored:
        active = stored[-1]
    if active and active["provider"] not in PROVIDERS:
        active = None

    providers = {}
    for name, defaults in PROVIDERS.items():
        # 同一服务商可能有多条配置，旧 providers 字段保留最新的一条。
        saved = next(
            (item for item in reversed(stored) if item["provider"] == name), None
        )
        if active and active["provider"] == name:
            saved = active
        api_key = saved["api_key"] if saved else ""
        providers[name] = {
            "model": saved["model"] if saved else defaults["model"],
            "has_api_key": bool(api_key),
            "api_key_masked": mask_api_key(api_key),
        }

    configurations = [
        {
            "id": item["id"],
            "provider": item["provider"],
            "model": item["model"],
            "has_api_key": bool(item["api_key"]),
            "api_key_masked": mask_api_key(item["api_key"]),
            "is_active": bool(active and item["id"] == active["id"]),
        }
        for item in stored
        if item["provider"] in PROVIDERS
    ]
    active_provider = active["provider"] if active else "dashscope"
    return {
        "provider": active_provider,
        "model": active["model"] if active else providers[active_provider]["model"],
        "has_api_key": bool(active["api_key"]) if active else False,
        "api_key_masked": mask_api_key(active["api_key"]) if active else "",
        "providers": providers,
        "configurations": configurations,
    }


def save_web_settings(
    provider: ProviderName,
    model: str,
    api_key: str | None = None,
    *,
    clear_api_key: bool = False,
) -> dict:
    """兼容旧接口：保存并启用服务商配置，然后返回脱敏后的最新配置。"""
    save_settings(
        provider,
        model.strip(),
        api_key,
        clear_api_key=clear_api_key,
    )
    return get_web_settings()


def create_web_configuration(
    provider: ProviderName,
    model: str,
    api_key: str | None = None,
    *,
    clear_api_key: bool = False,
) -> dict:
    """新增一条独立模型配置并启用。"""
    save_configuration(
        provider,
        model.strip(),
        api_key,
        clear_api_key=clear_api_key,
    )
    return get_web_settings()


def update_web_configuration(
    configuration_id: int,
    provider: ProviderName,
    model: str,
    api_key: str | None = None,
    *,
    clear_api_key: bool = False,
) -> dict:
    """编辑指定模型配置并启用。"""
    save_configuration(
        provider,
        model.strip(),
        api_key,
        configuration_id=configuration_id,
        clear_api_key=clear_api_key,
    )
    return get_web_settings()


def activate_web_configuration(configuration_id: int) -> dict:
    """启用已保存的模型配置。"""
    activate_configuration(configuration_id)
    return get_web_settings()


def resolve_saved_configuration(configuration_id: int) -> tuple[ProviderConfig, str]:
    """按 ID 解析一条已保存的模型配置（含其已保存密钥），供连通性测试使用。

    与 resolve_online_provider 不同：只看指定行，不看当前启用项，
    密钥只用该行已保存的值，不回退环境变量。
    """
    _, stored = load_configurations()
    row = next((item for item in stored if item["id"] == configuration_id), None)
    if row is None:
        raise ConfigurationNotFoundError("模型配置不存在")
    provider = row["provider"]
    if provider not in PROVIDERS:
        raise ConfigurationValidationError(f"不支持的服务商: {provider}")
    if not row["api_key"]:
        raise ConfigurationValidationError("该配置尚未保存 API Key")
    config = {**PROVIDERS[provider], "model": row["model"]}
    return config, row["api_key"]


def resolve_online_provider(
    provider: ProviderName | None = None,
    model: str | None = None,
) -> tuple[ProviderName, ProviderConfig, str]:
    """解析在线请求配置：当前 SQLite 配置优先，环境变量作为密钥后备。

    provider 和 model 参数保留给已有 API 调用方覆盖；网页端不传这两个参数，
    因而始终使用配置页中启用的那条服务商与模型配置。CLI 不使用此函数。
    """
    if provider is not None and provider not in PROVIDERS:
        raise ProviderConfigError(f"不支持的服务商: {provider}")

    active_id, stored = load_configurations()
    active = next((item for item in stored if item["id"] == active_id), None)
    if active is None and stored:
        active = stored[-1]
    if active and active["provider"] not in PROVIDERS:
        active = None

    if provider is not None:
        selected = provider
        saved = next(
            (item for item in reversed(stored) if item["provider"] == provider), None
        )
        if active and active["provider"] == provider:
            saved = active
    elif active:
        selected = active["provider"]
        saved = active
    else:
        selected = "dashscope"
        saved = None

    defaults = PROVIDERS[selected]
    selected_model = model or (saved["model"] if saved else defaults["model"])
    config = {**defaults, "model": selected_model}
    api_key = (saved["api_key"] if saved else "") or os.environ.get(
        defaults["key_env"]
    )
    if not api_key:
        raise ProviderConfigError(
            f"请先在“模型配置”页面保存 {selected} 的 API Key，"
            f"或设置环境变量 {defaults['key_env']}"
        )
    return selected, config, api_key
