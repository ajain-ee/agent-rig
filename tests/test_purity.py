import ast
from pathlib import Path

SRC = Path(__file__).parent.parent / "src" / "harness"
FORBIDDEN_IMPORTS = {"os", "socket", "subprocess", "pathlib", "shutil", "urllib", "http",
                     "requests", "random", "time", "datetime", "tempfile", "io"}
FORBIDDEN_CALLS = {"open", "exec", "eval", "input", "__import__"}
PURE_FILES = [*SRC.joinpath("verdict").glob("*.py"), *SRC.joinpath("parsers").glob("*.py")]


def test_engine_and_parsers_do_no_io():
    assert PURE_FILES
    for path in PURE_FILES:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods = {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                mods = {(node.module or "").split(".")[0]}
            else:
                mods = set()
            assert not mods & FORBIDDEN_IMPORTS, f"{path.name} imports {mods & FORBIDDEN_IMPORTS}"
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in FORBIDDEN_CALLS, f"{path.name} calls {node.func.id}"
