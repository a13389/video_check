"""自定义行为的输入校验、默认模板和历史快照。"""

import json
import math
import uuid
from typing import Any


BEHAVIOR_KINDS = {"continuous", "instant", "open_catchall"}
TEMPLATE_NAMESPACE = uuid.UUID("7b4db29c-1662-4f3f-a6b3-4d0b2c2929a7")
DEFAULT_TEMPLATES = (
    {
        "template_key": "homework",
        "name": "写作业",
        "kind": "continuous",
        "evidence_prompt": "人物在书桌前持续书写、阅读学习材料或完成书面作业。",
        "exclusions": "仅坐着、短暂看向书桌或正常使用电脑娱乐不算。",
        "default_selected": True,
        "display_label": "在桌子前看书/写作业",
        "sampling_policy": {"segment_seconds": 15, "fps": 1, "max_segment_seconds": 600},
    },
    {
        "template_key": "eating",
        "name": "吃饭",
        "kind": "continuous",
        "evidence_prompt": "人物正在用餐，能看到进食动作或持续使用餐具。",
        "exclusions": "仅坐在餐桌旁、端着杯子或路过餐桌不算。",
        "default_selected": True,
        "display_label": "在吃饭",
        "sampling_policy": {"segment_seconds": 15, "fps": 1, "max_segment_seconds": 300},
    },
    {
        "template_key": "watching_tv",
        "name": "看电视",
        "kind": "continuous",
        "evidence_prompt": "人物面向开启的电视并持续观看节目。",
        "exclusions": "仅经过电视、电视无人观看或人物看手机不算。",
        "default_selected": True,
        "display_label": "在看电视",
        "sampling_policy": {"segment_seconds": 15, "fps": 1, "max_segment_seconds": 600},
    },
    {
        "template_key": "delivery",
        "name": "疑似物品送达",
        "kind": "instant",
        "evidence_prompt": "有人在门口递送、放下包裹或物品，随后出现新放置的物品。",
        "exclusions": "家人手持普通物品回家、门口原有包裹或无法判断来源不算确认送达。",
        "default_selected": False,
    },
)

