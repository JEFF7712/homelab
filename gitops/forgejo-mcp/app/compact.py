"""Drop the repeated metadata from Forgejo API objects.

Every pull request embeds its full repository twice and every author is a
twenty-field object. Agents pay for all of it in context.
"""

import json
from typing import Any

# File content and diffs keep their text. Only the JSON wrapper around it goes.
VERBATIM = {"get_file_content", "get_pull_request_diff"}
BODY = 500
DROP = {
    "_links",
    "allow_maintainer_edit",
    "is_locked",
    "original_author",
    "original_author_id",
    "repository",
    "url",
}


def slim(value: Any) -> Any:
    if isinstance(value, list):
        return [slim(item) for item in value]
    if not isinstance(value, dict):
        return value
    if "login" in value:
        return value["login"]
    if "ref" in value and "sha" in value and "repo" in value:
        return {"ref": value["ref"], "sha": value["sha"]}
    is_file = "path" in value or "filename" in value
    result = {}
    for key, item in value.items():
        if key in DROP or (key.endswith("_url") and (key != "html_url" or is_file)):
            continue
        if key == "labels" and isinstance(item, list):
            item = [x.get("name") if isinstance(x, dict) else x for x in item]
        elif key == "milestone" and isinstance(item, dict):
            item = item.get("title")
        elif key == "commit" and isinstance(item, dict) and "message" in item:
            item = {
                "id": item.get("id"),
                "sha": item.get("sha"),
                "message": str(item["message"]).partition("\n")[0],
                "timestamp": item.get("timestamp"),
            }
        item = slim(item)
        if item is not None and item != "" and item != [] and item != {}:
            result[key] = item
    return result


def compact(tool: str, result: dict) -> dict:
    """Shrink a tool result in place. Anything unexpected passes unchanged."""
    if result.get("isError"):
        return result
    for block in result.get("content", []):
        if block.get("type") != "text":
            continue
        try:
            data = json.loads(block["text"])
        except ValueError:
            continue
        if not isinstance(data, dict | list):
            continue
        if isinstance(data, dict) and set(data) == {"Result"}:
            data = data["Result"]
            if isinstance(data, str):
                block["text"] = data
                continue
        if tool in VERBATIM:
            continue
        data = slim(data)
        if tool in {"list_repo_pull_requests", "list_repo_issues"}:
            for item in data if isinstance(data, list) else []:
                if isinstance(item, dict) and len(item.get("body", "")) > BODY:
                    item["body"] = item["body"][:BODY] + " [cut, get it by index]"
        block["text"] = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return result
