"""并发打开/关闭同一数据库文件的死锁回归测试。

SQLite 3.51.0（macOS）的 unix VFS 存在锁序反转：findReusableFd（打开路径）
与 sqlite3WalClose → unixLock（关闭/收尾路径）互相等待 unixBigLock 与
pLockMutex，线程全部卡死在 __psynch_mutexwait。子进程内做“新建库 + 并发
写事务 + 只读 + 关闭”风暴，父进程限时等待：挂起即测试失败并随子进程回收。
"""
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

WORKER = textwrap.dedent(
    """
    import os
    import sys
    import threading
    from contextlib import closing

    sys.path.insert(0, sys.argv[1])
    base_dir = sys.argv[2]

    from video_checker.timeline_store import open_timeline_database

    ROUNDS = 30
    PER_THREAD = 8

    def round_once(round_index):
        # 每轮换新库文件，复现新建库 DELETE→WAL 转换与并发初始化的窗口。
        os.environ["VIDEO_CHECK_SETTINGS_DB"] = os.path.join(
            base_dir, f"storm_{round_index}.db"
        )
        barrier = threading.Barrier(4)
        errors = []

        def writer(worker_index):
            barrier.wait()
            try:
                for i in range(PER_THREAD):
                    with closing(open_timeline_database()) as connection:
                        connection.execute("BEGIN IMMEDIATE")
                        with connection:
                            connection.execute(
                                "INSERT INTO app_state (key, value) VALUES (?, ?)",
                                (f"k{worker_index}-{i}", "v"),
                            )
            except Exception as error:  # noqa: BLE001 - 汇总后统一失败
                errors.append(error)

        def reader():
            barrier.wait()
            try:
                for _ in range(PER_THREAD):
                    with closing(open_timeline_database()) as connection:
                        connection.execute(
                            "SELECT COUNT(*) FROM schema_migrations"
                        ).fetchall()
            except Exception as error:  # noqa: BLE001 - 汇总后统一失败
                errors.append(error)

        threads = [threading.Thread(target=writer, args=(n,)) for n in range(3)]
        threads.append(threading.Thread(target=reader))
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        if any(thread.is_alive() for thread in threads):
            os._exit(3)
        if errors:
            print(f"worker errors: {errors}", flush=True)
            os._exit(4)

    for index in range(ROUNDS):
        round_once(index)
    print("STORM-OK", flush=True)
    """
)


LOOP_WORKER = textwrap.dedent(
    """
    import sys
    import unittest

    sys.path.insert(0, sys.argv[1])
    name = (
        "tests.test_daily_job.DailyJobTests."
        "test_round_loop_reuses_record_segment_snapshots"
    )
    for i in range(15):
        suite = unittest.defaultTestLoader.loadTestsFromName(name)
        result = unittest.TextTestRunner(
            verbosity=0, stream=open("/dev/null", "w")
        ).run(suite)
        if not result.wasSuccessful():
            print(f"FAILED at iter {i}", flush=True)
            sys.exit(1)
        print(f"iter {i} ok", flush=True)
    print("LOOP-OK", flush=True)
    """
)


class SqliteConcurrencyTests(unittest.TestCase):
    def test_concurrent_open_write_close_storm_does_not_deadlock(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, "-c", WORKER, str(PROJECT_ROOT), tmp],
                capture_output=True,
                text=True,
                timeout=90,
            )
        detail = f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        self.assertEqual(result.returncode, 0, msg=detail)
        self.assertIn("STORM-OK", result.stdout, msg=detail)

    def test_daily_job_round_loop_survives_repeated_runs(self):
        """真实触发面：record_segment 并发 + 心跳线程 + 逐窗口进度写入的
        open/close 风暴。历史上会在几轮内把线程卡死在 unix VFS 互斥量上。"""
        try:
            result = subprocess.run(
                [sys.executable, "-c", LOOP_WORKER, str(PROJECT_ROOT)],
                capture_output=True,
                text=True,
                timeout=120,
            )
        except subprocess.TimeoutExpired as error:
            self.fail(
                "并发轮次循环疑似死锁超时；"
                f"stdout:\n{error.stdout}\nstderr:\n{error.stderr}"
            )
        detail = f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        self.assertEqual(result.returncode, 0, msg=detail)
        self.assertIn("LOOP-OK", result.stdout, msg=detail)


if __name__ == "__main__":
    unittest.main()