DEFAULT_VALUES = {
    "continuous": {"merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120},
    "instant": {"merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120},
    "open_catchall": {"merge_gap_seconds": 30, "pair_window_seconds": 60, "group_gap_seconds": 120},
}

# 全天活动摘要的内置行为模板。写作业/看电视/吃饭 复用 DEFAULT_TEMPLATES
# 的同名定义（不在此重复定义），这里只保留全天专属行为；template_key 加
# daily_ 前缀，与 DEFAULT_TEMPLATES 的既有键（watching_tv/eating/delivery）区分。
DAILY_TEMPLATES = (
    {
        "template_key": "daily_sleeping",
        "name": "睡觉",
        "kind": "continuous",
        "evidence_prompt": "人物躺在床上或沙发上闭眼静止，处于睡眠或休息状态。",
        "exclusions": "仅躺下玩手机或短暂停留不算。",
        "sampling_policy": {"segment_seconds": 15, "fps": 0.5, "max_segment_seconds": 600},
        "display_label": "在睡觉",
        "merge_gap_seconds": 300,
        "default_selected": False,
    },
    {
        "template_key": "daily_delivery",
        "name": "取外卖",
        "kind": "instant",
        "evidence_prompt": "有人在门口从他人手中接过外卖或包裹，或拿起门口新送达的物品。",
        "exclusions": "家人手持普通物品回家、门口原有包裹或无法判断来源不算。",
        "sampling_policy": {"segment_seconds": 5, "fps": 1, "max_segment_seconds": 5},
        "display_label": "取外卖",
        "default_selected": False,
    },
    {
        "template_key": "daily_phone_call",
        "name": "打电话",
        "kind": "instant",
        "evidence_prompt": "人物把手机贴在耳边通话，或使用免提进行语音通话。",
        "exclusions": "仅看手机、戴耳机听音乐不算。",
        "sampling_policy": {"segment_seconds": 5, "fps": 1, "max_segment_seconds": 5},
        "display_label": "在打电话",
        "default_selected": False,
    },
    {
        "template_key": "daily_open_catchall",
        "name": "其他",
        "kind": "open_catchall",
        "evidence_prompt": "如果以上行为都不符合，请用 1–2 句话描述画面中正在发生的主要活动，并给出置信度。不要重复上面已有的行为名称。",
        "exclusions": "",
        "sampling_policy": {"segment_seconds": 15, "fps": 1, "max_segment_seconds": 300},
        "display_label": "其他",
        "merge_gap_seconds": 300,
        "default_selected": False,
    },
)

# 全天摘要使用的行为定义顺序：先复用家庭时间线的共享行为，再追加全天专属模板。
DAILY_BEHAVIOR_TEMPLATE_KEYS = (
    "homework",
    "watching_tv",
    "eating",
    "daily_sleeping",
    "daily_delivery",
    "daily_phone_call",
    "daily_open_catchall",
)

# 历史版本曾为全天摘要复制出的重复模板；这些行会被迁移停用并从列表隐藏。
RETIRED_TEMPLATE_KEYS = ("daily_reading", "daily_watching_tv", "daily_eating")


class BehaviorInputError(ValueError):
    """行为输入不符合产品约束。"""


def template_id(template_key: str) -> str:
    return str(uuid.uuid5(TEMPLATE_NAMESPACE, template_key))


def validate_behavior_input(payload: dict[str, Any]) -> dict[str, Any]:
    """返回只含允许字段的规范化输入，不修改调用方字典。"""
    if not isinstance(payload, dict):
        raise BehaviorInputError("行为配置必须是对象")
    name = payload.get("name")
    evidence = payload.get("evidence_prompt")
    kind = payload.get("kind")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 50:
        raise BehaviorInputError("行为名称需为 1～50 个字符")
    if not isinstance(evidence, str) or not 1 <= len(evidence.strip()) <= 1000:
        raise BehaviorInputError("判断依据需为 1～1000 个字符")
    if kind not in BEHAVIOR_KINDS:
        raise BehaviorInputError("行为类型必须是 continuous、instant 或 open_catchall")

    exclusions = payload.get("exclusions", "")
    if not isinstance(exclusions, str) or len(exclusions.strip()) > 1000:
        raise BehaviorInputError("排除情况最多 1000 个字符")

    display_label = payload.get("display_label")
    if display_label is None:
        display_label = name.strip()
    elif not isinstance(display_label, str) or len(display_label.strip()) > 100:
        raise BehaviorInputError("display_label 必须是不超过 100 个字符的文本")
    else:
        display_label = display_label.strip() or name.strip()

    policy = payload.get("sampling_policy", {})
    if not isinstance(policy, dict):
        raise BehaviorInputError("sampling_policy 必须是对象")
    normalized_policy = {}
    for field in ("segment_seconds", "fps", "max_segment_seconds"):
        if field not in policy:
            continue
        value = policy[field]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise BehaviorInputError(f"sampling_policy.{field} 必须是有限数值")
        value = float(value)
        if not math.isfinite(value) or value <= 0:
            raise BehaviorInputError(f"sampling_policy.{field} 必须大于 0")
        normalized_policy[field] = value
    if (
        "max_segment_seconds" in normalized_policy
        and "segment_seconds" in normalized_policy
        and normalized_policy["max_segment_seconds"] < normalized_policy["segment_seconds"]
    ):
        raise BehaviorInputError(
            "sampling_policy.max_segment_seconds 不能小于 segment_seconds"
        )

    result = {
        "name": name.strip(),
        "kind": kind,
        "evidence_prompt": evidence.strip(),
        "exclusions": exclusions.strip(),
        "display_label": display_label,
        "sampling_policy": normalized_policy,
    }
    for field in ("enabled", "include_daily_summary"):
        value = payload.get(field, True)
        if type(value) is not bool:
            raise BehaviorInputError(f"{field} 必须是布尔值")
        result[field] = value

    limits = {
        "merge_gap_seconds": (0, 300),
        "pair_window_seconds": (1, 600),
        "group_gap_seconds": (1, 1800),
    }
    for field, (minimum, maximum) in limits.items():
        value = payload.get(field, DEFAULT_VALUES[kind][field])
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise BehaviorInputError(f"{field} 必须是有限数值")
        value = float(value)
        if not math.isfinite(value) or not minimum <= value <= maximum:
            raise BehaviorInputError(f"{field} 必须在 {minimum}～{maximum} 秒之间")
        result[field] = value
    return result


def behavior_snapshot(row: dict[str, Any]) -> dict[str, Any]:
    """快照只包含检测和展示需要的稳定字段。"""
    fields = (
        "id", "version", "name", "kind", "evidence_prompt", "exclusions",
        "enabled", "include_daily_summary", "merge_gap_seconds",
        "pair_window_seconds", "group_gap_seconds", "template_key",
        "default_selected", "validation_status", "created_at", "updated_at",
        "display_label",
    )
    snapshot = {field: row[field] for field in fields}
    policy = row.get("sampling_policy")
    if policy is None:
        raw = row.get("sampling_policy_json", "{}")
        policy = json.loads(raw) if isinstance(raw, str) and raw else {}
    snapshot["sampling_policy"] = dict(policy) if policy else {}
    return snapshot
