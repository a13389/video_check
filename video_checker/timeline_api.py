"""自定义行为、时间线会话与证据的 HTTP 适配层。"""

import hashlib
import json
import math
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from . import behavior_store, daily_job, timeline_service
from .behavior_store import (
    BehaviorConflictError,
    BehaviorNotFoundError,
    BehaviorValidationError,
)
from .camera_uploads import CameraUploadError, save_camera_frames
from .config import ProviderConfigError, resolve_online_provider
from .evidence_store import EvidenceNotFoundError, EvidenceSecurityError, open_evidence
from .rtsp_capture import (
    RtspCaptureError,
    probe_rtsp_stream,
    start_rtsp_session,
    stop_rtsp_session,
)
from .rtsp_source import (
    RtspSourceError,
    get_rtsp_source_public,
    resolve_rtsp_credentials,
    set_rtsp_source,
)
from .timeline_schemas import (
    BehaviorPayload,
    DailyDetectResponse,
    HeartbeatPayload,
    JobResultResponse,
    JobStatusResponse,
    PreferencesPayload,
    RtspSessionCreatePayload,
    RtspSourcePayload,
    SessionCreatePayload,
    SkippedPayload,
    StopPayload,
)
from .timeline_service import (
    SessionConflictError,
    SessionNotFoundError,
    SessionValidationError,
)


router = APIRouter(tags=["家庭行为时间线"])


def _behavior_errors(error: Exception) -> HTTPException:
    if isinstance(error, BehaviorNotFoundError):
        return HTTPException(404, str(error))
    if isinstance(error, BehaviorConflictError):
        return HTTPException(409, str(error))
    return HTTPException(422, str(error))


def _session_errors(error: Exception) -> HTTPException:
    if isinstance(error, SessionNotFoundError):
        return HTTPException(404, str(error))
    if isinstance(error, SessionConflictError):
        return HTTPException(409, str(error))
    if isinstance(error, ProviderConfigError):
        return HTTPException(503, str(error))
    return HTTPException(422, str(error))


@router.get("/behaviors")
def get_behaviors(include_inactive: bool = False) -> list[dict]:
    return behavior_store.list_behaviors(include_inactive)


@router.post("/behaviors", status_code=201)
def post_behavior(payload: BehaviorPayload) -> dict:
    try:
        return behavior_store.create_behavior(payload.model_dump())
    except (BehaviorValidationError, BehaviorConflictError, BehaviorNotFoundError) as error:
        raise _behavior_errors(error) from error


@router.put("/behaviors/{behavior_id}")
def put_behavior(behavior_id: str, payload: BehaviorPayload) -> dict:
    try:
        return behavior_store.update_behavior(behavior_id, payload.model_dump())
    except (BehaviorValidationError, BehaviorConflictError, BehaviorNotFoundError) as error:
        raise _behavior_errors(error) from error


@router.post("/behaviors/{behavior_id}/copy", status_code=201)
def copy_behavior(behavior_id: str) -> dict:
    try:
        return behavior_store.copy_behavior(behavior_id)
    except BehaviorNotFoundError as error:
        raise _behavior_errors(error) from error


@router.post("/behaviors/{behavior_id}/disable")
def disable_behavior(behavior_id: str) -> dict:
    try:
        return behavior_store.disable_behavior(behavior_id)
    except BehaviorNotFoundError as error:
        raise _behavior_errors(error) from error


@router.post("/behaviors/{behavior_id}/enable")
def enable_behavior(behavior_id: str) -> dict:
    try:
        return behavior_store.enable_behavior(behavior_id)
    except BehaviorNotFoundError as error:
        raise _behavior_errors(error) from error


@router.delete("/behaviors/{behavior_id}", status_code=204)
def delete_behavior(behavior_id: str) -> None:
    try:
        behavior_store.delete_behavior(behavior_id)
    except (BehaviorConflictError, BehaviorNotFoundError) as error:
        raise _behavior_errors(error) from error


@router.post("/timeline/sessions", status_code=201)
def create_timeline_session(payload: SessionCreatePayload) -> dict:
    try:
        return timeline_service.create_session(
            payload.behavior_ids, payload.segment, payload.fps, payload.workers, payload.timezone
        )
    except (SessionValidationError, SessionConflictError, SessionNotFoundError, ProviderConfigError, BehaviorNotFoundError) as error:
        if isinstance(error, BehaviorNotFoundError):
            raise HTTPException(422, str(error)) from error
        raise _session_errors(error) from error


