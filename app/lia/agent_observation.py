"""Retain only structured observations from official CLI output."""
from __future__ import annotations

import json


def _number(mapping, key):
    value = mapping.get(key)
    return value if type(value) is int and value >= 0 else None


def normalize_usage(value, agent):
    if not isinstance(value, dict):
        return None
    sent, output = _number(value, "input_tokens"), _number(value, "output_tokens")
    read_key = "cached_input_tokens" if agent == "codex" else "cache_read_input_tokens"
    cache_read, cache_write = _number(value, read_key), _number(value, "cache_creation_input_tokens")
    if sent is None or output is None or (agent == "codex" and cache_read is not None and cache_read > sent):
        return None
    if agent == "codex" and cache_read is None:
        return None  # No exact fresh-token count without the cached part of Codex input.
    return {"fresh_input_tokens": sent - (cache_read or 0) if agent == "codex" else sent,
            "cache_read_tokens": cache_read, "cache_write_tokens": cache_write, "output_tokens": output,
            "reasoning_output_tokens": _number(value, "reasoning_output_tokens")}


def _events(text):
    for line in text.splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


TOOL_TYPES = {"command_execution", "mcp_tool_call", "web_search"}


def observe(agent, stdout, tail, *, truncated, native=False, elapsed_ms=None):
    base = {"elapsed_ms": elapsed_ms, "source": "native_console" if native else "cli_stream",
            "phase": "native_console" if native else "unknown", "turns_started": None,
            "turns_completed": None, "tool_calls_observed": None, "usage": None, "counted_tokens": None,
            "tokens_complete": False, "context_window_used_tokens": None, "context_window_limit_tokens": None,
            "provider_api_duration_ms": None, "tool_duration_ms": None, "idle_duration_ms": None}
    if native:
        return base
    # The head is authoritative when complete. The tail may overlap the head after
    # truncation, so use only the tail for partial usage and record its incompleteness.
    events = list(_events(tail if truncated else stdout))
    if not events:
        return base
    if agent == "claude":
        final = next((event for event in reversed(events) if event.get("type") == "result"), {})
        usage = normalize_usage(final.get("usage"), agent)
        reported = _number(final, "num_turns")
        return _complete({**base, "turns_completed": reported, "phase": "report_received" if final else "unknown",
                          "provider_api_duration_ms": _number(final, "duration_api_ms")}, [usage], truncated)
    started, completed = 0, 0
    tools, in_flight, reports = set(), set(), []
    phase = "unknown"
    for event in events:
        kind = event.get("type")
        item = event.get("item")
        if kind == "turn.started":
            started += 1
            phase = "turn_active"
        elif kind == "turn.completed":
            completed += 1
            reports.append(normalize_usage(event.get("usage"), agent))
            phase = "report_received"
        elif kind == "turn.failed":
            phase = "turn_failed"
        elif kind in ("item.started", "item.completed") and isinstance(item, dict):
            name, ident = item.get("type"), item.get("id")
            if name in TOOL_TYPES and isinstance(ident, str):
                tools.add(ident)
                if kind == "item.started":
                    in_flight.add(ident)
                else:
                    in_flight.discard(ident)
                phase = "tool_active" if in_flight else "turn_active"
    return _complete({**base, "phase": phase, "turns_started": started, "turns_completed": completed,
                      "tool_calls_observed": len(tools)}, reports, truncated or completed < started)


def _complete(result, reports, incomplete):
    valid = [usage for usage in reports if usage is not None]
    if not valid:
        return result
    usage = {key: sum(entry[key] or 0 for entry in valid) if any(entry[key] is not None for entry in valid) else None
             for key in valid[0]}
    counted = usage["fresh_input_tokens"] + (usage["cache_write_tokens"] or 0) + usage["output_tokens"]
    return {**result, "usage": usage, "counted_tokens": counted,
            "tokens_complete": not incomplete and len(valid) == len(reports)}
