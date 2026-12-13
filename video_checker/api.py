"""FastAPI 在线服务：接收视频上传并返回 JSON 检测报告。"""

import shutil
import subprocess
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .camera_uploads import (
    MAX_CAMERA_FRAME_BYTES,
    MAX_CAMERA_FRAMES_PER_SEGMENT,
    MAX_CAMERA_REQUEST_BYTES,
    CameraUploadError,
    save_camera_frames,
)
from .config import (
    ProviderConfigError,
    ProviderName,
    activate_web_configuration,
    create_web_configuration,
    get_web_settings,
    resolve_online_provider,
    resolve_saved_configuration,
    save_web_settings,
    update_web_configuration,
)
from .analysis import test_provider_connection
from .detector import detect_camera_segment, detect_video
from .media import VideoProcessingError
from .report import Report
from .rtsp_capture import startup_rtsp_maintenance
from .settings import ConfigurationNotFoundError, ConfigurationValidationError
from . import daily_job, timeline_service
from .timeline_api import router as timeline_router
from .upload_limits import UploadSizeLimitMiddleware


@asynccontextmanager
async def lifespan(_app: FastAPI):
    timeline_service.run_maintenance()
    startup_rtsp_maintenance()
    daily_job.fail_orphaned_jobs()
    yield


app = FastAPI(title="视频行为检测服务", version="1.1.0", lifespan=lifespan)
app.add_middleware(UploadSizeLimitMiddleware)


def _save_camera_frames(frames: list[UploadFile], tmp_dir: str) -> list[str]:
    """保留原入口；共享实现抛出业务异常，在这里维持旧 HTTP 契约。"""
    try:
        return save_camera_frames(
            frames,
            tmp_dir,
            max_frames=MAX_CAMERA_FRAMES_PER_SEGMENT,
            max_frame_bytes=MAX_CAMERA_FRAME_BYTES,
            max_request_bytes=MAX_CAMERA_REQUEST_BYTES,
        )
    except CameraUploadError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


class PublicProviderSettings(BaseModel):
    model: str
    has_api_key: bool
    api_key_masked: str


class PublicModelConfiguration(PublicProviderSettings):
    id: int
    provider: ProviderName
    is_active: bool


class WebSettingsResponse(BaseModel):
    provider: ProviderName
    model: str
    has_api_key: bool
    api_key_masked: str
    providers: dict[str, PublicProviderSettings]
    configurations: list[PublicModelConfiguration]


class WebSettingsUpdate(BaseModel):
    provider: ProviderName
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = Field(default=None, max_length=2000)
    clear_api_key: bool = False


class ConfigurationTestResponse(BaseModel):
    """连通性测试结果；message 是归一化文案，绝不包含密钥原文。"""

    ok: bool
    message: str


@app.get("/health")
def health() -> dict[str, str]:
    """供负载均衡器或部署平台检查服务进程是否存活。"""
    return {"status": "ok"}


@app.get("/settings", response_model=WebSettingsResponse)
def get_settings() -> dict:
    """读取网页模型配置；响应中只有密钥存在状态，没有密钥原文。"""
    return get_web_settings()


@app.put("/settings", response_model=WebSettingsResponse)
def update_settings(settings: WebSettingsUpdate) -> dict:
    """将模型配置写入本地 SQLite，并将所选服务商标记为当前配置。"""
    model = settings.model.strip()
    if not model:
        raise HTTPException(status_code=422, detail="模型名称不能只包含空白字符")
    return save_web_settings(
        settings.provider,
        model,
        settings.api_key,
        clear_api_key=settings.clear_api_key,
    )


@app.post("/settings/configurations", response_model=WebSettingsResponse)
def create_configuration(settings: WebSettingsUpdate) -> dict:
    """新增一条模型配置并启用，允许同一服务商保存多个模型。"""
    model = settings.model.strip()
    if not model:
        raise HTTPException(status_code=422, detail="模型名称不能只包含空白字符")
    return create_web_configuration(
        settings.provider,
        model,
        settings.api_key,
        clear_api_key=settings.clear_api_key,
    )


@app.put("/settings/configurations/{configuration_id}", response_model=WebSettingsResponse)
def update_configuration(configuration_id: int, settings: WebSettingsUpdate) -> dict:
    """编辑指定模型配置并启用，留空密钥会保留原值。"""
    model = settings.model.strip()
    if not model:
        raise HTTPException(status_code=422, detail="模型名称不能只包含空白字符")
    try:
        return update_web_configuration(
            configuration_id,
            settings.provider,
            model,
            settings.api_key,
            clear_api_key=settings.clear_api_key,
        )
    except ConfigurationNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ConfigurationValidationError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

