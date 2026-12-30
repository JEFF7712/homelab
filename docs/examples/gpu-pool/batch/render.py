"""Submit exported API-format workflows to one private, local ComfyUI process."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def request(path: str, payload: dict | None = None) -> dict:
    body = json.dumps(payload).encode() if payload is not None else None
    message = Request(
        "http://127.0.0.1:8188/" + path,
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(message, timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        raise RuntimeError(error.read(1024).decode(errors="replace")) from error


def main() -> None:
    output = Path(os.environ["JOB_DIR"])
    source = Path(__file__).parent
    workflows = sorted(source.glob("*.json"))
    if not workflows:
        raise ValueError("add at least one API-format workflow to batch/")
    server = subprocess.Popen(
        [
            sys.executable,
            "main.py",
            "--listen",
            "127.0.0.1",
            "--port",
            "8188",
            "--output-directory",
            str(output),
            "--input-directory",
            str(source),
            "--user-directory",
            "/tmp/user",
            "--temp-directory",
            "/tmp/temp",
            "--disable-auto-launch",
        ],
        cwd="/opt/ComfyUI",
    )
    try:
        for _ in range(120):
            if server.poll() is not None:
                raise RuntimeError("ComfyUI stopped during startup")
            try:
                request("system_stats")
                break
            except OSError:
                time.sleep(1)
        else:
            raise TimeoutError("ComfyUI did not start")
        for workflow in workflows:
            graph = json.loads(workflow.read_text())
            if not any(
                isinstance(n, dict) and n.get("class_type") == "SaveImage"
                for n in graph.values()
            ):
                raise ValueError(
                    f"{workflow.name} needs an API export containing SaveImage"
                )
            marker = output / (workflow.stem + ".done")
            if marker.exists():
                continue
            print("Running", workflow.name, flush=True)
            job = request("prompt", {"prompt": graph})["prompt_id"]
            while server.poll() is None:
                result = request("history/" + job).get(job)
                if result:
                    if result["status"]["status_str"] != "success":
                        raise RuntimeError(f"workflow failed: {workflow.name}")
                    images = [
                        image["filename"]
                        for node in result["outputs"].values()
                        for image in node.get("images", [])
                        if image["type"] == "output"
                    ]
                    if not images:
                        raise RuntimeError(f"no images saved for {workflow.name}")
                    temp = marker.with_suffix(".tmp")
                    temp.write_text(json.dumps(images))
                    temp.replace(marker)
                    break
                time.sleep(1)
            else:
                raise RuntimeError("ComfyUI stopped before completing the workflow")
    finally:
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


if __name__ == "__main__":
    main()
