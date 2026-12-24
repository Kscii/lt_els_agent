"""v1.2 宿主参考实现。只做决策，不访问模型、ELS 或持久化数据。"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from typing import Literal


@dataclass(frozen=True)
class Plan:
    action: Literal["continue", "compact", "too_large"]
    reason: str
    threshold_tokens: int
    notify: bool


def _ratio(value):
    ratio = Decimal(str(value))
    if not ratio.is_finite() or not 0 < ratio <= 1:
        raise ValueError("比例应在 (0, 1] 范围内")
    return ratio


def _positive(value):
    if type(value) is not int or value < 1:
        raise ValueError("此配置必须是正整数")
    return value


def decide(
    config: Mapping,
    *,
    window: int,
    max_input: int,
    input_tokens: int,
    output_reserve: int,
    history_tokens: int,
    can_compact: bool,
    recent_first_call_ms: Sequence[int] = (),
    attempted: bool = False,
) -> Plan:
    """config 传 YAML 的 context 节，window 和 max_input 传已核实的服务值。
    输入按实际聊天模板计量。样本按时间先后给出，排除本次未完成的轮次。
    can_compact 表示有可移出的完整旧轮次。attempted 防止同轮重复整理。
    """
    w = _positive(window)
    limit = min(_positive(max_input), w - _positive(output_reserve))
    if limit < 1:
        raise ValueError("预留输出超过窗口容量")
    if (
        type(input_tokens) is not int
        or type(history_tokens) is not int
        or not 0 <= history_tokens <= input_tokens
    ):
        raise ValueError("输入或历史计量无效")
    threshold = w * _ratio(config["compress_ratio"])
    trigger = int(threshold.to_integral_value(rounding=ROUND_CEILING))
    notify = input_tokens >= trigger * _ratio(config["notify_fraction"])
    delay = config["latency"]
    if type(delay["enabled"]) is not bool:
        raise ValueError("延迟开关必须是布尔值")
    n = _positive(delay["consecutive"])
    slow_ms = _positive(delay["slow_ms"])
    minimum = _positive(delay["min_history_tokens"])
    possible = can_compact and not attempted and history_tokens > 0
    if input_tokens > limit:
        return Plan("compact" if possible else "too_large", "hard_limit", trigger, True)
    if possible and input_tokens >= trigger:
        return Plan("compact", "ratio", trigger, notify)
    if possible and delay["enabled"] and history_tokens >= minimum:
        samples = recent_first_call_ms[-n:]
        if len(samples) == n and all(type(ms) is int and ms >= slow_ms for ms in samples):
            return Plan("compact", "latency", trigger, notify)
    return Plan("continue", "within_limit", trigger, notify)


def check_summary(
    config: Mapping,
    text: str,
    *,
    finish_reason: str,
    previous: str = "",
    added_turns: bool = True,
) -> str:
    """接收后仍需由宿主核验覆盖位置、权限和重新组装后的输入容量。"""
    cleaned = text.strip()
    if finish_reason != "stop" or not cleaned:
        raise ValueError("生成未完整结束或摘要为空")
    if len(cleaned) > _positive(config["summary_max_chars"]):
        raise ValueError("摘要过长，不允许直接截断")
    if added_turns and cleaned == previous.strip():
        raise ValueError("摘要未更新，保留原文和上一个有效位置")
    return cleaned


def next_samples(
    config: Mapping,
    previous: Sequence[int],
    *,
    first_call_ms: int | None,
    successful: bool,
    compacted: bool = False,
    new_deployment: bool = False,
) -> list[int]:
    """供 ELS 在提交终态时参考。返回本次更新后的连续样本。"""
    delay = config["latency"]
    if (
        delay["enabled"] is not True
        or not successful
        or compacted
        or type(first_call_ms) is not int
        or first_call_ms < 0
    ):
        return []
    samples = [] if new_deployment else list(previous)
    samples.append(first_call_ms)
    return samples[-_positive(delay["consecutive"]) :]
