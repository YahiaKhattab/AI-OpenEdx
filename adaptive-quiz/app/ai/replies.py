"""Getting usable text out of what a model sends back."""


def strip_markdown_fences(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        parts = raw.split("```")
        if len(parts) >= 2:
            raw = parts[1]
            if raw.startswith("json"):
                raw = raw[4:]
    return raw.strip()


def looks_like_jsonish_text(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return False
    lowered = value.lower()
    return (
        value.startswith("{") or
        value.startswith("[") or
        '"steps"' in lowered or
        '"title"' in lowered or
        '"intro"' in lowered or
        "```json" in lowered
    )


def extract_json_object_text(raw: str) -> str | None:
    value = strip_markdown_fences(str(raw or "")).strip()
    if not value:
        return None
    if value.startswith("{") and value.endswith("}"):
        return value

    start = value.find("{")
    if start == -1:
        return None

    depth = 0
    in_string = False
    escape = False
    for index in range(start, len(value)):
        char = value[index]
        if escape:
            escape = False
            continue
        if char == "\\":
            escape = True
            continue
        if char == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return value[start:index + 1]
    return None