def _validate_rtsp_sampling(payload: RtspSessionCreatePayload) -> None:
    """在凭据解析和网络探测之前限制服务端拉流网格，防止直接 API 绕过前端。"""
    if payload.segment < 0.1:
        raise HTTPException(422, "segment 必须大于等于 0.1")
    if payload.segment * payload.fps > 256:
        raise HTTPException(422, "segment × fps 不能超过 256")


@router.post("/timeline/sessions/rtsp", status_code=201)
def create_rtsp_timeline_session(payload: RtspSessionCreatePayload) -> dict:
    """启动家庭 RTSP 会话：先探测流（10 秒首帧），成功后创建会话并启动服务端采集。

    探测失败（RtspCaptureError）detail 为“无法连接 RTSP 流：{探测原文}”；
    参数校验失败与未配置 RTSP 源（RtspSourceError）为 422；缺模型密钥
    （ProviderConfigError）或 ffmpeg 可执行文件不可用（spawn 期
    FileNotFoundError/OSError）为 503。
    """
    _validate_rtsp_sampling(payload)
    try:
        return start_rtsp_session(
            payload.behavior_ids, payload.segment, payload.fps,
            payload.workers, payload.timezone, daily=False,
        )
    except (SessionValidationError, SessionConflictError, SessionNotFoundError, ProviderConfigError, BehaviorNotFoundError) as error:
        if isinstance(error, BehaviorNotFoundError):
            raise HTTPException(422, str(error)) from error
        raise _session_errors(error) from error
    except RtspCaptureError as error:
        raise HTTPException(422, f"无法连接 RTSP 流：{error}") from error
    except RtspSourceError as error:
        raise HTTPException(422, str(error)) from error
    except OSError as error:
        raise HTTPException(503, f"ffmpeg 不可用：{error}") from error


def _get_session_or_404(session_id: str) -> dict:
    """读取会话以按来源分支；不存在按既有约定 404。"""
    try:
        return timeline_service.get_session(session_id)
    except SessionNotFoundError as error:
        raise _session_errors(error) from error


@router.get("/timeline/sessions")
def get_timeline_sessions(
    date: str | None = None, page: int = 1, page_size: int = 20,
    timezone: str = "Asia/Shanghai", source: str | None = None,
) -> dict:
    try:
        return timeline_service.list_sessions(
            date=date, page=page, page_size=page_size, timezone=timezone, source=source
        )
    except SessionValidationError as error:
        raise _session_errors(error) from error


@router.get("/timeline/sessions/{session_id}")
def get_timeline_session(session_id: str) -> dict:
    try:
        return timeline_service.get_session(session_id)
    except SessionNotFoundError as error:
        raise _session_errors(error) from error


@router.post("/timeline/sessions/{session_id}/heartbeat")
def heartbeat(session_id: str, payload: HeartbeatPayload) -> dict:
    try:
        return timeline_service.heartbeat(
            session_id, payload.last_allocated_end, payload.captured_count
        )
    except (SessionValidationError, SessionConflictError, SessionNotFoundError) as error:
        raise _session_errors(error) from error


def _parse_offsets(raw: str | None, count: int, start: float, end: float, fps: float) -> tuple[list[float], str]:
    if raw is None:
        return [start + index / fps for index in range(count)], "estimated"
    try:
        values = json.loads(raw)
    except json.JSONDecodeError as error:
        raise HTTPException(422, "frame_offsets 必须是 JSON 数组") from error
    if not isinstance(values, list) or len(values) != count:
        raise HTTPException(422, "frame_offsets 数量必须与图片数量一致")
    offsets = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise HTTPException(422, "frame_offsets 必须是有限数值")
        offsets.append(float(value))
    if any(value < start or value >= end for value in offsets):
        raise HTTPException(422, "frame_offsets 必须位于 [start, end) 内")
    if any(later <= earlier for earlier, later in zip(offsets, offsets[1:])):
        raise HTTPException(422, "frame_offsets 必须严格递增")
    return offsets, "captured"


@router.post("/timeline/sessions/{session_id}/segments")
def upload_timeline_segment(
    session_id: str,
    window_id: str = Form(..., min_length=1, max_length=200),
    start: float = Form(..., ge=0, allow_inf_nan=False),
    end: float = Form(..., allow_inf_nan=False),
    frames: list[UploadFile] = File(...),
    frame_offsets: str | None = Form(None),
) -> dict:
    if end <= start:
        raise HTTPException(422, "时间窗口必须满足 start < end")
    with tempfile.TemporaryDirectory() as tmp_dir:
        try:
            paths = save_camera_frames(frames, tmp_dir)
        except CameraUploadError as error:
            raise HTTPException(422, str(error)) from error
        return _record_uploaded_segment(
            session_id, window_id, start, end, paths, frame_offsets
        )


