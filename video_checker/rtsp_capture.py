"""RTSP 拉流辅助：ffmpeg 输入 URL 拼装、流连通性探测、拉流与断线重连帧源。

输入 URL 会在内存中拼入明文凭据供 ffmpeg 使用：不得写盘、不得进入日志或 API 响应。
本模块提供 URL 拼装、连通性探测、RtspStream 拉流、ReconnectingFrameSource
断线重连帧源，以及 RTSP 会话运行器（家庭固定网格 / 全天自适应窗口 +
停止单次编排）。
"""

import os
import re
import select
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from .daily_job import _sample_window_frames, request_hash
from .rtsp_source import resolve_rtsp_credentials
from .timeline_service import (
    SessionConflictError,
    create_session,
    finish_session,
    get_session,
    record_segment,
    record_skipped,
    reconcile_interrupted_sessions,
    start_heartbeat_keeper,
    stop_session,
)

# 单次 stdout 读取的字节数上限。
_READ_CHUNK = 65536
# stop() 中 terminate 后有界 wait 的秒数，超时后 kill 兜底。
_STOP_WAIT_SECONDS = 5.0
# JPEG 起止标记（SOI / EOI）。
_SOI = b"\xff\xd8"
_EOI = b"\xff\xd9"


def build_input_url(url: str, username: str | None, password: str | None) -> str:
    """把用户名/密码拼入 RTSP 地址，仅在内存中供 ffmpeg 使用。

    返回值含明文凭据：不得写盘、不得进入日志或 API 响应。
    username 与 password 为 None 表示不拼入；URL 内已有 userinfo 时按
    传入字段整体替换（与 rtsp_source 的保存语义一致）。
    """
    if username is None and password is None:
        return url
    parsed = urlsplit(url)
    host = parsed.netloc.rsplit("@", 1)[-1]
    userinfo = quote(username or "", safe="")
    if password is not None:
        userinfo += ":" + quote(password, safe="")
    return urlunsplit(
        (parsed.scheme, f"{userinfo}@{host}", parsed.path, parsed.query, parsed.fragment)
    )


def probe_rtsp_stream(
    url: str, username: str | None, password: str | None, timeout: float = 10.0
) -> tuple[bool, str]:
    """用 ffmpeg 取一帧探测 RTSP 流是否可读，返回 (ok, message)。

    流不可达、超时等探测失败都返回 (False, 说明) 而不抛异常；
    ffmpeg 不存在时 FileNotFoundError/OSError 直接上抛，不吞掉环境错误。
    返回的 message 不含明文凭据。
    """
    input_url = build_input_url(url, username, password)
    try:
        completed = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-v", "error", "-rtsp_transport", "tcp",
                "-i", input_url, "-frames:v", "1", "-f", "null", "-",
            ],
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return False, "连接超时"
    if completed.returncode == 0:
        return True, "连接成功，已读取到首帧"
    # stderr 会回显带明文凭据的输入 URL，摘要对外返回前必须脱敏。
    message = (completed.stderr or b"").decode("utf-8", "replace")
    message = message.replace(input_url, "[视频源地址已移除]")
    message = re.sub(r"(rtsps?://)[^/@\s]+@", r"\1***@", message)
    if password:
        message = message.replace(password, "********")
    lines = [line.strip() for line in message.splitlines() if line.strip()]
    return False, (lines[-1] if lines else f"ffmpeg 退出码 {completed.returncode}")


