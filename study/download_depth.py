"""Optional raw data verification. Cache files named in the research manifest."""

import hashlib
import json
import shutil
import sys
from pathlib import Path
from time import sleep
from urllib.request import urlopen


def fetch(cache, name, url, sha=None):
    dest = cache / name
    if dest.exists():
        if sha and digest(dest) != sha:
            raise ValueError(f"{dest}: unexpected content")
        return
    for attempt in range(4):
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        try:
            with urlopen(url, timeout=180) as r, tmp.open("wb") as f:
                shutil.copyfileobj(r, f)
            if sha and digest(tmp) != sha:
                raise ValueError(f"{name}: file changed; check archive generation")
            tmp.replace(dest)
            return
        except OSError:
            if attempt == 3:
                raise
            sleep(30)
        finally:
            tmp.unlink(missing_ok=True)


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


if __name__ == "__main__":
    cache = Path(sys.argv[1])
    cache.mkdir(exist_ok=True, parents=True)
    sources = json.loads(Path(__file__).with_name("depth-sources.json").read_text())
    for name, record in sources.items():
        hour = name[:13]
        prefix = f"https://dl.pendulumflow.com/v3.1/{hour[:10]}/{hour[11:]}/"
        manifest = hour + ".manifest.json"
        if Path(name).name != name or record["url"] != prefix + name:
            raise ValueError(name)
        fetch(cache, manifest, prefix + manifest)
        if json.loads((cache / manifest).read_text())["generation"] != record["generation"]:
            raise ValueError(f"{hour} has a different generation")
        fetch(cache, name, record["url"], record["sha256"])
