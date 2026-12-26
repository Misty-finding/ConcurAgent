"""Read frontend declarations and associate literal Vite proxies without running Vite."""

import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from concuragent.contracts.run import RunError
from concuragent.contracts.workflow import AnalysisUnit, WorkflowModel

from ._inventory import MALL, MARKET, _read_manifest
from .adapter import InventoryGap

_SUITE_BACKENDS = {"http://127.0.0.1:8091": MARKET, "http://127.0.0.1:8080": MALL}
_WORKBENCH = Path(__file__).resolve().parents[3] / "web"
_TOOLS = ("vue", "react", "svelte", "@angular/core", "vite")
# Keep delimiters inside comments, strings, and rewrite regexes out of the object parser.
_TOKEN = re.compile(
    r"(?P<ignore>\s+|//[^\r\n]*|/\*[\s\S]*?\*/)"
    r"|'(?:\\[\s\S]|[^'\\\r\n])*'|\"(?:\\[\s\S]|[^\"\\\r\n])*\""
    r"|`(?:\\[\s\S]|[^`\\])*`"
    r"|/(?:\\[^\r\n]|\[(?:\\[^\r\n]|[^\]\\\r\n])*\]|[^/\\\[\r\n])+/[a-z]*"
    r"|[A-Za-z_$][\w$]*|=>|[^\s]"
)
_CLOSE = {"(": ")", "[": "]", "{": "}"}


class WebProxyBinding(WorkflowModel):
    prefix: str
    target: str
    backend_unit_id: str | None = None


class WebInventoryReport(WorkflowModel):
    unit_id: str
    root_path: str
    package_version: str | None = None
    technologies: tuple[tuple[str, str], ...] = ()
    proxy_bindings: tuple[WebProxyBinding, ...] = ()
    gaps: tuple[InventoryGap, ...] = ()
    dynamic_e2e_supported: Literal[False] = False
    not_concuragent_ui: Literal[True] = True


