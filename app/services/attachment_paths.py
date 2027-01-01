"""Parse stored names without reading files or importing transport code."""
import json
import re


def parse_attachment_paths(value: str | None) -> list[str]:
    if not value:
        return []
    text = value.strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = re.split(r"[\r\n;]+", text)
    if isinstance(parsed, str):
        parsed = [parsed]
    if not isinstance(parsed, list):
        return []
    paths: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        path = str(item).strip().strip('"').strip("'")
        if not path or path in seen:
            continue
        seen.add(path)
        paths.append(path)
    return paths