def _session_fps(session_id: str) -> float:
    try:
        return timeline_service.get_session_fps(session_id)
    except SessionNotFoundError as error:
        raise _session_errors(error) from error


def _record_uploaded_segment(
    session_id: str, window_id: str, start: float, end: float,
    paths: list[str], raw_offsets: str | None,
) -> dict:
    fps = _session_fps(session_id)
    offsets, precision = _parse_offsets(raw_offsets, len(paths), start, end, fps)
    digest = hashlib.sha256()
    digest.update(json.dumps([window_id, start, end, offsets], ensure_ascii=False).encode())
    frames = []
    for path, offset in zip(paths, offsets):
        content = Path(path).read_bytes()
        digest.update(content)
        frames.append({
            "index": len(frames), "path": path, "offset": offset,
            "time_precision": precision,
        })
    try:
        return timeline_service.record_segment(
            session_id, window_id, start, end, frames, digest.hexdigest()
        )
    except (SessionValidationError, SessionConflictError, SessionNotFoundError, ProviderConfigError) as error:
        raise _session_errors(error) from error


@router.post("/timeline/sessions/{session_id}/skipped")
def skip_timeline_segment(session_id: str, payload: SkippedPayload) -> dict:
    if payload.end <= payload.start:
        raise HTTPException(422, "时间窗口必须满足 start < end")
    try:
        return timeline_service.record_skipped(
            session_id, payload.window_id, payload.start, payload.end,
            payload.reason_type, payload.reason,
        )
    except (SessionValidationError, SessionConflictError, SessionNotFoundError) as error:
        raise _session_errors(error) from error


@router.post("/timeline/sessions/{session_id}/stop")
def stop_timeline_session(session_id: str, payload: StopPayload) -> dict:
    """按来源分支停止会话。

    rtsp_* 来源忽略偏移，走服务端停止编排（stop_rtsp_session 同步返回最终
    会话）；浏览器等其它来源沿用原语义：end_offset 与 last_allocated_end 均
    必填（缺任一 422），再调用 stop_session。
    """
    session = _get_session_or_404(session_id)
    if session["source"] in ("rtsp_camera", "daily_rtsp_camera"):
        try:
            return stop_rtsp_session(session_id)
        except (SessionValidationError, SessionConflictError, SessionNotFoundError) as error:
            raise _session_errors(error) from error
    if payload.end_offset is None or payload.last_allocated_end is None:
        raise HTTPException(422, "浏览器会话停止必须同时提供 end_offset 与 last_allocated_end")
    try:
        return timeline_service.stop_session(
            session_id, payload.end_offset, payload.last_allocated_end
        )
    except (SessionValidationError, SessionConflictError, SessionNotFoundError) as error:
        raise _session_errors(error) from error


@router.post("/timeline/sessions/{session_id}/finish")
def finish_timeline_session(session_id: str) -> dict:
    """rtsp_* 来源返回 409：收尾由服务端停止编排负责，前端不调用 finish。"""
    session = _get_session_or_404(session_id)
    if session["source"] in ("rtsp_camera", "daily_rtsp_camera"):
        raise HTTPException(409, "RTSP 会话由服务端收尾，请勿调用 finish")
    try:
        return timeline_service.finish_session(session_id)
    except (SessionValidationError, SessionConflictError, SessionNotFoundError) as error:
        raise _session_errors(error) from error


@router.get("/timeline/preferences")
def get_timeline_preferences() -> dict:
    return timeline_service.get_preferences()


@router.put("/timeline/preferences")
def put_timeline_preferences(payload: PreferencesPayload) -> dict:
    try:
        return timeline_service.update_preferences(
            payload.retention_days, payload.evidence_limit_gib
        )
    except SessionValidationError as error:
        raise _session_errors(error) from error


@router.get("/timeline/daily")
def get_daily_summary(date: str, timezone: str = "Asia/Shanghai") -> dict:
    try:
        return timeline_service.daily_summary(date, timezone)
    except (ValueError, SessionValidationError) as error:
        raise HTTPException(422, str(error)) from error


