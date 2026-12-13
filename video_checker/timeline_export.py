"""时间线 JSON、CSV 和含截图 ZIP 导出。"""

import copy
import csv
import io
import json
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from .timeline_service import get_session


CSV_FIELDS = [
    "record_type", "session_id", "event_id", "behavior_id", "behavior_name",
    "start_at", "end_at", "coverage_seconds", "effective_seconds", "confidence",
    "evidence_summary", "has_unknown_gap", "evidence_status", "error_type",
    "error_detail", "screenshot_paths",
]


def _sanitize_export_value(value: Any, sensitive_paths: list[str]) -> Any:
    if isinstance(value, dict):
        return {key: _sanitize_export_value(item, sensitive_paths) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_export_value(item, sensitive_paths) for item in value]
    if isinstance(value, str):
        for sensitive_path in sensitive_paths:
            value = value.replace(sensitive_path, "[服务端路径已移除]")
        return value
    return value


def _report(session_id: str) -> dict[str, Any]:
    report = copy.deepcopy(get_session(session_id))
    # storage_path 是相对文件名；主动移除任何不属于公共导出契约的服务端字段。
    for evidence in report["evidence"]:
        evidence.pop("storage_path", None)
    from .evidence_store import EVIDENCE_ROOT
    sensitive_paths = {
        str(EVIDENCE_ROOT), str(Path(EVIDENCE_ROOT).resolve()),
        tempfile.gettempdir(), str(Path(tempfile.gettempdir()).resolve()),
    }
    return _sanitize_export_value(
        report, sorted(sensitive_paths, key=len, reverse=True)
    )


def _spreadsheet_safe(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _csv_text(report: dict[str, Any]) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()

    def write(row: dict[str, Any]) -> None:
        writer.writerow({key: _spreadsheet_safe(value) for key, value in row.items()})
    behavior_names = {item["id"]: item["name"] for item in report["behaviors"]}
    evidence_by_event: dict[str, list[str]] = {}
    for evidence in report["evidence"]:
        if evidence.get("event_id"):
            evidence_by_event.setdefault(evidence["event_id"], []).append(
                f"evidence/{evidence['id']}.jpg"
            )
    for event in report["events"]:
        write({
            **event,
            "behavior_name": behavior_names.get(event["behavior_id"], ""),
            "confidence": json.dumps(event["confidence_summary"], ensure_ascii=False),
            "screenshot_paths": ";".join(evidence_by_event.get(event["event_id"], [])),
        })
    for unknown in report["unknown_intervals"]:
        write({
            **unknown,
            "record_type": "unknown", "session_id": report["id"], "event_id": "",
            "behavior_name": behavior_names.get(unknown["behavior_id"], ""),
            "coverage_seconds": unknown["end_offset"] - unknown["start_offset"],
            "effective_seconds": 0, "confidence": "error", "evidence_summary": "",
            "has_unknown_gap": True, "evidence_status": "none", "screenshot_paths": "",
        })
    return "﻿" + output.getvalue()


def export_session(session_id: str, format: str) -> Path:
    """在独立临时目录生成导出文件，调用方负责响应后删除。"""
    if format not in {"json", "csv", "zip"}:
        raise ValueError("导出格式必须是 json、csv 或 zip")
    report = _report(session_id)
    directory = Path(tempfile.mkdtemp(prefix="video-check-export-"))
    path = directory / f"timeline.{format}"
    if format == "json":
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    elif format == "csv":
        path.write_text(_csv_text(report), encoding="utf-8")
    else:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("report.json", json.dumps(report, ensure_ascii=False, indent=2))
            archive.writestr("events.csv", _csv_text(report))
            manifest = [
                {"id": item["id"], "event_id": item["event_id"], "path": f"evidence/{item['id']}.jpg"}
                for item in report["evidence"]
            ]
            archive.writestr(
                "evidence/manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2)
            )
            from .evidence_store import open_evidence
            for item in manifest:
                archive.write(open_evidence(item["id"]), item["path"])
    return path
