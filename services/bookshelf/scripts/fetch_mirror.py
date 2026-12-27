"""Fill a directory from a Forgejo generic package and verify every file
against its manifest: fetch_mirror.py FORGEJO MANIFEST DIRECTORY LABEL."""

import hashlib
import json
import os
import sys
import urllib.request

forgejo, manifest_path, directory, label = sys.argv[1:5]
with open(manifest_path) as handle:
    manifest = json.load(handle)
package = manifest["package"]
version = manifest["version"]
owner, name = package.split("/", 1)
for filename, item in sorted(manifest["files"].items()):
    target = os.path.join(directory, filename)
    if os.path.exists(target):
        with open(target, "rb") as handle:
            data = handle.read()
    else:
        url = f"{forgejo}/api/packages/{owner}/generic/{name}/{version}/{filename}"
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": f"token {os.environ['FORGEJO_SOURCE_READ_TOKEN']}"
            },
        )
        with urllib.request.urlopen(request, timeout=300) as response:
            data = response.read()
        with open(target, "wb") as handle:
            handle.write(data)
    actual = hashlib.sha256(data).hexdigest()
    if actual != item["sha256"]:
        raise SystemExit(f"hash mismatch for {filename}")
print(f"{label} ready: {len(manifest['files'])} files")