def _parse_recording_started_at(raw: str | None) -> datetime | None:
    if raw is None or not raw.strip():
        return None
    try:
        return datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError as error:
        raise HTTPException(422, "recording_started_at 必须是 ISO 8601 时间") from error


@router.post("/timeline/daily/detect", status_code=202, response_model=DailyDetectResponse)
def start_daily_detection(
    background_tasks: BackgroundTasks,
    video: UploadFile = File(...),
    recording_started_at: str | None = Form(None),
    timezone: str = Form("Asia/Shanghai"),
    session_label: str | None = Form(None),
    workers: int = Form(4, ge=1, le=32),
) -> dict:
    started_at = _parse_recording_started_at(recording_started_at)
    if session_label is not None:
        session_label = session_label.strip() or None
        if session_label and len(session_label) > 100:
            raise HTTPException(422, "session_label 不能超过 100 个字符")
    suffix = Path(video.filename or "").suffix[:10]
    if not re.fullmatch(r"\.[A-Za-z0-9]{1,9}", suffix):
        suffix = ".mp4"
    handle = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    video_path = handle.name
    try:
        with handle:
            shutil.copyfileobj(video.file, handle)
        # 提交前解析配置，缺失密钥按约定以 503 快速失败。
        resolve_online_provider()
        job_id = daily_job.submit_daily_detection(
            video_path, started_at, timezone, session_label, workers
        )
    except (SessionValidationError, BehaviorValidationError, ProviderConfigError) as error:
        _remove_quietly(video_path)
        raise _session_errors(error) from error
    except ValueError as error:
        _remove_quietly(video_path)
        raise HTTPException(422, str(error)) from error
    except Exception as error:
        _remove_quietly(video_path)
        raise HTTPException(422, f"视频保存失败：{error}") from error
    background_tasks.add_task(daily_job.run_daily_job, job_id)
    created_at = daily_job.get_job_status(job_id)["created_at"]
    return {"job_id": job_id, "status": "queued", "created_at": created_at}


def _remove_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


@router.get("/timeline/daily/jobs/{job_id}", response_model=JobStatusResponse)
def get_daily_job_status(job_id: str) -> dict:
    try:
        return daily_job.get_job_status(job_id)
    except daily_job.JobNotFoundError as error:
        raise HTTPException(404, str(error)) from error


@router.get("/timeline/daily/jobs/{job_id}/result", response_model=JobResultResponse)
def get_daily_job_result(job_id: str) -> dict:
    try:
        result = daily_job.get_job_result(job_id)
    except daily_job.JobNotFoundError as error:
        raise HTTPException(404, str(error)) from error
    if result is None:
        raise HTTPException(409, "任务尚未完成，无法读取结果")
    return result


@router.post("/timeline/daily/camera/segment")
def daily_camera_segment(
    session_id: str = Form(..., min_length=1),
    window_id: str = Form(..., min_length=1, max_length=200),
    start: float = Form(..., ge=0, allow_inf_nan=False),
    end: float = Form(..., allow_inf_nan=False),
    frames: list[UploadFile] = File(...),
    frame_offsets: str | None = Form(None),
) -> dict:
    if end <= start:
        raise HTTPException(422, "时间窗口必须满足 start < end")
    with tempfile.TemporaryDirectory() as tmp_dir:
        try:
            paths = save_camera_frames(frames, tmp_dir)
        except CameraUploadError as error:
            raise HTTPException(422, str(error)) from error
        result = _record_uploaded_segment(
            session_id, window_id, start, end, paths, frame_offsets
        )
    return daily_job.build_camera_session_result(result, final=False)


@router.post("/timeline/daily/rtsp", status_code=201)
def create_daily_rtsp_session(payload: RtspSessionCreatePayload) -> dict:
    """启动全天 RTSP 会话（自适应窗口）：探测成功后创建会话并启动服务端采集。

    响应为 {"session_id", "status": "running"} 合并初始全天摘要
    （build_camera_session_result，final=False）。错误映射与家庭 RTSP 启动
    路由一致：探测失败（RtspCaptureError）detail 为“无法连接 RTSP 流：
    {探测原文}”；参数校验失败与未配置 RTSP 源（RtspSourceError）为 422；
    缺模型密钥（ProviderConfigError）或 ffmpeg 不可用（spawn 期
    FileNotFoundError/OSError）为 503。
    """
    _validate_rtsp_sampling(payload)
    try:
        session = start_rtsp_session(
            payload.behavior_ids, payload.segment, payload.fps,
            payload.workers, payload.timezone, daily=True,
        )
    except (SessionValidationError, SessionConflictError, SessionNotFoundError, ProviderConfigError, BehaviorNotFoundError) as error:
        if isinstance(error, BehaviorNotFoundError):
            raise HTTPException(422, str(error)) from error
        raise _session_errors(error) from error
    except RtspCaptureError as error:
        raise HTTPException(422, f"无法连接 RTSP 流：{error}") from error
    except RtspSourceError as error:
        raise HTTPException(422, str(error)) from error
    except OSError as error:
        raise HTTPException(503, f"ffmpeg 不可用：{error}") from error
    return {
        **daily_job.build_camera_session_result(session, final=False),
        "session_id": session["id"],
        "status": "running",
    }


