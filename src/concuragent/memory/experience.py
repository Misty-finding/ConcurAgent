"""只记已验证的离线构建配方和二进制摘要，不复用业务判定。"""

import json
import re
from dataclasses import dataclass
from pathlib import Path

from concuragent.storage.artifacts import digest, publish


@dataclass(frozen=True)
class ProfileMemory:
    root: Path

    def restore(self, key: str, target: Path) -> str | None:
        manifest = self.root / (key + ".json")
        if not manifest.is_file() or manifest.is_symlink():
            return None
        try:
            meta = json.loads(manifest.read_bytes())
            sha = meta["sha"]
            if meta["key"] != key or not re.fullmatch("[0-9a-f]{64}", sha):
                return None
            blob = self.root / (sha + ".jar")
            if blob.is_symlink() or blob.stat().st_size > 256 * 1024**2:
                return None
            data = blob.read_bytes()
        except (ValueError, TypeError, KeyError, OSError):
            return None
        if digest(data) != sha:
            return None
        publish(target, data)
        return str(sha)

    def remember(self, key: str, jar: Path, image: str, module: str) -> str:
        raw = jar.read_bytes()
        sha = digest(raw)
        publish(self.root / (sha + ".jar"), raw)
        meta = dict(key=key, sha=sha, image=image, module=module, network="none")
        publish(self.root / (key + ".json"), json.dumps(meta, sort_keys=True).encode())
        return sha
