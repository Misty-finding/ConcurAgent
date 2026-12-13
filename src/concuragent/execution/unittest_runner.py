"""独立解释器入口。仅运行副本内的 unittest，不从产品导入用户代码。"""

import hashlib
import json
import sys
import unittest
from pathlib import Path


def _ids(suite: unittest.TestSuite) -> list[str]:
    ids: list[str] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            ids.extend(_ids(item))
        else:
            ids.append(item.id())
    return sorted(ids)


def main() -> int:
    """通过专用统计文件报告运行数量，不把打印的 OK 当作测试证据。"""
    summary = Path(sys.argv[1])
    suite = unittest.defaultTestLoader.discover(".", pattern="test*.py")
    ids = _ids(suite)
    signature = hashlib.sha256(json.dumps(ids).encode()).hexdigest()
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    count = result.testsRun
    invalid = (
        count == 0
        or count != len(ids)
        or result.skipped
        or result.errors
        or result.unexpectedSuccesses
        or result.expectedFailures
    )
    code = 2 if invalid else int(not result.wasSuccessful())
    summary.write_text(
        json.dumps({"count": count, "code": code, "suite": signature}), encoding="utf-8"
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
