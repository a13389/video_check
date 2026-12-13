"""RTSP 拉流核心（RtspStream / ReconnectingFrameSource）与会话运行器的测试。

不启动真实 ffmpeg、不访问网络：
- RtspStream 通过注入的 popen_factory 接收脚本化的 stdout 管道字节（真实 os.pipe，
  含 select 超时、JPEG 跨块切分、EOF 流断）与假进程对象；
- ReconnectingFrameSource 通过 fake stream_factory 产出脚本化的帧/断流序列：
  fake 流的 read_frame 按脚本返回帧字节（写盘后返回帧字典）、None（模拟超时）
  或抛 OSError（模拟崩溃）。
拉流核心用例不触碰数据库；会话运行器用例（RtspSessionRunnerTests 与
DailyRtspSessionRunnerTests）通过 patch DATABASE_PATH/EVIDENCE_ROOT 使用临时库与
临时证据目录，并 mock 模型分析。全天用例经 TestClient 读取
GET /timeline/daily/sessions/{id} 验证摘要（只读路由，不 mock 会话数据）。
"""

import os
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from video_checker import behavior_store, timeline_service
from video_checker.api import app
from video_checker.rtsp_capture import (
    ReconnectingFrameSource,
    RtspCaptureError,
    RtspSessionRunner,
    RtspStream,
    get_rtsp_status,
    start_rtsp_session,
    stop_rtsp_session,
)
from video_checker.timeline_store import open_timeline_database


def make_jpeg(marker: int) -> bytes:
    """构造带 SOI/EOI 边界的最小 JPEG 字节串。"""
    return b"\xff\xd8" + f"frame-{marker}".encode("ascii") * 3 + b"\xff\xd9"


class ScriptedStream:
    """脚本化假流：按脚本产出帧字节、None 或抛异常；stop() 供断言回收调用。

    脚本项为 JPEG 字节时写盘到 frame_dir 并返回帧字典；字典里的 index/offset/
    time_precision 故意写成错误值，用来证明 ReconnectingFrameSource 会统一改写。
    """

    def __init__(self, script: list, frame_dir: str):
        self._script = list(script)
        self._frame_dir = frame_dir
        self._index = 0
        self.start_calls = 0
        self.stop_calls = 0

    def start(self) -> None:
        self.start_calls += 1

    def read_frame(self, timeout: float):
        if not self._script:
            return None
        item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if item is None:
            return None
        os.makedirs(self._frame_dir, exist_ok=True)
        index = self._index
        self._index += 1
        path = os.path.join(self._frame_dir, f"frame_{index:06d}.jpg")
        with open(path, "wb") as output:
            output.write(item)
        # 故意返回错误的 offset/time_precision，断言上层必须改写为契约值。
        return {"index": index, "path": path, "offset": 0.0, "time_precision": "estimated"}

    def stop(self) -> None:
        self.stop_calls += 1


class FakeProcess:
    """假 Popen：记录 terminate/kill/wait 调用，stubborn 模拟 terminate 后赖着不死。"""

    def __init__(self, stdout, *, stubborn: bool = False):
        self.stdout = stdout
        self.terminate_calls = 0
        self.kill_calls = 0
        self.wait_timeouts = []
        self._stubborn = stubborn
        self._killed = False

    def terminate(self) -> None:
        self.terminate_calls += 1

    def kill(self) -> None:
        self.kill_calls += 1
        self._killed = True

    def wait(self, timeout=None):
        self.wait_timeouts.append(timeout)
        if self._stubborn and not self._killed:
            raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=timeout)
        return 0


class RtspStreamTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.frame_dir = os.path.join(self.temp_dir.name, "frames")
        self._threads = []
        self._pipes = []
        self.addCleanup(self._cleanup_writer)

    def _cleanup_writer(self):
        for thread in self._threads:
            thread.join(timeout=1.0)
        for pipe in self._pipes:
            try:
                pipe.close()
            except OSError:
                pass

    def _spawn_writer(self, chunks: list, *, stubborn: bool = False) -> FakeProcess:
        """开真实 os.pipe 把脚本字节喂给 stdout 读端；float 项表示写入前的 sleep。"""
        read_fd, write_fd = os.pipe()
        stdout = os.fdopen(read_fd, "rb", buffering=0)
        self._pipes.append(stdout)

        def run():
            try:
                for chunk in chunks:
                    if isinstance(chunk, float):
                        time.sleep(chunk)
                    else:
                        os.write(write_fd, chunk)
            except OSError:
                pass
            finally:
                os.close(write_fd)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self._threads.append(thread)
        return FakeProcess(stdout=stdout, stubborn=stubborn)

    def _make_stream(self, process: FakeProcess) -> RtspStream:
        return RtspStream(
            "rtsp://cam/live", 1.0, self.frame_dir,
            popen_factory=lambda *args, **kwargs: process,
        )

    def test_start_builds_ffmpeg_command(self):
        captured = {}

        def popen_factory(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return FakeProcess(stdout=None)

        stream = RtspStream("rtsp://cam/live", 2.5, self.frame_dir, popen_factory=popen_factory)
        stream.start()
        self.assertEqual(
            captured["cmd"],
            [
                "ffmpeg", "-rtsp_transport", "tcp", "-i", "rtsp://cam/live",
                "-vf", "fps=2.5", "-f", "image2pipe", "-vcodec", "mjpeg", "-",
            ],
        )
        self.assertIs(captured["kwargs"]["stdout"], subprocess.PIPE)

    def test_reads_jpeg_frames_across_chunk_boundaries(self):
        jpeg_1, jpeg_2 = make_jpeg(1), make_jpeg(2)
        process = self._spawn_writer(
            [
                b"\x00\x11\xff\x22",  # 垃圾字节（0xff 不构成 SOI）
                jpeg_1[:1],  # SOI 前半
                jpeg_1[1:6],  # SOI 后半 + 载荷开头
                0.05,
                jpeg_1[6:],  # 帧 1 收尾（含 EOI）
                jpeg_2[:8],
                0.15,
                jpeg_2[8:-1],  # EOI 前半
                jpeg_2[-1:],  # EOI 后半
            ]
        )
        stream = self._make_stream(process)
        stream.start()

        first = stream.read_frame(1.0)
        second = stream.read_frame(1.0)

        for frame in (first, second):
            self.assertEqual(
                set(frame), {"index", "path", "offset", "time_precision"}
            )
            self.assertEqual(frame["time_precision"], "captured")
            self.assertGreaterEqual(frame["offset"], 0.0)
        self.assertEqual([first["index"], second["index"]], [0, 1])
        self.assertTrue(first["path"].endswith("frame_000000.jpg"))
        self.assertTrue(second["path"].endswith("frame_000001.jpg"))
        self.assertEqual(Path(first["path"]).read_bytes(), jpeg_1)
        self.assertEqual(Path(second["path"]).read_bytes(), jpeg_2)
        self.assertLess(first["offset"], second["offset"])

    def test_read_frame_timeout_returns_none(self):
        process = self._spawn_writer([0.5])  # 只延迟不写字节
        stream = self._make_stream(process)
        stream.start()
        started = time.monotonic()
        self.assertIsNone(stream.read_frame(0.05))
        self.assertLess(time.monotonic() - started, 0.4)
        stream.stop()

    def test_stream_end_raises_stream_level_error(self):
        jpeg = make_jpeg(1)
        process = self._spawn_writer([jpeg])  # 写完一帧即关管道 → EOF
        stream = self._make_stream(process)
        stream.start()
        frame = stream.read_frame(1.0)
        self.assertEqual(Path(frame["path"]).read_bytes(), jpeg)
        with self.assertRaises(OSError):
            stream.read_frame(1.0)

    def test_stop_terminates_and_reaps_process(self):
        process = self._spawn_writer([0.3])
        stream = self._make_stream(process)
        stream.start()
        stream.stop()
        self.assertEqual(process.terminate_calls, 1)
        self.assertEqual(process.kill_calls, 0)
        self.assertGreater(process.wait_timeouts[0], 0)

    def test_stop_kills_stubborn_process(self):
        process = self._spawn_writer([0.3], stubborn=True)
        stream = self._make_stream(process)
        stream.start()
        stream.stop()
        self.assertEqual(process.terminate_calls, 1)
        self.assertEqual(process.kill_calls, 1)
        self.assertEqual(len(process.wait_timeouts), 2)  # 有界 wait 超时后 kill 再回收


class ReconnectingFrameSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.frame_dir = os.path.join(self.temp_dir.name, "frames")

    def _factory(self, scripts: list, calls: list):
        """按序给每次建流发一份脚本的 fake stream_factory。"""

        def factory(input_url, fps, frame_dir):
            calls.append((input_url, fps, frame_dir))
            script = scripts[len(calls) - 1] if len(calls) <= len(scripts) else []
            return ScriptedStream(script, frame_dir)

        return factory

    def test_reads_frames_with_captured_offsets(self):
        """两帧间隔 0.2s：offset 递增、time_precision 为 captured、path 指向写盘 JPEG。"""
        jpeg_1, jpeg_2 = make_jpeg(1), make_jpeg(2)
        calls = []
        factory = self._factory([[jpeg_1, jpeg_2]], calls)
        source = ReconnectingFrameSource(
            "rtsp://cam/1", None, None, 1.0, self.frame_dir, stream_factory=factory
        )
        source.start()

        first = source.read_frame(1.0)
        time.sleep(0.2)
        second = source.read_frame(1.0)

        self.assertEqual(set(first), {"index", "path", "offset", "time_precision"})
        self.assertEqual(set(second), {"index", "path", "offset", "time_precision"})
        self.assertEqual(first["time_precision"], "captured")
        self.assertEqual(second["time_precision"], "captured")
        self.assertLess(first["offset"], second["offset"])
        self.assertGreaterEqual(second["offset"] - first["offset"], 0.15)
        self.assertEqual([first["index"], second["index"]], [0, 1])
        self.assertEqual(Path(first["path"]).read_bytes(), jpeg_1)
        self.assertEqual(Path(second["path"]).read_bytes(), jpeg_2)

    def test_reconnect_after_stream_error(self):
        """第一段流抛 OSError 后第二段流恢复出帧：connected 翻转、帧继续返回、工厂调用 ≥2 次。"""
        jpeg_1, jpeg_2 = make_jpeg(1), make_jpeg(2)
        calls = []
        factory = self._factory([[jpeg_1, OSError("connection reset")], [jpeg_2]], calls)
        source = ReconnectingFrameSource(
            "rtsp://cam/1", "alice", "s3cret", 1.0, self.frame_dir,
            stream_factory=factory, base_backoff=0.05,
        )
        source.start()
        self.assertIs(source.connected, True)

        first = source.read_frame(1.0)
        self.assertEqual(first["index"], 0)

        crashed = source.read_frame(1.0)  # fake 抛 OSError → 内部消化
        self.assertIsNone(crashed)
        self.assertIs(source.connected, False)

        time.sleep(0.08)  # 退避到期
        recovered = source.read_frame(1.0)
        self.assertIsNotNone(recovered)
        self.assertIs(source.connected, True)
        self.assertGreaterEqual(len(calls), 2)
        # 全局序号跨流续接（fake 流自身序号从 0 重新计）
        self.assertEqual(recovered["index"], 1)
        self.assertEqual(Path(recovered["path"]).read_bytes(), jpeg_2)
        # 重连不覆盖已写出的帧（每次建流用独立子目录）
        self.assertEqual(Path(first["path"]).read_bytes(), jpeg_1)
        self.assertNotEqual(calls[0][2], calls[1][2])
        # 建流 URL 复用 build_input_url 内存拼入凭据
        self.assertIn("alice:s3cret@", calls[0][0])

    def test_sustained_no_frame_timeout_reconnects_without_eof(self):
        """TCP 半开且一直返回 None： watchdog 必须断流重连，而非永久显示 running。"""
        calls = []
        recovered = make_jpeg(2)
        factory = self._factory([[None], [recovered]], calls)
        source = ReconnectingFrameSource(
            "rtsp://cam/1", None, None, 1.0, self.frame_dir,
            stream_factory=factory, base_backoff=0.01, no_frame_timeout=0.03,
        )
        source.start()
        self.assertTrue(source.connected)
        time.sleep(0.04)
        self.assertIsNone(source.read_frame(0))
        self.assertFalse(source.connected)
        time.sleep(0.02)
        frame = source.read_frame(0)
        self.assertIsNotNone(frame)
        self.assertTrue(source.connected)
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(Path(frame["path"]).read_bytes(), recovered)
        source.stop()

    def test_backoff_does_not_hang_when_unavailable(self):
        """流一直失败时 read_frame 在超时内返回 None，不抛错。"""
        calls = []
        factory = self._factory([[OSError("down")]], calls)
        source = ReconnectingFrameSource(
            "rtsp://cam/1", None, None, 1.0, self.frame_dir, stream_factory=factory
        )
        source.start()

        started = time.monotonic()
        result = source.read_frame(0.1)
        self.assertIsNone(result)
        self.assertLess(time.monotonic() - started, 0.5)

        deadline = time.monotonic() + 0.4
        reads = 0
        while time.monotonic() < deadline:
            self.assertIsNone(source.read_frame(0.1))
            reads += 1
        self.assertGreater(reads, 2)  # 循环没有被单次调用卡住
        self.assertEqual(len(calls), 1)  # 默认 1s 退避内不重建流
        self.assertIs(source.connected, False)

    def test_stop_terminates_stream(self):
        """stop() 后 fake 流的 stop() 被调用。"""
        created = []

        def factory(input_url, fps, frame_dir):
            stream = ScriptedStream([make_jpeg(1)], frame_dir)
            created.append(stream)
            return stream

        source = ReconnectingFrameSource(
            "rtsp://cam/1", None, None, 1.0, self.frame_dir, stream_factory=factory
        )
        source.start()
        source.stop()
        self.assertEqual(created[0].stop_calls, 1)
        self.assertIsNone(source.read_frame(0.1))
        self.assertIs(source.connected, False)

    def test_backoff_is_capped_at_max(self):
        """指数退避封顶后仍持续重试（base=4ms、max=8ms 时 9 次建流远快于不封顶）。"""
        calls = []

        def factory(input_url, fps, frame_dir):
            calls.append(time.monotonic())
            return ScriptedStream([OSError("down")], frame_dir)

        source = ReconnectingFrameSource(
            "rtsp://cam/1", None, None, 1.0, self.frame_dir,
            stream_factory=factory, base_backoff=0.004, max_backoff=0.008,
        )
        source.start()
        deadline = time.monotonic() + 1.5
        while len(calls) < 9 and time.monotonic() < deadline:
            source.read_frame(0.01)
        self.assertGreaterEqual(len(calls), 9)


class FakeTimelineSource:
    """按真实时间轴出帧/断流的假帧源，供会话运行器测试使用。

    schedule 为 [(mode, duration), ...]，mode 取 "frames"（按 fps 名义时刻出帧）
    或 "outage"（connected=False，read_frame 返回 None）。offset 用真实单调时钟，
    与 ReconnectingFrameSource 契约一致（anchor 缺省取 start() 时刻）。名义时刻
    落在断流阶段的帧被整帧丢弃（断流期间摄像头没有画面），帧只在交付时刻归属
    对应网格窗口，保证断流窗口归属确定、不受调度抖动影响。
    """

    def __init__(self, url, username, password, fps, frame_dir, schedule, **kwargs):
        self._fps = fps
        self._frame_dir = frame_dir
        self._schedule = list(schedule)
        self._anchor = kwargs.get("anchor")
        self._started = False
        self._stopped = False
        self._next_frame = 0
        self._index = 0
        self.stop_calls = 0

    def start(self) -> None:
        if self._anchor is None:
            self._anchor = time.monotonic()
        self._started = True

    def stop(self) -> None:
        self._stopped = True
        self.stop_calls += 1

    def _phase_at(self, elapsed: float) -> tuple[str, float]:
        """返回 (mode, 当前阶段剩余秒数)；脚本播完后保持 frames 在线。"""
        cursor = 0.0
        for mode, duration in self._schedule:
            cursor += duration
            if elapsed < cursor:
                return mode, cursor - elapsed
        return "frames", 0.0

    @property
    def connected(self) -> bool:
        if not self._started or self._stopped:
            return False
        mode, _remaining = self._phase_at(time.monotonic() - self._anchor)
        return mode == "frames"

    def read_frame(self, timeout: float):
        deadline = time.monotonic() + max(float(timeout), 0.0)
        while not self._stopped:
            now = time.monotonic()
            elapsed = now - self._anchor
            mode, remaining = self._phase_at(elapsed)
            nominal = self._next_frame / self._fps
            if mode == "outage":
                # 断流阶段：名义时刻落在本阶段的帧整帧丢弃。
                if elapsed >= nominal:
                    self._next_frame += 1
                wait = min(remaining, deadline - now)
                if wait <= 0:
                    return None
                time.sleep(wait)
                continue
            if elapsed >= nominal:
                self._next_frame += 1
                if self._phase_at(nominal)[0] == "outage":
                    continue  # 该帧名义时刻在断流内，不存在
                return self._deliver(elapsed)
            wait = min(nominal - elapsed, deadline - now)
            if wait <= 0:
                return None
            time.sleep(wait)
        return None

    def _deliver(self, offset: float):
        os.makedirs(self._frame_dir, exist_ok=True)
        index = self._index
        self._index += 1
        path = os.path.join(self._frame_dir, f"frame_{index:06d}.jpg")
        with open(path, "wb") as output:
            output.write(b"\xff\xd8" + f"fake-{index}".encode("ascii") + b"\xff\xd9")
        return {"index": index, "path": path, "offset": offset, "time_precision": "captured"}


class RtspRunnerTestMixin:
    """会话运行器测试共用的隔离与假件（不含用例）。

    用假帧源替换 ReconnectingFrameSource（不启动真实 ffmpeg）、mock
    analyze_multi_segment（不访问真实模型）；DATABASE_PATH 与 EVIDENCE_ROOT
    指向临时目录。窗口采用小参数（segment=0.2、fps=5）快速跑满网格。
    """

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        for target, value in (
            ("video_checker.settings.DATABASE_PATH", Path(self.temp_dir.name, "test.db")),
            ("video_checker.evidence_store.EVIDENCE_ROOT", Path(self.temp_dir.name, "evidence")),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = patch.dict(os.environ, {"DASHSCOPE_API_KEY": "test-key"}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        behavior_store.initialize_default_behaviors()
        self.behavior_ids = behavior_store.get_enabled_behavior_ids()[:1]
        self.sources = []
        self.addCleanup(self._stop_leftover_sessions)

    def _stop_leftover_sessions(self):
        for source in self.sources:
            try:
                source.stop()
            except Exception:
                pass

    def _source_factory(self, schedule):
        instances = self.sources

        def factory(url, username, password, fps, frame_dir, **kwargs):
            fake = FakeTimelineSource(url, username, password, fps, frame_dir, schedule, **kwargs)
            instances.append(fake)
            return fake

        return factory

    def _patches(self, schedule, analyze):
        return (
            patch("video_checker.rtsp_capture.resolve_rtsp_credentials",
                  return_value=("rtsp://cam/live", None, None)),
            patch("video_checker.rtsp_capture.probe_rtsp_stream",
                  return_value=(True, "连接成功，已读取到首帧")),
            patch("video_checker.rtsp_capture.ReconnectingFrameSource",
                  self._source_factory(schedule)),
            patch("video_checker.timeline_service.analyze_multi_segment", analyze),
        )


class RtspStartupMaintenanceTests(RtspRunnerTestMixin, unittest.TestCase):
    """进程启动恢复：无 runner 的 RTSP 行立即中断，活动 runner 与目录不受影响。"""

    def test_startup_interrupts_runnerless_rtsp_and_cleans_only_stale_rtsp_dirs(self):
        from video_checker.rtsp_capture import startup_rtsp_maintenance

        family = timeline_service.create_session(
            self.behavior_ids, 15, 1, 1, "Asia/Shanghai", source="rtsp_camera"
        )
        daily = timeline_service.create_session(
            self.behavior_ids, 15, 1, 1, "Asia/Shanghai", source="daily_rtsp_camera"
        )
        timeline_service.stop_session(daily["id"], 0, 0)
        browser = timeline_service.create_session(
            self.behavior_ids, 15, 1, 1, "Asia/Shanghai", source="browser_camera"
        )
        temp_root = Path(self.temp_dir.name, "server-tmp")
        stale = temp_root / "rtsp-session-stale"
        unrelated = temp_root / "unrelated-upload"
        stale.mkdir(parents=True)
        unrelated.mkdir()
        (stale / "frame.jpg").write_bytes(make_jpeg(1))

        with patch("video_checker.rtsp_capture.tempfile.gettempdir", return_value=str(temp_root)):
            startup_rtsp_maintenance()

        self.assertEqual(timeline_service.get_session(family["id"])["status"], "interrupted")
        self.assertEqual(timeline_service.get_session(daily["id"])["status"], "interrupted")
        self.assertEqual(timeline_service.get_session(browser["id"])["status"], "running")
        self.assertFalse(stale.exists())
        self.assertTrue(unrelated.exists())

    def test_startup_does_not_interrupt_registered_runner_or_delete_its_directory(self):
        from video_checker.rtsp_capture import startup_rtsp_maintenance

        session = timeline_service.create_session(
            self.behavior_ids, 15, 1, 1, "Asia/Shanghai", source="rtsp_camera"
        )
        temp_root = Path(self.temp_dir.name, "server-tmp")
        active_dir = temp_root / "rtsp-session-active"
        active_dir.mkdir(parents=True)
        runner = SimpleNamespace(
            source_kind="rtsp_camera", frame_dir=str(active_dir), status="running"
        )
        with patch("video_checker.rtsp_capture._RUNNERS", {session["id"]: runner}):
            with patch("video_checker.rtsp_capture.tempfile.gettempdir", return_value=str(temp_root)):
                startup_rtsp_maintenance()
            self.assertEqual(timeline_service.get_session(session["id"])["status"], "running")
        self.assertTrue(active_dir.exists())


class RtspSessionRunnerTests(RtspRunnerTestMixin, unittest.TestCase):
    """家庭固定网格会话运行器（start_rtsp_session/stop_rtsp_session）生命周期测试。"""

    def test_family_session_lifecycle(self):
        calls = []

        def analyze(provider_cfg, api_key, behaviors, start, end, frames):
            calls.append((start, end))
            return {
                "start": start, "end": end, "status": "success",
                "assessments": {
                    item["id"]: {"found": True, "confidence": "high", "evidence": "在画面中"}
                    for item in behaviors
                },
                "error_type": "", "error_detail": "",
                "used_frame_indices": [frames[0]["index"]],
            }

        with ExitStack() as stack:
            for item in self._patches([("frames", 2.0)], analyze):
                stack.enter_context(item)
            session = start_rtsp_session(self.behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=False)
            time.sleep(0.75)
            result = stop_rtsp_session(session["id"])

        self.assertEqual(result["status"], "completed")
        self.assertGreaterEqual(len(calls), 2)
        observations = sorted(result["observations"], key=lambda item: item["start_offset"])
        cursor = 0.0
        for item in observations:
            self.assertAlmostEqual(item["start_offset"], cursor, places=6)
            cursor = item["end_offset"]
        self.assertAlmostEqual(cursor, result["last_allocated_end"], places=6)
        with closing(open_timeline_database()) as connection:
            claims = connection.execute(
                "SELECT COUNT(*) FROM segment_request_claims WHERE session_id = ?",
                (session["id"],),
            ).fetchone()[0]
        self.assertEqual(claims, 0)

    def test_stop_waits_inflight_window(self):
        """分析阻塞期间立即停止：在途窗口必须落库后 stop 才返回，不 409、不丢。"""
        entered = threading.Event()
        release = threading.Event()

        def analyze(provider_cfg, api_key, behaviors, start, end, frames):
            entered.set()
            release.wait(5.0)
            return {
                "start": start, "end": end, "status": "success",
                "assessments": {
                    item["id"]: {"found": True, "confidence": "high", "evidence": "在画面中"}
                    for item in behaviors
                },
                "error_type": "", "error_detail": "",
                "used_frame_indices": [frames[0]["index"]],
            }

        def release_soon():
            time.sleep(0.5)
            release.set()

        with ExitStack() as stack:
            for item in self._patches([("frames", 2.0)], analyze):
                stack.enter_context(item)
            session = start_rtsp_session(self.behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=False)
            self.assertTrue(entered.wait(1.0))
            threading.Thread(target=release_soon, daemon=True).start()
            result = stop_rtsp_session(session["id"])

        self.assertEqual(result["status"], "completed")
        window_ids = {item["window_id"] for item in result["observations"]}
        self.assertIn("grid-0", window_ids)
        recorded = [item for item in result["observations"] if item["window_id"] == "grid-0"]
        self.assertEqual(recorded[0]["status"], "success")
        with closing(open_timeline_database()) as connection:
            claims = connection.execute(
                "SELECT COUNT(*) FROM segment_request_claims WHERE session_id = ?",
                (session["id"],),
            ).fetchone()[0]
        self.assertEqual(claims, 0)

    def test_outage_produces_skipped_coverage(self):
        """0.2~0.6s 断流：断流区间被连续 skipped（error_detail 含“断流”）窗口无重叠无缝隙覆盖。"""

        def analyze(provider_cfg, api_key, behaviors, start, end, frames):
            return {
                "start": start, "end": end, "status": "success",
                "assessments": {
                    item["id"]: {"found": True, "confidence": "high", "evidence": "在画面中"}
                    for item in behaviors
                },
                "error_type": "", "error_detail": "",
                "used_frame_indices": [frames[0]["index"]],
            }

        schedule = [("frames", 0.2), ("outage", 0.4), ("frames", 0.8)]
        with ExitStack() as stack:
            for item in self._patches(schedule, analyze):
                stack.enter_context(item)
            session = start_rtsp_session(self.behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=False)
            time.sleep(0.75)
            result = stop_rtsp_session(session["id"])

        self.assertEqual(result["status"], "completed")
        outage_windows = sorted(
            (
                item for item in result["observations"]
                if item["status"] == "skipped" and "断流" in (item["error_detail"] or "")
            ),
            key=lambda item: item["start_offset"],
        )
        self.assertEqual(len(outage_windows), 2)
        for previous, current in zip(outage_windows, outage_windows[1:]):
            self.assertAlmostEqual(previous["end_offset"], current["start_offset"], places=6)
        self.assertAlmostEqual(outage_windows[0]["start_offset"], 0.2, places=6)
        self.assertAlmostEqual(outage_windows[-1]["end_offset"], 0.6, places=6)

    def test_replacement_stops_old_runner(self):
        """同 source 连开两个会话：旧会话 interrupted、旧 runner 退出、观察不再增长。"""

        def analyze(provider_cfg, api_key, behaviors, start, end, frames):
            return {
                "start": start, "end": end, "status": "success",
                "assessments": {
                    item["id"]: {"found": True, "confidence": "high", "evidence": "在画面中"}
                    for item in behaviors
                },
                "error_type": "", "error_detail": "",
                "used_frame_indices": [frames[0]["index"]],
            }

        with ExitStack() as stack:
            for item in self._patches([("frames", 3.0)], analyze):
                stack.enter_context(item)
            first = start_rtsp_session(self.behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=False)
            time.sleep(0.35)
            second = start_rtsp_session(self.behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=False)
            from video_checker.timeline_service import get_session
            old = get_session(first["id"])
            self.assertEqual(old["status"], "interrupted")
            self.assertIsNone(get_rtsp_status(first["id"]))
            self.assertTrue(self.sources[0].stop_calls >= 1)
            frozen = len(old["observations"])
            time.sleep(0.4)
            self.assertEqual(len(get_session(first["id"])["observations"]), frozen)
            self.assertIsNotNone(get_rtsp_status(second["id"]))
            final = stop_rtsp_session(second["id"])
        self.assertEqual(final["status"], "completed")

    def test_rtsp_status_values(self):
        """运行中返回 running、断流期间 reconnecting、停止后 None。"""

        def analyze(provider_cfg, api_key, behaviors, start, end, frames):
            return {
                "start": start, "end": end, "status": "success",
                "assessments": {
                    item["id"]: {"found": True, "confidence": "high", "evidence": "在画面中"}
                    for item in behaviors
                },
                "error_type": "", "error_detail": "",
                "used_frame_indices": [frames[0]["index"]],
            }

        schedule = [("frames", 0.35), ("outage", 0.35), ("frames", 0.6)]
        with ExitStack() as stack:
            for item in self._patches(schedule, analyze):
                stack.enter_context(item)
            session = start_rtsp_session(self.behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=False)
            time.sleep(0.15)
            self.assertEqual(get_rtsp_status(session["id"]), "running")
            time.sleep(0.35)
            self.assertEqual(get_rtsp_status(session["id"]), "reconnecting")
            stop_rtsp_session(session["id"])
            self.assertIsNone(get_rtsp_status(session["id"]))

    def test_frame_files_pruned_per_window(self):
        """抽帧用完即弃：已记录窗口的帧文件即时删除，最多保留当前窗口，stop 后清零。"""
        recorded_paths = []

        def analyze(provider_cfg, api_key, behaviors, start, end, frames):
            recorded_paths.extend(frame["path"] for frame in frames)
            return {
                "start": start, "end": end, "status": "success",
                "assessments": {
                    item["id"]: {"found": True, "confidence": "high", "evidence": "在画面中"}
                    for item in behaviors
                },
                "error_type": "", "error_detail": "",
                "used_frame_indices": [frames[0]["index"]],
            }

        def jpg_files(root):
            return [
                os.path.join(dirpath, name)
                for dirpath, _dirs, names in os.walk(root)
                for name in names if name.endswith(".jpg")
            ]

        with ExitStack() as stack:
            for item in self._patches([("frames", 2.0)], analyze):
                stack.enter_context(item)
            session = start_rtsp_session(self.behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=False)
            time.sleep(0.55)
            frame_dir = self.sources[0]._frame_dir
            self.assertGreaterEqual(len(recorded_paths), 2)
            for path in recorded_paths:
                self.assertFalse(os.path.exists(path), f"已记录窗口的帧文件应已删除: {path}")
            # 只允许剩下当前（尚未分配）窗口的帧。
            self.assertLessEqual(len(jpg_files(frame_dir)), 2)
            result = stop_rtsp_session(session["id"])
        self.assertEqual(result["status"], "completed")
        self.assertFalse(os.path.exists(frame_dir))

    def test_spawn_failure_marks_new_session_interrupted_and_cleans_registration(self):
        def analyze(*args):
            raise AssertionError("启动失败时不应发起模型分析")

        with ExitStack() as stack:
            for item in self._patches([("frames", 1.0)], analyze):
                stack.enter_context(item)
            stack.enter_context(patch(
                "video_checker.rtsp_capture.RtspSessionRunner.start",
                side_effect=OSError("spawn failed"),
            ))
            with self.assertRaises(OSError):
                start_rtsp_session(
                    self.behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=False
                )
        session = timeline_service.list_sessions(source="rtsp_camera")["items"][0]
        self.assertEqual(session["status"], "interrupted")
        self.assertIsNone(session["rtsp_status"])
        self.assertFalse(os.path.exists(self.sources[0]._frame_dir))

    def test_finish_failure_keeps_recoverable_runner_and_stop_retry_finishes(self):
        from video_checker import rtsp_capture

        real_finish = rtsp_capture.finish_session
        attempts = 0

        def flaky_finish(session_id, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("temporary finish failure")
            return real_finish(session_id, **kwargs)

        with ExitStack() as stack:
            for item in self._patches([("frames", 2.0)], self._successful_analyze):
                stack.enter_context(item)
            stack.enter_context(patch("video_checker.rtsp_capture.finish_session", side_effect=flaky_finish))
            session = start_rtsp_session(
                self.behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=False
            )
            time.sleep(0.25)
            with self.assertRaisesRegex(RuntimeError, "temporary finish failure"):
                stop_rtsp_session(session["id"])
            self.assertEqual(timeline_service.get_session(session["id"])["status"], "stopping")
            self.assertEqual(get_rtsp_status(session["id"]), "stopping")
            result = stop_rtsp_session(session["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(attempts, 2)
        self.assertIsNone(get_rtsp_status(session["id"]))

    @staticmethod
    def _successful_analyze(provider_cfg, api_key, behaviors, start, end, frames):
        return {
            "start": start, "end": end, "status": "success",
            "assessments": {
                item["id"]: {"found": True, "confidence": "high", "evidence": "在画面中"}
                for item in behaviors
            },
            "error_type": "", "error_detail": "",
            "used_frame_indices": [frames[0]["index"]],
        }

    def test_concurrent_same_source_starts_keep_db_and_runner_in_sync(self):
        """强制首个 create 后暂停：无论线程怎样交错，running 行必须对应唯一活动 runner。"""
        from video_checker import rtsp_capture

        real_create = rtsp_capture.create_session
        first_created = threading.Event()
        release_first = threading.Event()
        second_done = threading.Event()
        count_lock = threading.Lock()
        create_count = 0
        sessions = {}
        errors = []

        def controlled_create(*args, **kwargs):
            nonlocal create_count
            with count_lock:
                create_count += 1
                is_first = create_count == 1
            created = real_create(*args, **kwargs)
            if is_first:
                first_created.set()
                release_first.wait(2.0)
            return created

        def run_start(name):
            try:
                sessions[name] = start_rtsp_session(
                    self.behavior_ids, 1.0, 1.0, 1, "Asia/Shanghai", daily=False
                )
            except Exception as error:  # 汇集到主线程断言，避免后台异常被吞掉。
                errors.append(error)
            finally:
                if name == "second":
                    second_done.set()

        with ExitStack() as stack:
            for item in self._patches([("frames", 3.0)], self._successful_analyze):
                stack.enter_context(item)
            stack.enter_context(patch("video_checker.rtsp_capture.create_session", side_effect=controlled_create))
            first_thread = threading.Thread(target=run_start, args=("first",))
            first_thread.start()
            self.assertTrue(first_created.wait(1.0))
            second_thread = threading.Thread(target=run_start, args=("second",))
            second_thread.start()
            second_done.wait(0.25)
            release_first.set()
            first_thread.join(5.0)
            second_thread.join(5.0)
            self.assertFalse(first_thread.is_alive())
            self.assertFalse(second_thread.is_alive())
            self.assertFalse(errors)
            states = {
                name: timeline_service.get_session(created["id"])
                for name, created in sessions.items()
            }
            running = [item for item in states.values() if item["status"] == "running"]
            self.assertEqual(len(running), 1, states)
            for item in states.values():
                if item["status"] == "running":
                    self.assertIsNotNone(item["rtsp_status"], item)
                else:
                    self.assertIsNone(item["rtsp_status"], item)
            for created in sessions.values():
                try:
                    stop_rtsp_session(created["id"])
                except Exception:
                    pass

    def test_stop_capture_joins_heartbeat_thread_with_bounded_timeout(self):
        source = Mock()
        runner = RtspSessionRunner(
            "not-in-db", "rtsp_camera", source, 1.0, 1.0, 1,
            self.temp_dir.name, time.monotonic(),
        )
        runner._keeper_stop = threading.Event()
        runner._keeper = Mock()
        runner.stop_capture()
        runner._keeper.join.assert_called_once()
        timeout = runner._keeper.join.call_args.kwargs["timeout"]
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 10.0)
        self.assertTrue(runner._keeper_stop.is_set())

    def test_probe_failure_raises_rtsp_capture_error(self):
        """探测失败抛 RtspCaptureError（消息为探测原文，API 层渲染 422 文案）。"""

        def analyze(provider_cfg, api_key, behaviors, start, end, frames):
            raise AssertionError("不应发起模型分析")

        with ExitStack() as stack:
            stack.enter_context(patch(
                "video_checker.rtsp_capture.resolve_rtsp_credentials",
                return_value=("rtsp://cam/live", None, None),
            ))
            stack.enter_context(patch(
                "video_checker.rtsp_capture.probe_rtsp_stream",
                return_value=(False, "连接超时"),
            ))
            with self.assertRaises(RtspCaptureError) as caught:
                start_rtsp_session(self.behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=False)
        self.assertEqual(str(caught.exception), "连接超时")


class DailyRtspSessionRunnerTests(RtspRunnerTestMixin, unittest.TestCase):
    """全天 RTSP 会话（daily=True 自适应窗口）运行器测试。

    用假帧源与 mock 分析驱动真实调度分支：稳定连续命中使 next_window 变长、
    窗口首尾相接；断流缺口按 base_segment 补 skipped 窗口。摘要经
    GET /timeline/daily/sessions/{id}（TestClient 只读路由）验证。
    """

    def setUp(self):
        super().setUp()
        self.daily_behavior_ids = [behavior_store.create_behavior({
            "name": "测试持续行为", "kind": "continuous", "evidence_prompt": "人物持续测试中。",
            "exclusions": "", "enabled": True, "include_daily_summary": True,
            "merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120,
            "sampling_policy": {"segment_seconds": 15, "fps": 1, "max_segment_seconds": 600},
        })["id"]]

    @staticmethod
    def _stable_hit_analyze():
        """稳定连续命中（high）的 mock 分析，使 next_window 持续延长。"""

        def analyze(provider_cfg, api_key, behaviors, start, end, frames):
            return {
                "start": start, "end": end, "status": "success",
                "assessments": {
                    item["id"]: {"found": True, "confidence": "high", "evidence": "在画面中"}
                    for item in behaviors
                },
                "error_type": "", "error_detail": "",
                "used_frame_indices": [frames[0]["index"]],
            }

        return analyze

    def test_daily_rtsp_adaptive_windows(self):
        """稳定连续命中使 next_window 变长：后续窗口 end-start > base_segment，且窗口连续无缝。"""
        with ExitStack() as stack:
            for item in self._patches([("frames", 2.0)], self._stable_hit_analyze()):
                stack.enter_context(item)
            session = start_rtsp_session(
                self.daily_behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=True,
            )
            time.sleep(1.2)
            result = stop_rtsp_session(session["id"])

        self.assertEqual(result["status"], "completed")
        observations = sorted(result["observations"], key=lambda item: item["start_offset"])
        self.assertGreaterEqual(len(observations), 3)
        cursor = 0.0
        for item in observations:
            self.assertAlmostEqual(item["start_offset"], cursor, places=6)
            cursor = item["end_offset"]
        self.assertAlmostEqual(cursor, result["last_allocated_end"], places=6)
        lengths = [item["end_offset"] - item["start_offset"] for item in observations]
        # 加 1e-6 容差，避免浮点噪声（0.20000000000000007）伪装成自适应增长。
        self.assertGreater(lengths[-1], 0.2 + 1e-6, f"后续窗口应长于 base_segment: {lengths}")
        self.assertGreater(lengths[-1], lengths[0] + 1e-6, f"窗口应随 next_window 增长: {lengths}")

    def _make_spec_test_runner(self):
        runner = RtspSessionRunner(
            "daily-spec-test", "daily_rtsp_camera", Mock(), 0.2, 5.0, 2,
            self.temp_dir.name, time.monotonic(),
        )
        frames = []
        for index, offset in enumerate((0.1, 0.5, 0.7)):
            path = Path(self.temp_dir.name, f"spec-{index}.jpg")
            path.write_bytes(make_jpeg(index))
            frames.append({
                "index": index, "path": str(path), "offset": offset,
                "time_precision": "captured",
            })
        runner._pending_frames = frames
        runner._next_spec = (0.4, 5.0)
        return runner

    def test_daily_slow_analysis_allocates_base_instead_of_stale_extended_spec(self):
        runner = self._make_spec_test_runner()
        entered = threading.Event()
        entered_later = threading.Event()
        release = threading.Event()
        calls = {}

        def record(session_id, window_id, start, end, *args):
            calls[window_id] = (start, end)
            if window_id == "daily-0":
                entered.set()
                release.wait(2.0)
            elif window_id == "daily-1":
                entered_later.set()
            return {"next_window": {"segment_seconds": 0.8, "fps": 2.0}}

        with patch("video_checker.rtsp_capture.record_segment", side_effect=record):
            try:
                runner._allocate_daily_windows(0.41)
                self.assertTrue(entered.wait(1.0))
                runner._allocate_daily_windows(0.81)
                self.assertTrue(entered_later.wait(1.0))
                self.assertIn("daily-1", calls)
                self.assertAlmostEqual(calls["daily-1"][1], 0.6, places=6)
            finally:
                release.set()
                runner._executor.shutdown(wait=True)

    def test_daily_failure_reset_cannot_be_overwritten_by_older_success(self):
        runner = self._make_spec_test_runner()
        entered_zero = threading.Event()
        entered_one = threading.Event()
        release_zero = threading.Event()
        release_one = threading.Event()

        def record(session_id, window_id, start, end, *args):
            if window_id == "daily-0":
                entered_zero.set()
                release_zero.wait(2.0)
                return {"next_window": {"segment_seconds": 0.8, "fps": 2.0}}
            if window_id == "daily-1":
                entered_one.set()
                release_one.wait(2.0)
                raise RuntimeError("analysis failed")
            return {"next_window": {"segment_seconds": 0.2, "fps": 5.0}}

        with patch("video_checker.rtsp_capture.record_segment", side_effect=record):
            try:
                runner._allocate_daily_windows(0.41)
                self.assertTrue(entered_zero.wait(1.0))
                runner._allocate_daily_windows(0.81)
                self.assertTrue(entered_one.wait(1.0))
                release_one.set()
                deadline = time.monotonic() + 1.0
                while not any(item.done() for item in runner._futures):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.005)
                release_zero.set()
                runner._executor.shutdown(wait=True)
            finally:
                release_zero.set()
                release_one.set()
                runner._executor.shutdown(wait=True)
        self.assertEqual(runner._current_spec(), (0.2, 5.0))

    def test_daily_rtsp_result_shape(self):
        """stop 后 GET /timeline/daily/sessions/{id} 返回含 activities/unknown 的摘要
        （与浏览器全天会话同构），未知区间含断流段，断流缺口按 base_segment 补窗。"""
        schedule = [("frames", 0.8), ("outage", 0.8), ("frames", 0.8)]
        with ExitStack() as stack:
            for item in self._patches(schedule, self._stable_hit_analyze()):
                stack.enter_context(item)
            session = start_rtsp_session(
                self.daily_behavior_ids, 0.2, 5.0, 1, "Asia/Shanghai", daily=True,
            )
            time.sleep(1.75)
            result = stop_rtsp_session(session["id"])

        self.assertEqual(result["status"], "completed")
        observations = sorted(result["observations"], key=lambda item: item["start_offset"])
        lengths = [item["end_offset"] - item["start_offset"] for item in observations]
        self.assertTrue(
            any(length > 0.2 + 1e-6 for length in lengths),
            f"自适应窗口应出现长于 base_segment 的分析窗口: {lengths}",
        )

        client = TestClient(app)
        response = client.get(f"/timeline/daily/sessions/{session['id']}")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["session_id"], session["id"])
        self.assertEqual(body["status"], "completed")
        for key in ("activities", "pending_candidates", "unknown_intervals", "evidence", "next_window"):
            self.assertIn(key, body)

        outage_unknown = sorted(
            (
                item for item in body["unknown_intervals"]
                if "断流" in (item.get("error_detail") or "")
            ),
            key=lambda item: item["start_offset"],
        )
        self.assertEqual(len(outage_unknown), 4, body["unknown_intervals"])
        self.assertAlmostEqual(outage_unknown[0]["start_offset"], 0.8, places=6)
        self.assertAlmostEqual(outage_unknown[-1]["end_offset"], 1.6, places=6)
        for previous, current in zip(outage_unknown, outage_unknown[1:]):
            self.assertAlmostEqual(previous["end_offset"], current["start_offset"], places=6)
        for item in outage_unknown:
            self.assertAlmostEqual(item["end_offset"] - item["start_offset"], 0.2, places=6)


if __name__ == "__main__":
    unittest.main()