class RtspStream:
    """一路 ffmpeg image2pipe 输出的 MJPEG 拉流：按 SOI/EOI 边界切帧写盘。

    帧字典形态与 daily_job 的 frame_dicts 同键：
    {"index": int, "path": str, "offset": float, "time_precision": "captured"}。
    read_frame(timeout) 超时或帧不完整返回 None，不抛错；JPEG 数据损坏时跳过
    垃圾字节也不抛错。流中断（EOF、管道破裂）抛出 OSError（流级异常），由
    ReconnectingFrameSource 捕获后走退避重连。offset 取帧读出时刻。
    """

    def __init__(
        self, input_url: str, fps: float, frame_dir: str, *, popen_factory=subprocess.Popen
    ):
        self._input_url = input_url
        self._fps = fps
        self._frame_dir = frame_dir
        self._popen_factory = popen_factory
        self._process = None
        self._buffer = bytearray()
        self._frame_index = 0
        self._started_at = 0.0

    def start(self) -> None:
        """启动 ffmpeg 子进程并打开 stdout 管道。"""
        if self._process is not None:
            raise RuntimeError("RtspStream 已经启动")
        os.makedirs(self._frame_dir, exist_ok=True)
        self._process = self._popen_factory(
            [
                "ffmpeg", "-rtsp_transport", "tcp", "-i", self._input_url,
                "-vf", f"fps={self._fps}",
                "-f", "image2pipe", "-vcodec", "mjpeg", "-",
            ],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self._started_at = time.monotonic()

    def read_frame(self, timeout: float) -> dict[str, Any] | None:
        """读出并写盘一帧 JPEG；超时返回 None，流中断抛 OSError。"""
        if self._process is None:
            raise RuntimeError("RtspStream 尚未启动或已停止")
        deadline = time.monotonic() + max(float(timeout), 0.0)
        while True:
            payload = self._pop_frame()
            if payload is not None:
                return self._save_frame(payload)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self._fill(remaining)

    def stop(self) -> None:
        """terminate + 有界 wait + kill 兜底终止并回收子进程；幂等不抛错。"""
        process = self._process
        self._process = None
        if process is None:
            return
        try:
            process.terminate()
        except OSError:
            pass
        try:
            process.wait(timeout=_STOP_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except OSError:
                pass
            try:
                process.wait()
            except OSError:
                pass
        except OSError:
            pass
        stdout = getattr(process, "stdout", None)
        if stdout is not None:
            try:
                stdout.close()
            except OSError:
                pass

    def _fill(self, timeout: float) -> None:
        """等待并读入一段原始字节；输出结束视为流中断，抛 OSError。"""
        stdout = self._process.stdout
        ready, _, _ = select.select([stdout], [], [], timeout)
        if not ready:
            return
        chunk = os.read(stdout.fileno(), _READ_CHUNK)
        if not chunk:
            raise OSError("RTSP 拉流已中断（ffmpeg 输出结束）")
        self._buffer.extend(chunk)

    def _pop_frame(self) -> bytes | None:
        """从缓冲区切出一个完整 JPEG（SOI..EOI）；不完整返回 None 继续等数据。"""
        start = self._buffer.find(_SOI)
        if start < 0:
            # 没有 SOI：丢弃垃圾，保留最后一字节（可能是被拆开的 SOI 前半）。
            del self._buffer[:-1]
            return None
        if start > 0:
            del self._buffer[:start]
        end = self._buffer.find(_EOI, len(_SOI))
        if end < 0:
            return None
        frame = bytes(self._buffer[: end + len(_EOI)])
        del self._buffer[: end + len(_EOI)]
        return frame

    def _save_frame(self, payload: bytes) -> dict[str, Any]:
        """写盘帧字节并返回帧字典；offset 为读出时刻。"""
        index = self._frame_index
        self._frame_index += 1
        path = os.path.join(self._frame_dir, f"frame_{index:06d}.jpg")
        with open(path, "wb") as output:
            output.write(payload)
        return {
            "index": index,
            "path": path,
            "offset": time.monotonic() - self._started_at,
            "time_precision": "captured",
        }


class ReconnectingFrameSource:
    """断线自动重连的帧源：流级异常内部消化，绝不向调用方抛出。

    流崩溃（read_frame 抛异常）→ connected 变 False → 退避计时内 read_frame
    返回 None → 退避到期后重建流（指数退避，base_backoff 起、max_backoff 封顶，
    成功出帧后复位）。转发帧统一改写为源级序号与 offset（monotonic_now - anchor，
    anchor 缺省取 start() 时刻），跨重连保持连续；每次建流使用 frame_dir 下的
    独立子目录，重连不覆盖已写出的帧。
    """

    def __init__(
        self,
        url: str,
        username: str | None,
        password: str | None,
        fps: float,
        frame_dir: str,
        *,
        stream_factory=RtspStream,
        base_backoff: float = 1.0,
        max_backoff: float = 60.0,
        anchor: float | None = None,
        no_frame_timeout: float | None = None,
    ):
        self._input_url = build_input_url(url, username, password)
        self._fps = fps
        self._frame_dir = frame_dir
        self._stream_factory = stream_factory
        self._base_backoff = base_backoff
        self._max_backoff = max_backoff
        self._anchor = anchor
        self._stream = None
        self._connected = False
        self._started = False
        self._stopped = False
        self._attempt = 0
        self._frame_seq = 0
        self._retry_at = 0.0
        self._backoff = base_backoff
        # 短读仍是非致命的；持续无帧超过该阈值才按半开断流处理。默认随 FPS
        # 缩放（约 10 个名义帧间隔），限制在 5～60 秒，测试可注入更短阈值。
        self._no_frame_timeout = float(no_frame_timeout) if no_frame_timeout is not None else min(
            60.0, max(5.0, 10.0 / max(float(fps), 1e-6))
        )
        self._last_frame_at = time.monotonic()

    @property
    def connected(self) -> bool:
        """当前是否持有可用拉流；流级异常与退避期间为 False。"""
        return self._connected

    def start(self) -> None:
        """锚定起点并建立首个流；建流失败（含缺 ffmpeg）不吞环境错误。"""
        if self._started:
            raise RuntimeError("ReconnectingFrameSource 已经启动")
        if self._anchor is None:
            self._anchor = time.monotonic()
        self._started = True
        self._open_stream()

    def read_frame(self, timeout: float) -> dict[str, Any] | None:
        """读一帧；超时或退避中返回 None，流级异常内部消化，绝不抛出。"""
        if not self._started:
            raise RuntimeError("ReconnectingFrameSource 尚未启动")
        if self._stopped:
            return None
        if self._stream is None:
            if time.monotonic() < self._retry_at:
                return None
            try:
                self._open_stream()
            except Exception:
                self._schedule_retry()
                return None
        try:
            frame = self._stream.read_frame(timeout)
            if frame is None:
                if time.monotonic() - self._last_frame_at >= self._no_frame_timeout:
                    # 进程/TCP 连接可能仍存活，但持续无视频等同于半开断流。
                    self._drop_stream()
                return None
            path = frame["path"]
        except Exception:
            self._drop_stream()
            return None
        self._backoff = self._base_backoff  # 成功出帧后退避复位
        self._last_frame_at = time.monotonic()
        index = self._frame_seq
        self._frame_seq += 1
        return {
            "index": index,
            "path": path,
            "offset": time.monotonic() - self._anchor,
            "time_precision": "captured",
        }

    def stop(self) -> None:
        """停止当前流并阻止后续读帧；幂等不抛错。"""
        self._stopped = True
        self._drop_stream()

    def _open_stream(self) -> None:
        """建流并启动；每次建流用独立子目录避免重连覆盖已写出的帧。"""
        attempt = self._attempt
        self._attempt += 1
        stream_dir = os.path.join(self._frame_dir, f"stream-{attempt:03d}")
        os.makedirs(stream_dir, exist_ok=True)
        stream = self._stream_factory(self._input_url, self._fps, stream_dir)
        stream.start()
        self._stream = stream
        self._connected = True
        self._last_frame_at = time.monotonic()

    def _drop_stream(self) -> None:
        """丢弃当前流（回收子进程）并进入退避；stop() 路径同样走这里。"""
        stream = self._stream
        self._stream = None
        self._connected = False
        if stream is not None:
            self._schedule_retry()
            try:
                stream.stop()
            except Exception:
                pass

    def _schedule_retry(self) -> None:
        """排入下一次建流时刻，退避指数增长并以 max_backoff 封顶。"""
        self._retry_at = time.monotonic() + self._backoff
        self._backoff = min(self._backoff * 2, self._max_backoff)


class RtspCaptureError(RuntimeError):
    """RTSP 流探测失败；message 为探测原文。

    API 层渲染为 422 文案“无法连接 RTSP 流：{message}”；ffmpeg 可执行文件
    缺失等 spawn 错误不经本类，直接以 OSError/FileNotFoundError 上抛。
    """


# 运行器读帧与推进网格的节拍；同时决定断流检测的粒度。
_READ_TIMEOUT = 0.05
# stop_capture 等待网格线程退出的秒数上限。
_JOIN_TIMEOUT = 10.0
# 心跳使用 Event.wait，收到停止事件会立刻退出；仍需有界 join 回收线程。
_KEEPER_JOIN_TIMEOUT = 1.0


def _discard_frame_files(frames: list[dict[str, Any]]) -> None:
    """抽帧用完即弃：删除已消费窗口的帧文件；删除失败不致命（孤儿文件由维护清理）。

    必须在该窗口的 record_segment/record_skipped 完成后调用——模型请求、
    request_hash 与证据落盘都在记录过程中读取帧字节（证据是复制保存的）。
    """
    for frame in frames:
        try:
            os.remove(frame["path"])
        except OSError:
            continue


class RtspSessionRunner:
    """RTSP 会话运行器：家庭固定网格 + 全天自适应窗口两个调度分支。

    家庭分支（rtsp_camera）：网格窗口 i 覆盖 [i*segment, (i+1)*segment)，
    window_id 为 grid-{index}；单调时钟推进，帧按 offset 归属窗口。有帧窗口
    经线程池（workers）调用 record_segment，待处理队列上限 2*workers，超限记
    “分析积压，窗口跳过”（禁止无限排队）；无帧且与断流重叠的窗口记 error
    “RTSP 断流，未获取画面”，无帧且全程在线的窗口记 skipped“窗口内未取到帧”。
    断流后网格继续推进，缺口窗口逐个补 skipped，由展示层合并为未知区间，
    绝不静默丢弃。

    全天分支（daily_rtsp_camera）：首窗 (base_segment, base_fps)，每窗
    record_segment 返回的 next_window 决定下一窗 (segment, fps)（segment × fps
    ≤ 256 由 suggest_next_window 保证），窗口首尾相接推进，window_id 为
    daily-{index}；送检帧按窗口规格经 _sample_window_frames 均匀抽样。跳过
    窗口（断流/未取到帧/分析积压）截断为 base_segment 并恢复基础参数，
    缺口同样逐窗补 skipped，绝不静默丢弃。

    心跳 state 为 {"last_allocated_end": 末窗口 end, "captured_count": 累计帧数}。
    """

    def __init__(
        self, session_id: str, source_kind: str, source: Any,
        segment: float, fps: float, workers: int, frame_dir: str, anchor: float,
    ):
        self.session_id = session_id
        self.source_kind = source_kind
        self._source = source
        self._segment = float(segment)
        self._frame_dir = frame_dir
        self._anchor = anchor
        self._queue_cap = 2 * workers
        self._executor = ThreadPoolExecutor(max_workers=workers)
        self._stop_event = threading.Event()
        self._stopping = False
        self._pending_frames: list[dict[str, Any]] = []
        self._futures: set = set()
        self._next_index = 0
        self._state = {"last_allocated_end": 0.0, "captured_count": 0.0}
        self._outages: list[tuple[float, float]] = []
        self._outage_open: float | None = 0.0
        self._ever_connected = False
        self._thread: threading.Thread | None = None
        self._keeper_stop: threading.Event | None = None
        self._keeper: threading.Thread | None = None
        # 停止编排与替代收尾互斥，防止并发双收尾。
        self.orchestration_lock = threading.Lock()
        # 全天自适应调度状态：基础参数、窗口游标与下一窗规格信箱。
        self._daily = source_kind == "daily_rtsp_camera"
        self._base_segment = float(segment)
        self._base_fps = float(fps)
        self._cursor = 0.0
        self._spec_lock = threading.Lock()
        self._next_spec: tuple[float, float] = (self._base_segment, self._base_fps)
        self._spec_epoch = 0
        self._last_spec_success = -1

    @property
    def status(self) -> str:
        """connecting | running | reconnecting | stopping。"""
        if self._stopping:
            return "stopping"
        if self._source.connected:
            return "running"
        return "reconnecting" if self._ever_connected else "connecting"

    @property
    def last_allocated_end(self) -> float:
        return self._state["last_allocated_end"]

    def start(self) -> None:
        """同步建流（缺 ffmpeg 等环境错误直接上抛），再启动网格线程与心跳线程。"""
        self._source.start()
        self._keeper_stop, self._keeper = start_heartbeat_keeper(self.session_id, self._state)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def mark_stopping(self) -> None:
        self._stopping = True

    def stop_capture(self) -> None:
        """停分配 → 等在途 record_segment 全部完成 → 停帧源与心跳；不清理临时目录。"""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=_JOIN_TIMEOUT)
        self._executor.shutdown(wait=True)
        # 未落入任何已分配窗口的尾帧同样用完即弃，不滞留到会话收尾。
        _discard_frame_files(self._pending_frames)
        self._pending_frames = []
        if self._keeper_stop is not None:
            self._keeper_stop.set()
        if self._keeper is not None:
            self._keeper.join(timeout=_KEEPER_JOIN_TIMEOUT)
        try:
            self._source.stop()
        except Exception:
            pass

    def cleanup_files(self) -> None:
        """删除会话临时帧目录；幂等，可重复调用。"""
        shutil.rmtree(self._frame_dir, ignore_errors=True)

    def _run(self) -> None:
        try:
            while not self._stop_event.is_set():
                frame = self._source.read_frame(_READ_TIMEOUT)
                now = time.monotonic() - self._anchor
                if frame is not None:
                    self._pending_frames.append(frame)
                    self._state["captured_count"] += 1
                self._note_connectivity(now)
                self._allocate_due_windows(now)
        finally:
            try:
                self._source.stop()
            except Exception:
                pass

    def _note_connectivity(self, now: float) -> None:
        """跟踪断流区间（offset 空间）；从未连通的开头也算断流。"""
        if self._source.connected:
            self._ever_connected = True
            if self._outage_open is not None:
                self._outages.append((self._outage_open, now))
                self._outage_open = None
        elif self._outage_open is None:
            self._outage_open = now

    def _allocate_due_windows(self, now: float) -> None:
        """网格按单调时钟推进：窗口 end 到期即分配；停止后不再分配。

        daily 会话改走自适应分支；家庭固定网格逻辑保持原样。
        """
        if self._daily:
            self._allocate_daily_windows(now)
            return
        while not self._stop_event.is_set() and (self._next_index + 1) * self._segment <= now:
            start = self._next_index * self._segment
            end = (self._next_index + 1) * self._segment
            window_frames = [
                frame for frame in self._pending_frames if frame["offset"] < end
            ]
            self._pending_frames = [
                frame for frame in self._pending_frames if frame["offset"] >= end
            ]
            self._dispatch_window(self._next_index, start, end, window_frames)
            self._next_index += 1
            self._state["last_allocated_end"] = end

    def _current_spec(self) -> tuple[float, float]:
        """读取当前窗口规格 (segment, fps)；分配侧与采纳侧经信箱互斥。"""
        with self._spec_lock:
            return self._next_spec

    def _begin_daily_analysis(self, index: int) -> tuple[int, int]:
        """固定在途结果的代际，并在结果未返回时把后续分配保守回退到 base。"""
        with self._spec_lock:
            epoch = self._spec_epoch
            self._next_spec = (self._base_segment, self._base_fps)
            return index, epoch

    def _reset_spec(self, epoch: int | None = None) -> None:
        """错误/跳过优先重置；旧代际的迟到结果不能撤销更新的恢复轮次。"""
        with self._spec_lock:
            if epoch is not None and epoch != self._spec_epoch:
                return
            self._spec_epoch += 1
            self._last_spec_success = -1
            self._next_spec = (self._base_segment, self._base_fps)

    def _adopt_spec(self, segment: float, fps: float, *, index: int, epoch: int) -> None:
        """只采纳当前代际中最新分配窗口的成功建议，忽略乱序旧成功结果。"""
        with self._spec_lock:
            if epoch != self._spec_epoch or index <= self._last_spec_success:
                return
            self._next_spec = (float(segment), float(fps))
            self._last_spec_success = index

    def _allocate_daily_windows(self, now: float) -> None:
        """自适应窗口按单调时钟推进：当前规格 [cursor, cursor+segment) 到期即分配。

        窗口首尾相接（下一窗 start == 本窗 end）；有帧窗口按当前规格的
        (segment, fps) 送检；跳过窗口（分析积压/断流/未取到帧）截断为
        base_segment 长度并恢复基础规格，截断后多出的帧留给后续窗口。
        """
        while not self._stop_event.is_set():
            segment, sample_fps = self._current_spec()
            horizon_end = self._cursor + segment
            if horizon_end > now:
                break
            start = self._cursor
            index = self._next_index
            self._futures = {item for item in self._futures if not item.done()}
            window_frames = [
                frame for frame in self._pending_frames if frame["offset"] < horizon_end
            ]
            if window_frames and len(self._futures) < self._queue_cap:
                self._pending_frames = [
                    frame for frame in self._pending_frames
                    if frame["offset"] >= horizon_end
                ]
                spec_context = self._begin_daily_analysis(index)
                self._futures.add(self._executor.submit(
                    self._analyze_window, f"daily-{index}", start, horizon_end,
                    window_frames, sample_fps, spec_context,
                ))
                self._next_index += 1
                self._cursor = horizon_end
                self._state["last_allocated_end"] = horizon_end
                continue
            # 跳过窗口截断为 base_segment；超出截断点的帧留给后续窗口再消费。
            end = start + self._base_segment
            skipped_frames = [
                frame for frame in self._pending_frames if frame["offset"] < end
            ]
            self._pending_frames = [
                frame for frame in self._pending_frames if frame["offset"] >= end
            ]
            if window_frames:
                self._skip_window(
                    f"daily-{index}", start, end, skipped_frames,
                    "error", "分析积压，窗口跳过",
                )
            elif self._overlaps_outage(start, end):
                self._skip_window(
                    f"daily-{index}", start, end, skipped_frames,
                    "error", "RTSP 断流，未获取画面",
                )
            else:
                self._skip_window(
                    f"daily-{index}", start, end, skipped_frames,
                    "skipped", "窗口内未取到帧",
                )
            self._reset_spec()
            self._next_index += 1
            self._cursor = end
            self._state["last_allocated_end"] = end

    def _dispatch_window(
        self, index: int, start: float, end: float, frames: list[dict[str, Any]]
    ) -> None:
        window_id = f"grid-{index}"
        self._futures = {item for item in self._futures if not item.done()}
        if frames:
            if len(self._futures) >= self._queue_cap:
                self._skip_window(window_id, start, end, frames, "error", "分析积压，窗口跳过")
                return
            self._futures.add(self._executor.submit(
                self._analyze_window, window_id, start, end, frames
            ))
            return
        if self._overlaps_outage(start, end):
            self._skip_window(window_id, start, end, frames, "error", "RTSP 断流，未获取画面")
        else:
            self._skip_window(window_id, start, end, frames, "skipped", "窗口内未取到帧")

    def _skip_window(
        self, window_id: str, start: float, end: float,
        frames: list[dict[str, Any]], reason_type: str, reason: str,
    ) -> None:
        try:
            record_skipped(self.session_id, window_id, start, end, reason_type, reason)
        except Exception:
            # 会话被替代/中断后写入失败无需重试；缺口由 finish_session 的
            # missing 兜底为未知区间，不会被当作确认未发生。
            return
        finally:
            # 跳过窗口从不读帧（积压跳过的帧也无人再读），记录后立即用完即弃。
            _discard_frame_files(frames)

    def _analyze_window(
        self, window_id: str, start: float, end: float, frames: list[dict[str, Any]],
        sample_fps: float | None = None,
        spec_context: tuple[int, int] | None = None,
    ) -> None:
        """分析一个窗口；sample_fps 非 None 时（daily）均匀抽样送检并采纳 next_window。

        抽样只决定送检帧（模型请求、request_hash 与证据都基于送检帧），
        删除仍覆盖窗口内全部帧文件。家庭分支传 4 参保持原行为。
        """
        record_frames = frames
        if sample_fps is not None:
            record_frames = _sample_window_frames(frames, sample_fps, end - start)
        try:
            result = record_segment(
                self.session_id, window_id, start, end, record_frames,
                request_hash(record_frames),
            )
        except Exception:
            # 单窗口失败不中断整场会话；缺口由 finish_session 的 missing 兜底为未知。
            # 全天分支失败恢复基础窗口参数，与短时/兜底命中同一约定。
            if sample_fps is not None:
                self._reset_spec(spec_context[1] if spec_context is not None else None)
            return
        finally:
            # record_segment 返回（含失败）后不再读帧：模型请求、request_hash
            # 与证据落盘都已完成，按“抽帧用完即弃”删除本窗帧文件。
            _discard_frame_files(frames)
        if sample_fps is not None:
            next_window = (result or {}).get("next_window") or {}
            if spec_context is not None:
                index, epoch = spec_context
                self._adopt_spec(
                    next_window.get("segment_seconds", self._base_segment),
                    next_window.get("fps", self._base_fps),
                    index=index, epoch=epoch,
                )

    def _overlaps_outage(self, start: float, end: float) -> bool:
        intervals = list(self._outages)
        if self._outage_open is not None:
            intervals.append((self._outage_open, end))
        return any(a < end and b > start for a, b in intervals)


# 会话运行器注册表：同一会话至多一个 runner；替代发生时旧 runner 同步收尾。
_RUNNERS: dict[str, RtspSessionRunner] = {}
_REGISTRY_LOCK = threading.Lock()
# 网络探测在锁外；创建 DB 行、替代/排空、注册和 start 必须按来源整体串行。
_SOURCE_START_LOCKS = {
    "rtsp_camera": threading.Lock(),
    "daily_rtsp_camera": threading.Lock(),
}


def start_rtsp_session(
    behavior_ids: list[str], segment: float, fps: float, workers: int,
    timezone: str, *, daily: bool,
) -> dict:
    """探测 RTSP 流后创建会话并启动会话运行器，返回会话 dict。

    同 source 的完整启动序列串行化，避免两个请求交错成“running 行无 runner、
    interrupted 行却有 runner”。新 runner 注册时即持有其编排锁，stop 必须等
    start 完成；启动失败则把新行标 interrupted，不留下不可恢复的 running 行。
    """
    url, username, password = resolve_rtsp_credentials()
    ok, message = probe_rtsp_stream(url, username, password)
    if not ok:
        raise RtspCaptureError(message)
    source_kind = "daily_rtsp_camera" if daily else "rtsp_camera"
    with _SOURCE_START_LOCKS[source_kind]:
        session = create_session(
            behavior_ids, segment, fps, workers, timezone, source=source_kind,
        )
        frame_dir = tempfile.mkdtemp(prefix="rtsp-session-")
        anchor = time.monotonic()
        try:
            source = ReconnectingFrameSource(url, username, password, fps, frame_dir, anchor=anchor)
            runner = RtspSessionRunner(
                session["id"], source_kind, source, segment, fps, workers, frame_dir, anchor,
            )
        except Exception:
            shutil.rmtree(frame_dir, ignore_errors=True)
            reconcile_interrupted_sessions(force_rtsp_session_ids={session["id"]})
            raise
        with runner.orchestration_lock:
            with _REGISTRY_LOCK:
                replaced = [
                    item for item in _RUNNERS.values()
                    if item.source_kind == source_kind and item.session_id != session["id"]
                ]
                for item in replaced:
                    _RUNNERS.pop(item.session_id, None)
                _RUNNERS[session["id"]] = runner
            try:
                for item in replaced:
                    # 旧会话已被标为 interrupted：只收尾线程与临时文件，不再写库。
                    with item.orchestration_lock:
                        item.mark_stopping()
                        item.stop_capture()
                        item.cleanup_files()
                runner.start()
            except Exception:
                with _REGISTRY_LOCK:
                    if _RUNNERS.get(session["id"]) is runner:
                        _RUNNERS.pop(session["id"], None)
                runner.stop_capture()
                runner.cleanup_files()
                reconcile_interrupted_sessions(force_rtsp_session_ids={session["id"]})
                raise
        return get_session(session["id"])


def stop_rtsp_session(session_id: str) -> dict:
    """停止分配并排空分析，再 stop/finish；失败保留注册供同一路由重试。

    stop_session 已成功而 finish 失败时，重试会直接继续 finish，不会重复停止。
    只有完整收尾成功才注销 runner 和删除临时目录。
    """
    with _REGISTRY_LOCK:
        runner = _RUNNERS.get(session_id)
    if runner is None:
        get_session(session_id)  # 不存在时抛 SessionNotFoundError
        raise SessionConflictError("该会话没有运行中的 RTSP 采集")
    with runner.orchestration_lock:
        with _REGISTRY_LOCK:
            if _RUNNERS.get(session_id) is not runner:
                raise SessionConflictError("该会话没有运行中的 RTSP 采集")
        runner.mark_stopping()
        session = get_session(session_id)
        if session["status"] not in ("running", "stopping"):
            raise SessionConflictError("只有运行中或停止中的 RTSP 会话可以收尾")
        runner.stop_capture()
        if session["status"] == "running":
            end = runner.last_allocated_end
            stop_session(session_id, end, end)
        finish_session(session_id)
        runner.cleanup_files()
        with _REGISTRY_LOCK:
            _RUNNERS.pop(session_id, None)
    return get_session(session_id)


def get_rtsp_status(session_id: str) -> str | None:
    """返回 runner 状态 connecting|running|reconnecting|stopping；无 runner 返回 None。"""
    with _REGISTRY_LOCK:
        runner = _RUNNERS.get(session_id)
    return runner.status if runner is not None else None


def startup_rtsp_maintenance() -> None:
    """进程启动恢复：中断无 runner 的 RTSP 行，并清理遗留 rtsp-session-* 目录。

    同进程内已注册的 runner（例如测试或重复 lifespan）及其目录明确保留；不做
    重启后的自动续跑。只扫描系统临时目录的一级 RTSP 前缀目录，不碰上传临时目录。
    """
    with _REGISTRY_LOCK:
        active_ids = set(_RUNNERS)
        active_dirs = {
            os.path.realpath(item.frame_dir)
            for item in _RUNNERS.values()
        }
    reconcile_interrupted_sessions(
        interrupt_rtsp_without_runner=True,
        active_rtsp_session_ids=active_ids,
    )
    try:
        entries = os.scandir(tempfile.gettempdir())
    except OSError:
        return
    with entries:
        for entry in entries:
            if not entry.name.startswith("rtsp-session-"):
                continue
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                if os.path.realpath(entry.path) in active_dirs:
                    continue
                shutil.rmtree(entry.path, ignore_errors=True)
            except OSError:
                continue
