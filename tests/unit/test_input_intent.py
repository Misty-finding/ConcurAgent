import pytest

from concuragent.ui.input_intent import parse_intent


@pytest.mark.parametrize(
    ("text", "kind", "value"),
    [
        (r"D:\develop\xjtu-lab-booking", "project", r"D:\develop\xjtu-lab-booking"),
        (r'"D:\我的 项目\a"', "project", r"D:\我的 项目\a"),
        ("'/tmp/my project'", "project", "/tmp/my project"),
        ("/project /app", "project", "/app"),
        ("/project nonexistent", "project", "nonexistent"),
        ("/project", "project", ""),
        ("/open RUN_ID", "command", "/open RUN_ID"),
        ("/unknown", "command", "/unknown"),
        (r"检测一下D:\develop\xjtu-lab-booking的并发缺陷", "ambiguous", ""),
        ("read /tmp/a", "ambiguous", "read /tmp/a"),
        ("看看 calc.py", "ask", "看看 calc.py"),
    ],
)
def test_input_intent(text, kind, value):
    result = parse_intent(text)
    assert (result.kind, result.value) == (kind, value)
