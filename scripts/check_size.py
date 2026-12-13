from pathlib import Path

ROOTS = ("src", "tests", "scripts", "infra", "evals", "examples")
CODE = {".py", ".pyi", ".java", ".sql", ".ps1", ".sh", ".js", ".ts"}
SKIP = {".venv", ".git", "__pycache__", "target", "node_modules"}


def main() -> int:
    """从仓库根目录检查自有源码物理行数，展示层只给预警。"""
    failed = False
    for root in ROOTS:
        for path in sorted(Path(root).rglob("*")):
            if SKIP.intersection(path.parts) or not path.is_file() or path.is_symlink():
                continue
            if path.suffix not in CODE:
                continue
            size = len(path.read_text(encoding="utf-8-sig").splitlines())
            ui = path.is_relative_to(Path("src/concuragent/ui"))
            if size > 400:
                hard = size > 500 and not ui
                print("ERROR" if hard else "WARN", size, path)
                failed |= hard
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