@app.put(
    "/settings/configurations/{configuration_id}/activate",
    response_model=WebSettingsResponse,
)
def activate_saved_configuration(configuration_id: int) -> dict:
    """切换网页检测使用的模型配置。"""
    try:
        return activate_web_configuration(configuration_id)
    except ConfigurationNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.post(
    "/settings/configurations/{configuration_id}/test",
    response_model=ConfigurationTestResponse,
)
def test_saved_configuration(configuration_id: int) -> dict:
    """用已保存的 API Key 发一次最小请求，验证该配置当前是否可用。

    请求发出后无论成败都返回 200 与 ok 标志；只有配置不存在（404）
    或该行没有已保存密钥（422）才用状态码表达。
    """
    try:
        provider_cfg, api_key = resolve_saved_configuration(configuration_id)
    except ConfigurationNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ConfigurationValidationError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    ok, message = test_provider_connection(provider_cfg, api_key)
    return {"ok": ok, "message": message}


@app.post("/detect")
def detect(
    video: UploadFile = File(..., description="要检测的视频文件"),
    behavior: str = Form(..., min_length=1, description="要检测的行为描述"),
    provider: ProviderName | None = Form(
        None, description="旧 API 调用方可选覆盖配置页中的服务商"
    ),
    model: str | None = Form(None, description="旧 API 调用方可选覆盖配置页中的模型名"),
    segment: float = Form(15, gt=0, allow_inf_nan=False, description="每段时长（秒）"),
    fps: float = Form(1, gt=0, allow_inf_nan=False, description="每秒抽帧数"),
    workers: int = Form(4, ge=1, description="模型请求并发数"),
) -> Report:
    """同步处理上传视频；分段调用失败详情仍保留在报告 all_segments 中。"""
    try:
        selected_provider, provider_cfg, api_key = resolve_online_provider(provider, model)
    except ProviderConfigError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

    with tempfile.TemporaryDirectory() as tmp_dir:
        # 不使用用户提供的文件名作为服务端路径，避免路径穿越或特殊字符问题。
        upload_path = Path(tmp_dir, "upload")
        with upload_path.open("wb") as destination:
            shutil.copyfileobj(video.file, destination)

        try:
            return detect_video(
                provider_cfg,
                api_key,
                str(upload_path),
                behavior,
                selected_provider,
                segment=segment,
                fps=fps,
                workers=workers,
                video_name=video.filename or "upload",
            )
        except FileNotFoundError as error:
            if error.filename in {"ffmpeg", "ffprobe"}:
                raise HTTPException(
                    status_code=503,
                    detail=f"服务器未安装或未配置 {error.filename}",
                ) from error
            raise
        except VideoProcessingError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except subprocess.CalledProcessError as error:
            raise HTTPException(
                status_code=422,
                detail="无法读取或处理视频，请检查文件是否完整、格式是否受支持",
            ) from error


@app.post("/detect/camera/segment")
def detect_camera(
    frames: list[UploadFile] = File(..., description="按时间顺序排列的摄像头 JPEG 帧"),
    behavior: str = Form(..., description="要检测的行为描述"),
    start: float = Form(
        ..., ge=0, allow_inf_nan=False, description="时间窗口起点（秒，包含）"
    ),
    end: float = Form(
        ..., allow_inf_nan=False, description="时间窗口终点（秒，不包含）"
    ),
) -> Report:
    """同步检测一个浏览器摄像头时间窗口；图片在请求结束后删除。"""
    if not behavior.strip():
        raise HTTPException(status_code=422, detail="行为描述不能只包含空白字符")
    if end <= start:
        raise HTTPException(status_code=422, detail="摄像头分段必须满足 start < end")

    try:
        provider, provider_cfg, api_key = resolve_online_provider()
    except ProviderConfigError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

    with tempfile.TemporaryDirectory() as tmp_dir:
        frame_paths = _save_camera_frames(frames, tmp_dir)
        try:
            return detect_camera_segment(
                provider_cfg,
                api_key,
                frame_paths,
                behavior.strip(),
                start,
                end,
                provider,
            )
        except VideoProcessingError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error


# 新时间线 API 同样在静态页面之前注册，避免被根路径挂载吞掉。
app.include_router(timeline_router)

# 构建前端后，FastAPI 与页面共用端口；API 路由先于根路径挂载，不受影响。
FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if FRONTEND_DIST.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
