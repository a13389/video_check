"""时间线 HTTP 接口的输入模型；业务规则仍由服务层执行。

`POST /timeline/daily/detect` 的 multipart 字段（不建 Pydantic 模型）：
`video`（视频文件）、`recording_started_at`（可选 ISO 8601 录制开始时间）、
`timezone`（默认 Asia/Shanghai）、`session_label`（可选标签）、
`workers`（1～32，默认 4）。
"""

from typing import Any, Literal

from pydantic import BaseModel, Field


class BehaviorPayload(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    kind: Literal["continuous", "instant", "open_catchall"]
    evidence_prompt: str = Field(min_length=1, max_length=1000)
    exclusions: str = Field(default="", max_length=1000)
    enabled: bool = True
    include_daily_summary: bool = True
    merge_gap_seconds: float = Field(default=30, ge=0, le=300, allow_inf_nan=False)
    pair_window_seconds: float = Field(default=60, ge=1, le=600, allow_inf_nan=False)
    group_gap_seconds: float = Field(default=120, ge=1, le=1800, allow_inf_nan=False)
    sampling_policy: dict[str, Any] = Field(default_factory=dict)
    display_label: str | None = Field(default=None, max_length=100)


class SessionCreatePayload(BaseModel):
    behavior_ids: list[str] = Field(min_length=1, max_length=8)
    segment: float = Field(default=15, gt=0, allow_inf_nan=False)
    fps: float = Field(default=1, gt=0, allow_inf_nan=False)
    workers: int = Field(default=4, ge=1, le=32)
    timezone: str = Field(default="Asia/Shanghai", min_length=1, max_length=100)


class RtspSessionCreatePayload(SessionCreatePayload):
    """RTSP 会话启动参数；字段约束与 SessionCreatePayload 一致。"""


class HeartbeatPayload(BaseModel):
    last_allocated_end: float = Field(ge=0, allow_inf_nan=False)
    captured_count: int = Field(ge=0)


class SkippedPayload(BaseModel):
    window_id: str = Field(min_length=1, max_length=200)
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)
    reason_type: str = Field(min_length=1, max_length=100)
    reason: str = Field(default="", max_length=1000)


class PreferencesPayload(BaseModel):
    retention_days: int
    evidence_limit_gib: int = Field(ge=1)


class StopPayload(BaseModel):
    """停止请求；rtsp_* 来源忽略偏移，浏览器来源两个偏移都必填（路由层校验）。"""

    end_offset: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    last_allocated_end: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class RtspSourcePayload(BaseModel):
    url: str
    username: str | None = None
    password: str | None = None
    note: str | None = None


class DailyDetectResponse(BaseModel):
    job_id: str
    status: str
    created_at: str


class JobProgressResponse(BaseModel):
    processed: int
    total: int


class JobStatusResponse(BaseModel):
    job_id: str
    status: str
    progress: JobProgressResponse
    created_at: str
    updated_at: str
    error_detail: str = ""


class JobResultResponse(BaseModel):
    job_id: str
    status: str
    session_id: str
    session_label: str
    timezone: str
    activities: list[dict[str, Any]]
    pending_candidates: list[dict[str, Any]]
    unknown_intervals: list[dict[str, Any]]
    evidence: list[dict[str, Any]] = Field(default_factory=list)