@router.get("/timeline/daily/sessions/{session_id}")
def get_daily_camera_session(session_id: str) -> dict:
    """跳过或收尾后重新读取最新全天摘要，避免遗漏尾部缺失窗口。"""
    try:
        session = timeline_service.get_session(session_id)
    except SessionNotFoundError as error:
        raise _session_errors(error) from error
    return daily_job.build_camera_session_result(
        session, final=session["status"] in {"completed", "interrupted"}
    )


@router.delete("/timeline/events/{event_id}")
def delete_timeline_event(event_id: str) -> dict:
    try:
        return timeline_service.delete_event(event_id)
    except (SessionNotFoundError, SessionConflictError) as error:
        raise _session_errors(error) from error


@router.get("/timeline/sessions/{session_id}/export")
def export_timeline_session(
    session_id: str, format: str, background: BackgroundTasks,
) -> FileResponse:
    from .timeline_export import export_session
    try:
        path = export_session(session_id, format)
    except SessionNotFoundError as error:
        raise _session_errors(error) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error

    def cleanup() -> None:
        path.unlink(missing_ok=True)
        try:
            path.parent.rmdir()
        except OSError:
            pass
    background.add_task(cleanup)
    media_types = {"json": "application/json", "csv": "text/csv", "zip": "application/zip"}
    return FileResponse(path, media_type=media_types[format], filename=path.name, background=background)


@router.delete("/timeline/sessions/{session_id}")
def delete_timeline_session(session_id: str) -> dict:
    try:
        return timeline_service.delete_session(session_id)
    except SessionNotFoundError as error:
        raise _session_errors(error) from error


@router.delete("/timeline/sessions")
def delete_timeline_sessions(confirm: str) -> dict:
    try:
        return timeline_service.delete_all_sessions(confirm)
    except SessionValidationError as error:
        raise _session_errors(error) from error


@router.get("/evidence/{evidence_id}")
def get_evidence(evidence_id: str) -> FileResponse:
    try:
        path = open_evidence(evidence_id)
    except EvidenceSecurityError as error:
        raise HTTPException(422, str(error)) from error
    except EvidenceNotFoundError as error:
        raise HTTPException(404, str(error)) from error
    return FileResponse(
        path, media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/timeline/rtsp/source")
def get_rtsp_source() -> dict:
    """返回已保存 RTSP 源的脱敏摘要；未配置时 configured=False。"""
    return get_rtsp_source_public()


@router.put("/timeline/rtsp/source")
def put_rtsp_source(payload: RtspSourcePayload) -> dict:
    """保存 RTSP 源配置并返回脱敏摘要。

    password 省略（null）表示保留原密码，password="" 表示清除密码；
    username 与 note 按传入值整体替换（null 表示清空）。
    注意：清除密码必须使用不含 userinfo 的 URL——password="" 与内嵌密码的
    URL 同时提交会按“内嵌与显式不一致”返回 422。
    """
    try:
        return set_rtsp_source(
            payload.url, payload.username, payload.password, payload.note
        )
    except RtspSourceError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/timeline/rtsp/source/test")
def test_rtsp_source() -> dict:
    """探测已配置 RTSP 源的连通性。

    流探测无论成败都返回 200 与 ok/message；只有尚未配置返回 404；
    ffmpeg 不可用（FileNotFoundError/OSError）按既有约定转 503。
    """
    try:
        url, username, password = resolve_rtsp_credentials()
    except RtspSourceError as error:
        raise HTTPException(404, str(error)) from error
    try:
        ok, message = probe_rtsp_stream(url, username, password)
    except OSError as error:
        raise HTTPException(503, f"ffmpeg 不可用：{error}") from error
    return {"ok": ok, "message": message}
