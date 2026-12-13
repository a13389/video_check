"""模型审核：准备图片和提示词、解析回答、并发处理视频分段。

这里使用 OpenAI 兼容接口。虽然服务商可以是阿里云或 Google，但只要接口协议兼容，
请求消息的写法就基本相同。
"""

import base64
import json
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from .config import (
    MAX_ATTEMPTS,
    MAX_FRAMES_PER_CALL,
    REQUEST_TIMEOUT,
    TEST_REQUEST_TIMEOUT,
    ProviderConfig,
)
from .media import Segment

# 一个分段结果至少是包含 start、end 等键的字典，模型字段的值类型不完全固定。
SegmentResult = dict[str, Any]

# 进度回调是一个函数：接收分段结果，不返回值。CLI 会用它打印实时进度。
ProgressCallback = Callable[[SegmentResult], None]


def sample_indices(length: int, max_n: int = MAX_FRAMES_PER_CALL) -> list[int]:
    """返回覆盖整个序列的均匀抽样下标，小序列保持全部顺序。"""
    if length <= max_n:
        return list(range(length))
    step = length / max_n
    return [int(index * step) for index in range(max_n)]


def sample_frames(paths: list[str], max_n: int = MAX_FRAMES_PER_CALL) -> list[str]:
    """把一段内的图片均匀缩减到最多 max_n 张。

    参数：
        paths: 按时间排列的图片路径。
        max_n: 最多保留多少张，默认使用全局上限 16。

    返回：
        图片路径列表。未超限时直接返回原列表；超限时从整个时间段均匀选取，
        避免只保留开头而遗漏后面发生的行为。
    """
    if len(paths) <= max_n:
        return paths

    # 例如 40 张图保留 16 张，step=2.5；选取位置为 0、2、5、7……。
    return [paths[index] for index in sample_indices(len(paths), max_n)]


def encode_image(path: str) -> str:
    """读取本地 JPEG 文件并编码为 Base64 文本。

    API 请求需要传输文本 JSON，不能直接塞进一个本地文件对象。
    Base64 可以把图片的二进制内容转换成字符串，再嵌入请求中。
    """
    # "rb" 表示以二进制只读方式打开；with 会在读取结束后自动关闭文件。
    with open(path, "rb") as file:
        # b64encode 返回 bytes，decode() 再转成可放入 JSON 的普通字符串。
        return base64.b64encode(file.read()).decode()


def build_prompt(behavior: str, start: float, end: float) -> str:
    """构造单个视频段的审核提示词。

    提示词明确告诉模型：时间范围是什么、要寻找什么行为、必须返回哪些字段。
    要求只根据画面作答，可以减少把“不确定”误判成“检出”的情况。
    """
    # f-string 会把 behavior、start、end 的实际值填入文本。
    # 最后的双花括号 {{ }} 是转义写法，模型实际看到的是单花括号 JSON 示例。
    return f"""你是视频内容审核助手。以下是视频 {start:.0f}s–{end:.0f}s 的连续帧（按时间顺序）。
判断该片段中是否出现行为：【{behavior}】。

要求：
1. 只依据画面证据，不要臆测；帧之间看不清或无法确定时，found 设为 false 并在 evidence 说明。
2. 严格只输出一个 JSON 对象，不要输出任何其他文字：
{{"found": true/false, "confidence": "high/medium/low", "evidence": "一句话描述看到的画面依据（人物在做什么、位置）"}}"""


def parse_model_response(text: str) -> SegmentResult:
    """从模型回答中提取 JSON 并转换为 Python 字典。

    理想情况下模型只返回 JSON；但偶尔会添加解释或 Markdown 代码块。
    因此先找出第一个左花括号到最后一个右花括号之间的内容，再进行解析。
    如果找不到 JSON，就抛出 ValueError，由上层重试逻辑处理。
    """
    # 正则中的 .* 表示匹配中间任意内容；re.S 让换行也能被匹配。
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        # 错误信息只截取前 200 个字符，避免过长的模型回复占满日志。
        raise ValueError(f"回复不是 JSON: {text[:200]}")
    return json.loads(match.group())


