"""FastAPI ASGI 入口：uvicorn app:app --reload。"""

from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().with_name(".env"))

from video_checker.api import app  # noqa: E402

__all__ = ["app"]
