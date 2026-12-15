"""Summaries of stored CEISA responses, matching ui/src/ceisaResponse.js."""

import json


def parse(response):
    if response is None or isinstance(response, (dict, list)):
        return response
    if not isinstance(response, str):
        return None
    try:
        return json.loads(response)
    except ValueError:
        # Some histories are stored as comma-separated JSON objects without brackets.
        if response.strip().startswith("{"):
            try:
                return json.loads(f"[{response}]")
            except ValueError:
                return None
        return None


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _entries(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return payload["data"] if isinstance(payload.get("data"), list) else [payload]
    return []


def steps(response):
    """CEISA status history entries with a numeric code, sorted by code then time."""
    found = []
    for entry in _entries(parse(response)):
        if not isinstance(entry, dict):
            continue
        raw = entry.get("kode")
        if isinstance(raw, bool):
            continue
        if isinstance(raw, int):
            code = raw
        elif isinstance(raw, str) and raw.strip().isdigit():
            code = int(raw)
        else:
            continue
        label, name = _text(entry.get("label")), _text(entry.get("nama"))
        if code >= 0 and (label or name):
            found.append({"code": code, "label": label, "name": name, "time": _text(entry.get("waktu"))})
    return sorted(found, key=lambda step: (step["code"], step["time"]))


def _events(response):
    """History entries without a step code, e.g. a FAILED upload attempt with a message."""
    found = []
    for entry in _entries(parse(response)):
        if isinstance(entry, dict) and "kode" not in entry and _text(entry.get("label")):
            found.append({"label": _text(entry.get("label")), "message": _text(entry.get("message")),
                          "time": _text(entry.get("waktu"))})
    return sorted(found, key=lambda event: event["time"])


def latest(response):
    """(summary, timestamp) for the newest CEISA response; timestamp is None when unknown."""
    history = steps(response)
    if history:
        step = history[-1]
        return f"{step['code']} · {step['name'] or step['label']}", step["time"] or None
    events = _events(response)
    if events:
        event = events[-1]
        summary = f"{event['label']} · {event['message']}" if event["message"] else event["label"]
        return summary, event["time"] or None
    payload = parse(response)
    if isinstance(payload, dict):
        message, timestamp = _text(payload.get("message")), _text(payload.get("timestamp"))
        if message:
            return message, timestamp or None
        return (response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)), timestamp or None
    if response is None:
        return None, None
    return (response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)), None
