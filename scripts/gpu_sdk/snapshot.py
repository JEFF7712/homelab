"""Copy explicitly selected files into a job bundle, never whole checkouts."""

from __future__ import annotations

import ast
import inspect
import re
import stat
import subprocess
import textwrap
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from typing import Any

MAX_BYTES = 32 * 1024**2
BLOCKED = {
    ".git",
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".netrc",
    ".npmrc",
    "secrets",
    "credentials",
    "credentials.json",
    "id_rsa",
    "id_ed25519",
}


def checked(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not path.parts
        or path.is_absolute()
        or ".." in path.parts
        or str(path) != value
        or any(
            part.lower() in BLOCKED
            or part.lower().startswith(".env")
            or part.lower().endswith((".pem", ".key", ".p12", ".pfx"))
            for part in path.parts
        )
    ):
        raise ValueError(f"unsafe project path: {value}")
    return value


def copy_project(
    root: Path, output: Path, files: Iterable[str], revision: str | None
) -> str | None:
    names = sorted({checked(name) for name in files})
    if not 1 <= len(names) <= 500:
        raise ValueError("select 1–500 project files")

    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", "--no-lazy-fetch", "--literal-pathspecs", *args],
            cwd=root,
            check=True,
            stdout=subprocess.PIPE,
            timeout=30,
        ).stdout

    commit = (
        git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}")
        .decode()
        .strip()
        if revision
        else None
    )
    remaining = MAX_BYTES
    for name in names:
        if commit:
            meta = git("ls-tree", "-z", commit, "--", name).partition(b"\t")[0].split()
            if len(meta) != 3 or meta[0] not in (b"100644", b"100755"):
                raise ValueError(f"select a regular committed file: {name}")
            blob = meta[2].decode()
            if int(git("cat-file", "-s", blob)) > remaining:
                raise ValueError("source bundle exceeds 32 MiB")
            data = git("cat-file", "blob", blob)
        else:
            src = root
            for part in PurePosixPath(name).parts:
                src = src / part
                if src.is_symlink():
                    raise ValueError(f"cannot upload links: {name}")
            if not stat.S_ISREG(src.stat().st_mode):
                raise ValueError(f"select a regular file: {name}")
            with src.open("rb") as file:
                data = file.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise ValueError("source bundle exceeds 32 MiB")
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return commit


def pins(requirements: Iterable[str]) -> list[str]:
    result = list(requirements)
    if len(result) > 100 or any(
        not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}==[a-zA-Z0-9][a-zA-Z0-9_.+!-]{0,100}",
            item,
        )
        for item in result
    ):
        raise ValueError("provide pinned requirements like numpy==2.2.4")
    return result


def source(function: Callable[..., Any]) -> str:
    if function.__closure__ or inspect.iscoroutinefunction(function):
        raise ValueError("use a synchronous function with no captured variables")
    module = ast.parse(textwrap.dedent(inspect.getsource(function)))
    node = module.body[0]
    if not isinstance(node, ast.FunctionDef) or len(module.body) != 1:
        raise ValueError("use a named Python function defined in a source file")
    node.decorator_list = []
    return "from __future__ import annotations\n" + ast.unparse(node) + "\n"


# This bootstrap is executed by Python in the remote container only.
BOOTSTRAP = r"""
import importlib.metadata
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

bundle=Path(__file__).resolve().parent
config=json.loads((bundle/"request.json").read_text())
output=Path(os.environ["JOB_DIR"])
def save(name,value):
    data=json.dumps(value,allow_nan=False).encode()
    if len(data)>1048576:
        raise ValueError("SDK JSON exceeds 1 MiB; write large outputs under JOB_DIR")
    tmp=output/(name+".tmp")
    tmp.write_bytes(data)
    tmp.replace(output/name)

packages={}
if config["requirements"]:
    target=tempfile.mkdtemp()
    subprocess.run([sys.executable,"-m","pip","install","--no-input","--disable-pip-version-check","--no-cache-dir","--only-binary=:all:","--target",target,*config["requirements"]],check=True)
    sys.path.insert(0,target)
    packages={d.metadata["Name"]:d.version for d in importlib.metadata.distributions(path=[target])}
save("sdk-run.json",{"installed":packages,"revision":config["revision"],"source_sha256":config["source_sha256"]})
root=bundle/"project"
entry=root/config["entry"]
os.chdir(root)
sys.path[:0]=[str(entry.parent),str(root)]
sys.argv=[str(entry),*config["argv"]]
if config["function"]:
    fn=runpy.run_path(str(entry))[config["function"]]
    save("result.json",fn(*config["args"],**config["kwargs"]))
else:
    runpy.run_path(str(entry),run_name="__main__")
"""
