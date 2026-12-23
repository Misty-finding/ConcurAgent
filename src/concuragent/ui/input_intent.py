"""Classify terminal input before any disk access or chat call."""

import re
from dataclasses import dataclass
from typing import Literal

COMMANDS = frozenset(
    {
        "/new",
        "/open",
        "/approve",
        "/deny",
        "/resume",
        "/evidence",
        "/sessions",
        "/cancel",
        "/what",
        "/repair",
        "/counter",
        "/business",
        "/project",
        "/intake",
    }
)
WINDOWS = re.compile(r"(?i)[a-z]:[\\/]|\\\\[^\\]")
EMBEDDED = re.compile(r"(?:^|\s|[\"'])/(?:[^/\s]+/)+[^/\s]+")
SENTENCE = re.compile(
    r"^(?:请|帮我|检测|检查|分析|打开|扫描|查看|open |check |inspect |scan )", re.I
)


@dataclass(frozen=True, slots=True)
class Intent:
    kind: Literal["command", "project", "ask", "ambiguous"]
    value: str


def _unquote(text: str) -> str:
    return text[1:-1] if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'" else text


def parse_intent(text: str) -> Intent:
    text = text.strip()
    command = text.split(maxsplit=1)
    if command and command[0] in COMMANDS:
        if command[0] == "/project":
            return Intent("project", _unquote(command[1].strip()) if len(command) == 2 else "")
        return Intent("command", text)
    raw = _unquote(text)
    if WINDOWS.match(raw) or raw.startswith("/") and ("/" in raw[1:] or raw == "/"):
        return Intent("project", raw)
    if WINDOWS.search(raw) or EMBEDDED.search(raw) or re.match(r"^[A-Za-z]:", raw):
        return Intent("ambiguous", "" if SENTENCE.match(text) else raw)
    if text.startswith("/"):
        return Intent("command", text)
    return Intent("ask", text)