def _package(root: Path) -> tuple[str | None, str | None, dict[str, str]]:
    try:
        manifest: object = json.loads(_read_manifest(root, "package.json").decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise RunError("invalid_package_json") from exc
    if not isinstance(manifest, dict):
        raise RunError("invalid_package_json")
    name, version = manifest.get("name"), manifest.get("version")
    tools: dict[str, str] = {}
    for section in ("devDependencies", "dependencies"):
        deps = manifest.get(section, {})
        if not isinstance(deps, dict):
            raise RunError("invalid_package_json")
        for key in _TOOLS:
            declared = deps.get(key)
            if isinstance(declared, str) and declared:
                tools[key] = declared
    return (
        name if isinstance(name, str) else None,
        version if isinstance(version, str) else None,
        tools,
    )


def _literal(token: str) -> str | None:
    if len(token) >= 2 and token[0] in "'\"" and token[-1] == token[0] and "\\" not in token:
        return token[1:-1]
    return None


def _group_end(tokens: list[str], start: int) -> int:
    stack: list[str] = []
    for index in range(start, len(tokens)):
        token = tokens[index]
        if token in _CLOSE:
            stack.append(_CLOSE[token])
        elif token in _CLOSE.values():
            if not stack or stack.pop() != token:
                break
            if not stack:
                return index
    raise RunError("unsupported_vite_proxy_config")


def _members(tokens: list[str]) -> dict[str, list[str]]:
    """Split an object literal at top-level commas; do not guess about computed keys/spreads."""
    if not tokens or tokens[0] != "{" or _group_end(tokens, 0) != len(tokens) - 1:
        raise RunError("unsupported_vite_proxy_config")
    members: dict[str, list[str]] = {}
    index, end = 1, len(tokens) - 1
    while index < end:
        raw = tokens[index]
        key = _literal(raw)
        if key is None and re.fullmatch(r"[A-Za-z_$][\w$]*", raw):
            key = raw
        if key is None or key in members or tokens[index + 1] != ":":
            raise RunError("unsupported_vite_proxy_config")
        start = index = index + 2
        while index < end and tokens[index] != ",":
            index = _group_end(tokens, index) + 1 if tokens[index] in _CLOSE else index + 1
        members[key] = tokens[start:index]
        index += 1
    return members


def _proxy_members(config: str) -> dict[str, list[str]]:
    tokens = [match[0] for match in _TOKEN.finditer(config) if match["ignore"] is None]
    for index, token in enumerate(tokens):
        if token == "export" and tokens[index + 1 : index + 2] == ["default"]:
            body = tokens[index + 2 :]
            break
    else:
        raise RunError("unsupported_vite_proxy_config")
    if body[-1:] == [";"]:
        body.pop()
    if body[:2] == ["defineConfig", "("] and _group_end(body, 1) == len(body) - 1:
        body = body[2:-1]
        if body[-1:] == [","]:
            body.pop()
    server = _members(body).get("server")
    proxy = _members(server).get("proxy") if server is not None else None
    if proxy is None:
        raise RunError("missing_server_proxy")
    return _members(proxy)


def _target(value: list[str]) -> str:
    if value[:1] == ["{"]:
        value = _members(value).get("target", [])
    target = _literal(value[0]) if len(value) == 1 else None
    if target and not any(char.isspace() for char in target):
        try:
            url = urlsplit(target)
            if url.scheme in ("http", "https", "ws", "wss") and url.hostname:
                # Accessing .port also checks that it is valid when explicitly present.
                if url.port is None or url.port > 0:
                    return target
        except ValueError:
            pass
    raise RunError("unsupported_vite_proxy_target")


def _config(root: Path) -> Iterator[tuple[str, bytes]]:
    for path in ("vite.config.ts", "vite.config.js"):
        try:
            yield path, _read_manifest(root, path)
        except RunError as exc:
            if str(exc) != "missing_file":
                raise


def inspect_web_unit(
    web_root: Path, known_backend_units: Iterable[str | AnalysisUnit]
) -> WebInventoryReport:
    """Match literal suite endpoints against known Maven unit IDs; never contact them."""
    root = web_root.absolute()
    if root.resolve() == _WORKBENCH:
        raise RunError("concuragent_ui_not_supported")
    unit_id = root.name or str(root)
    gaps = [("dynamic_e2e_unsupported", ".")]
    bindings: list[WebProxyBinding] = []
    tools: dict[str, str] = {}
    version = None
    if root.is_symlink() or root.is_junction():
        gaps.append(("linked_inventory_path", "."))
    else:
        try:
            name, version, tools = _package(root)
            unit_id = name or unit_id
        except (RunError, OSError) as exc:
            gaps.append(
                (str(exc) if isinstance(exc, RunError) else "unreadable_manifest", "package.json")
            )

        config_path = "vite.config.ts/js"
        try:
            configs = list(_config(root))
            if not configs:
                raise RunError("missing_vite_config")
            if len(configs) != 1:
                raise RunError("ambiguous_vite_config")
            config_path, raw = configs[0]
            proxies = _proxy_members(raw.decode("utf-8-sig"))
            if not proxies:
                raise RunError("missing_server_proxy")
        except (RunError, OSError, UnicodeError) as exc:
            gaps.append(
                (str(exc) if isinstance(exc, RunError) else "unreadable_vite_config", config_path)
            )
        else:
            known = {
                unit if isinstance(unit, str) else unit.unit_id
                for unit in known_backend_units
                if isinstance(unit, str) or unit.kind == "maven_service"
            }
            for prefix, value in proxies.items():
                path = f"{config_path}#server.proxy[{prefix}]"
                try:
                    target = _target(value)
                except RunError as exc:
                    gaps.append((str(exc), path))
                    continue
                backend = _SUITE_BACKENDS.get(target.removesuffix("/"))
                if backend not in known:
                    gaps.append(("unknown_proxy_backend", path))
                    backend = None
                bindings.append(
                    WebProxyBinding(prefix=prefix, target=target, backend_unit_id=backend)
                )

    return WebInventoryReport(
        unit_id=unit_id,
        root_path=str(root),
        package_version=version,
        technologies=tuple(sorted(tools.items())),
        proxy_bindings=tuple(bindings),
        gaps=tuple(InventoryGap(code=code, path=path, unit_id=unit_id) for code, path in gaps),
    )
