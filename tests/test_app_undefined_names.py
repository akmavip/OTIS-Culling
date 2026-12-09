"""Static guard: every global name used inside app.py must exist (no Qt import).

v11.18 removed the local ``rejected_title`` but left one use in
``_refresh_counters``; the NameError left "Đang mở kết quả đã lưu..." stuck.
"""
import ast
import builtins
import symtable
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "src" / "otis_culling" / "app.py"


def _module_names(tree):
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.Global):
            names.update(node.names)
    return names


def _free_globals(table, out):
    if table.get_type() == "function":
        for sym in table.get_symbols():
            if sym.is_referenced() and sym.is_global() and not sym.is_assigned():
                out.add((table.get_name(), table.get_lineno(), sym.get_name()))
    for child in table.get_children():
        _free_globals(child, out)


def test_app_has_no_undefined_global_names():
    source = APP.read_text(encoding="utf-8")
    known = _module_names(ast.parse(source)) | set(dir(builtins)) | {"__file__", "__name__"}
    used = set()
    _free_globals(symtable.symtable(source, str(APP), "exec"), used)
    missing = sorted(item for item in used if item[2] not in known)
    assert missing == []
