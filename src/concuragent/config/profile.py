"""只加载用户显式选择的可信 Responses 配置。"""

import json
import os
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from concuragent.contracts.run import RunError


def profile(path: Path | None) -> tuple[str, str]:
    """兼容旧项目 models.default；不加载仓库 .env。"""
    if not path:
        return (
            os.environ.get("CONCURAGENT_BASE_URL", "https://api.openai.com/v1"),
            os.environ.get("CONCURAGENT_MODEL", ""),
        )
    try:
        cfg = tomllib.loads(path.read_text(encoding="utf-8-sig"))["models"]["default"]
        url, model = cfg["base_url"].rstrip("/"), cfg["model"]
        if cfg["protocol"] != "openai_responses" or urlsplit(url).scheme != "https":
            raise RunError("invalid_profile")
        key = os.getenv(cfg.get("api_key_env", "CONCURAGENT_API_KEY"))
        if not key and cfg.get("api_key_file"):
            key = json.loads(
                Path(cfg["api_key_file"]).expanduser().read_text(encoding="utf-8-sig")
            )["OPENAI_API_KEY"]
        if not key:
            raise RunError("missing_api_key")
        os.environ["CONCURAGENT_API_KEY"] = key
        os.environ["CONCURAGENT_BASE_URL"] = url
        return url, model
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise RunError("invalid_profile") from None