def build_message_content(behavior: str, start: float, end: float, paths: list[str]) -> list[dict[str, Any]]:
    """把提示词和代表帧组装成多模态请求内容。

    返回列表的第一项是文字，后面的每一项都是一张图片。
    图片不会先上传到额外的文件服务，而是以 data URL 的形式直接放入请求。
    """
    content: list[dict[str, Any]] = [
        {"type": "text", "text": build_prompt(behavior, start, end)}
    ]
    for path in sample_frames(paths):
        content.append({
            "type": "image_url",
            # data:image/jpeg;base64,... 告诉接口：后面是一段 JPEG 图片的 Base64 数据。
            "image_url": {"url": f"data:image/jpeg;base64,{encode_image(path)}"},
        })
    return content


def _as_text(value: Any) -> str:
    """把模型字段转换为可安全打印和切片的文本。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _segment_error(start: float, end: float, error: Exception) -> SegmentResult:
    """生成单分段失败记录；found=False 在这里不代表确认未检出。"""
    return {
        "start": start,
        "end": end,
        "found": False,
        "confidence": "error",
        "evidence": f"调用失败: {error}",
    }


def _normalize_model_result(result: Any, start: float, end: float) -> SegmentResult:
    """校验模型字段，并始终使用程序记录的分段起止时间。"""
    if not isinstance(result, dict):
        raise ValueError("模型回复的 JSON 顶层必须是对象")

    found = result.get("found")
    if type(found) is not bool:
        raise ValueError("模型返回的 found 必须是布尔值")

    # 使用白名单组装结果，模型不能覆盖 start/end，也不能注入额外报告字段。
    return {
        "start": start,
        "end": end,
        "found": found,
        "confidence": _as_text(result.get("confidence")),
        "evidence": _as_text(result.get("evidence")),
    }


def call_segment(
    provider_cfg: ProviderConfig,
    api_key: str,
    behavior: str,
    start: float,
    end: float,
    paths: list[str],
) -> SegmentResult:
    """调用视觉模型审核一个视频段。

    参数：
        provider_cfg: 服务商配置，包含接口地址和模型名。
        api_key: 对应服务商的 API 密钥。
        behavior: 要检测的行为描述。
        start、end: 当前时间窗口的起止秒数。
        paths: 当前窗口内全部抽帧图片的路径。

    返回：
        包含 start、end、found、confidence、evidence 等字段的字典。
        网络或解析失败时最多尝试 3 次；仍失败则返回 confidence="error" 的记录，
        不会因为一个分段失败而中断整个视频的处理。
    """
    try:
        # 把 OpenAI 导入放在函数内部，称为“延迟导入”。
        # 这样只运行 --help 或使用纯视频处理函数时，不必先初始化模型 SDK。
        from openai import OpenAI

        # 客户端构建和帧读取也在单分段异常边界内，失败不会中断其他分段。
        client = OpenAI(
            base_url=provider_cfg["base_url"],
            api_key=api_key,
            timeout=REQUEST_TIMEOUT,
        )
        # 内容只构造一次；重试网络请求时不需要重复读取和编码所有图片。
        content = build_message_content(behavior, start, end, paths)
    except Exception as error:
        return _segment_error(start, end, error)

    last_error = None
    for _ in range(MAX_ATTEMPTS):
        try:
            response = client.chat.completions.create(
                model=provider_cfg["model"],
                # role="user" 表示这是用户发给模型的消息。
                messages=[{"role": "user", "content": content}],
                # temperature=0 尽量降低随机性，让审核结果更稳定。
                temperature=0,
            )
            # choices[0] 取第一个候选回答；strip 去掉首尾空白和换行。
            text = response.choices[0].message.content.strip()
            result = parse_model_response(text)
            return _normalize_model_result(result, start, end)
        except Exception as error:
            # 网络波动、限流、空回复和 JSON 解析失败都先记录，再进入下一次尝试。
            last_error = error

    # 三次都失败后仍保留该段记录，便于后续排查。
    return _segment_error(start, end, last_error or RuntimeError("未知错误"))


def _connection_error_message(error: Exception) -> str:
    """把测试请求的异常归一化为固定文案。

    刻意不拼接 str(error)：服务商返回的错误详情可能携带请求细节，
    展示层只需要知道失败类别。注意 APITimeoutError 是 APIConnectionError
    的子类，判断顺序必须先超时后连接。
    """
    from openai import (
        APIConnectionError,
        APITimeoutError,
        AuthenticationError,
        BadRequestError,
        NotFoundError,
        RateLimitError,
    )

    if isinstance(error, APITimeoutError):
        return "请求超时，未能连通服务商"
    if isinstance(error, APIConnectionError):
        return "网络连接失败，未能访问服务商"
    if isinstance(error, AuthenticationError):
        return "API Key 无效或已被拒绝"
    if isinstance(error, NotFoundError):
        return "模型名称不存在或无权访问该模型"
    if isinstance(error, BadRequestError):
        return "服务商拒绝了测试请求，请检查模型名称"
    if isinstance(error, RateLimitError):
        return "服务商限流，请稍后重试"
    return f"测试失败（{type(error).__name__}）"


def test_provider_connection(
    provider_cfg: ProviderConfig,
    api_key: str,
) -> tuple[bool, str]:
    """用最小文本请求验证服务商配置可用，返回 (是否可用, 给用户看的消息)。

    只发一次请求、不重试：测试应当如实反映当前状态并快速返回。
    成功只代表密钥、模型名与连通性正常，不代表模型的视觉能力已验收。
    """
    try:
        from openai import OpenAI

        client = OpenAI(
            base_url=provider_cfg["base_url"],
            api_key=api_key,
            timeout=TEST_REQUEST_TIMEOUT,
        )
        client.chat.completions.create(
            model=provider_cfg["model"],
            messages=[{"role": "user", "content": "请只回复两个字：可用"}],
            temperature=0,
        )
    except Exception as error:
        return False, _connection_error_message(error)
    return True, "连接正常，该配置可用。"


def analyze_segments(
    provider_cfg: ProviderConfig,
    api_key: str,
    behavior: str,
    segments: list[Segment],
    workers: int,
    progress_callback: ProgressCallback | None = None,
) -> list[SegmentResult]:
    """使用线程池并发审核所有视频分段。

    参数：
        workers: 最多同时运行多少个模型请求。
        progress_callback: 可选的回调函数；每完成一段就调用一次，用于打印进度。

    返回：
        分段结果列表，顺序是“请求完成顺序”，不一定是视频时间顺序。
        报告生成阶段还会重新按 start 排序。
    """
    results = []
    # ThreadPoolExecutor 会复用多个线程；with 块结束时会等待任务完成并释放资源。
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # submit 只是提交任务并立即返回 Future（可理解为“未来结果的凭据”），不会等待请求完成。
        # 因此循环结束后，所有分段都已经在执行或排队。
        future_segments = {
            pool.submit(call_segment, provider_cfg, api_key, behavior, start, end, paths): (start, end)
            for start, end, paths in segments
        }

        # as_completed 按完成先后遍历任务，快的结果可以先显示，不必等待前面的慢任务。
        for future in as_completed(future_segments):
            # 最后的异常隔离保证未预期的单分段错误也不会中断整个视频。
            try:
                result = future.result()
            except Exception as error:
                start, end = future_segments[future]
                result = _segment_error(start, end, error)
            if progress_callback:
                progress_callback(result)
            results.append(result)
    return results
