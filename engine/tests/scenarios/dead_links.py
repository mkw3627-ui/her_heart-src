# -*- coding: utf-8 -*-
"""H18 断层扫描：HeartState / HeartFrame / Signals 每个字段的写入点与读取点。

做法（纯 grep 级静态扫描，不 import 运行时）：

1. 字段清单不手抄，直接从定义处用 ``ast`` 取：
   - ``engine/heart/schema.py::normalize_heart`` 的返回字典 → HeartState 字段；
   - ``engine/heart/schema.py::empty_frame`` 的返回字典 → HeartFrame 字段；
   - ``engine/heart/signals.py::build_signals`` 的返回字典 → Signals 字段。
2. 扫描生产代码（插件根 ``*.py`` + ``engine/**/*.py``，排除 ``engine/tests``、
   ``*.bak*``、``__pycache__``），但只让**心层相关文件**参与字段判定
   （``engine/heart/*``、``engine/choice.py``、``engine/innerlog.py``、
   ``engine/outlet.py``、根 ``__init__.py``、``choice_runtime.py``）——
   ``growth.py`` / ``activity_stream.py`` 等也有 ``schema`` / ``behavior`` 等同名键，
   混进来会造成「假读者」。用 ``tokenize`` 判断每个字段名出现的语境：
   - 写：``x["f"] =`` / ``+=`` 等赋值、``x.setdefault("f", …)``、``x.pop("f", …)``、
     字典字面量键 ``"f":``（定义处）；
   - 读：``x.get("f")``、``x["f"]``（非赋值）、``"f" in x``、
     ``"f" not in x``；
   - 其它（作为普通字符串放进列表 / 参数）记为 reference，不算读也不算写。
3. 任一字段「只写不读」或「只读不写」→ 该字段断层，脚本退出码 1。

用法::

    python engine/tests/scenarios/dead_links.py            # 汇总
    python engine/tests/scenarios/dead_links.py -v         # 逐条列出位置
    python engine/tests/scenarios/dead_links.py --json     # 机器可读

只读：不写任何文件、不联网、不 import engine.choice。
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import os
import sys
import tokenize

_HERE = os.path.dirname(os.path.abspath(__file__))
_TESTS = os.path.abspath(os.path.join(_HERE, ".."))
_ENGINE = os.path.abspath(os.path.join(_TESTS, ".."))
_PLUGIN = os.path.abspath(os.path.join(_ENGINE, ".."))

_WRITE_OPS = {"=", "+=", "-=", "*=", "/=", "//=", "%=", "|=", "&=", "^=", "@="}
_SKIP_DIRS = {"__pycache__", "tests", ".pytest_cache"}
_SKIP_SUFFIX = ".bak"
_IGNORE_TOKENS = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
                  tokenize.DEDENT, tokenize.COMMENT, tokenize.ENCODING}

# 只统计「心层相关」文件：同名字段在别处（growth / activity_stream / mood_engine
# 等）也有 "schema"、"behavior"、"tier" 之类的键，混在一起会把无关读者算成语义读者。
# 没有心层容器的文件不参与字段读写判定（但仍列在扫描清单里，便于核对范围）。
_HEART_SCOPE_FILES = {
    "__init__.py", "choice_runtime.py", "engine/choice.py",
    "engine/innerlog.py", "engine/outlet.py",
}


def in_heart_scope(rel):
    return rel.startswith("engine/heart/") or rel in _HEART_SCOPE_FILES


def extract_fields(path, func_name):
    """从函数里的 ``return {…}`` 直接量取字段名（按书写顺序，去重）。"""
    with open(path, "r", encoding="utf-8") as handle:
        tree = ast.parse(handle.read(), filename=path)
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != func_name:
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Return) and isinstance(sub.value, ast.Dict):
                fields = []
                for key in sub.value.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        if key.value not in fields:
                            fields.append(key.value)
                return fields
    raise LookupError("%s 里找不到 %s 的 return 字典" % (path, func_name))


def iter_sources(root):
    """生产代码源文件：插件根 *.py + engine/**/*.py，排除测试 / 备份 / 缓存。"""
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        if os.path.abspath(base) == os.path.abspath(root):
            # 只取插件根这一层的 py；data/ static/ demo/ 等子目录不扫。
            pass
        for name in files:
            if not name.endswith(".py") or _SKIP_SUFFIX in name:
                continue
            path = os.path.join(base, name)
            rel = os.path.relpath(path, root).replace("\\", "/")
            # 根目录只保留入口层文件；engine/ 全收；其余目录（data 等）跳过。
            if "/" in rel and not rel.startswith("engine/"):
                continue
            if rel.startswith("engine/tests/"):
                continue
            yield path, rel


def _significant(tokens, index):
    """从 index 往后找第一个非格式 token。"""
    while index < len(tokens):
        if tokens[index].type not in _IGNORE_TOKENS:
            return index
        index += 1
    return None


def _significant_before(tokens, index):
    while index >= 0:
        if tokens[index].type not in _IGNORE_TOKENS:
            return index
        index -= 1
    return None


def _token_text(token):
    return token.string


def classify(tokens, index):
    """判断字段名字符串 token 是写 / 读 / 引用。返回 (kind, receiver)。"""
    prev_i = _significant_before(tokens, index - 1)
    next_i = _significant(tokens, index + 1)
    prev = tokens[prev_i] if prev_i is not None else None
    nxt = tokens[next_i] if next_i is not None else None

    # x["f"] = …   /   del x["f"]
    if prev is not None and prev.type == tokenize.OP and prev.string == "[":
        after_i = _significant(tokens, next_i + 1) if next_i is not None else None
        after = tokens[after_i] if after_i is not None else None
        if (nxt is not None and nxt.type == tokenize.OP and nxt.string == "]"
                and after is not None and after.type == tokenize.OP
                and (after.string in _WRITE_OPS or after.string == ":")):
            return "write", _receiver_before(tokens, prev_i)
        if prev_i is not None:
            before_prev_i = _significant_before(tokens, prev_i - 1)
            before_prev = tokens[before_prev_i] if before_prev_i is not None else None
            if before_prev is not None and before_prev.type == tokenize.NAME \
                    and before_prev.string == "del":
                return "write", _receiver_before(tokens, prev_i)
        return "read", _receiver_before(tokens, prev_i)

    # x.get("f") / x.pop("f") / x.setdefault("f", …)
    if prev is not None and prev.type == tokenize.OP and prev.string == "(":
        name_i = _significant_before(tokens, prev_i - 1)
        name = tokens[name_i].string if name_i is not None else ""
        if name in ("get", "pop", "setdefault"):
            dot_i = _significant_before(tokens, name_i - 1)
            receiver = ""
            if dot_i is not None and tokens[dot_i].type == tokenize.OP \
                    and tokens[dot_i].string == ".":
                receiver = _receiver_before(tokens, dot_i)
            if name == "get":
                return "read", receiver
            if name == "pop":
                return "write", receiver
            if name == "setdefault":
                return "write", receiver
        return "reference", ""

    # "f": …  字典字面量键
    if nxt is not None and nxt.type == tokenize.OP and nxt.string == ":":
        return "write", ""

    # "f" in x / "f" not in x
    if nxt is not None and nxt.type == tokenize.NAME and nxt.string == "in":
        return "read", ""
    if nxt is not None and nxt.type == tokenize.NAME and nxt.string == "not":
        after_i = _significant(tokens, next_i + 1)
        if after_i is not None and tokens[after_i].type == tokenize.NAME \
                and tokens[after_i].string == "in":
            return "read", ""
    return "reference", ""


def _receiver_before(tokens, open_index):
    """``x["f"]`` / ``x.get("f")`` 里取 x 的点路径（只取最后一个名字，够定位）。"""
    i = open_index - 1
    while i >= 0 and tokens[i].type in _IGNORE_TOKENS:
        i -= 1
    if i < 0:
        return ""
    if tokens[i].type == tokenize.OP and tokens[i].string == "]":
        depth = 0
        while i >= 0:
            if tokens[i].type == tokenize.OP and tokens[i].string == "]":
                depth += 1
            elif tokens[i].type == tokenize.OP and tokens[i].string == "[":
                depth -= 1
                if depth == 0:
                    i -= 1
                    break
            i -= 1
    parts = []
    while i >= 0 and tokens[i].type in _IGNORE_TOKENS:
        i -= 1
    if i >= 0 and tokens[i].type == tokenize.NAME:
        parts.append(tokens[i].string)
        i -= 1
        while i >= 2:
            j = i
            while j >= 0 and tokens[j].type in _IGNORE_TOKENS:
                j -= 1
            if j >= 1 and tokens[j].type == tokenize.OP and tokens[j].string == ".":
                k = j - 1
                while k >= 0 and tokens[k].type in _IGNORE_TOKENS:
                    k -= 1
                if k >= 0 and tokens[k].type == tokenize.NAME:
                    parts.append(tokens[k].string)
                    i = k - 1
                    continue
            break
    return ".".join(reversed(parts))


def scan(path, rel, fields):
    """扫一个文件，返回 {field: [(kind, line, receiver)]}。"""
    hits = {field: [] for field in fields}
    try:
        with open(path, "rb") as handle:
            tokens = list(tokenize.tokenize(handle.readline))
    except (tokenize.TokenError, SyntaxError, IndentationError) as exc:
        print("[WARN] 跳过无法 tokenize 的文件 %s：%s" % (rel, exc),
              file=sys.stderr)
        return hits
    for index, token in enumerate(tokens):
        if token.type != tokenize.STRING:
            continue
        try:
            value = ast.literal_eval(token.string)
        except (ValueError, SyntaxError):
            continue
        if not isinstance(value, str) or value not in hits:
            continue
        kind, receiver = classify(tokens, index)
        hits[value].append((kind, token.start[0], receiver))
    return hits


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(description="心流层字段断层扫描")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="逐条打印每个字段的全部位置")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    schema_path = os.path.join(_ENGINE, "heart", "schema.py")
    signals_path = os.path.join(_ENGINE, "heart", "signals.py")
    groups = [
        ("HeartState", extract_fields(schema_path, "normalize_heart")),
        ("HeartFrame", extract_fields(schema_path, "empty_frame")),
        ("Signals", extract_fields(signals_path, "build_signals")),
    ]

    all_fields = [field for _, fields in groups for field in fields]
    if len(all_fields) != len(set(all_fields)):
        dupes = sorted({f for f in all_fields if all_fields.count(f) > 1})
        print("[WARN] 跨结构同名字段（分别计数）：%s" % ", ".join(dupes))

    sources = list(iter_sources(_PLUGIN))
    scanned = []
    scoped = []
    merged = {field: [] for field in all_fields}
    for path, rel in sources:
        hits = scan(path, rel, all_fields)
        scanned.append(rel)
        if not in_heart_scope(rel):
            continue
        scoped.append(rel)
        for field, items in hits.items():
            for kind, line, receiver in items:
                merged[field].append((rel, kind, line, receiver))

    report = {}
    dead = []
    for group, fields in groups:
        rows = []
        for field in fields:
            items = merged[field]
            writes = [item for item in items if item[1] == "write"]
            reads = [item for item in items if item[1] == "read"]
            refs = [item for item in items if item[1] == "reference"]
            if not writes:
                status = "READ_ONLY"
            elif not reads:
                status = "WRITE_ONLY"
            else:
                status = "OK"
            if status != "OK":
                dead.append("%s.%s" % (group, field))
            rows.append({
                "group": group, "field": field, "status": status,
                "writes": [{"file": f, "line": line, "receiver": receiver}
                           for f, _, line, receiver in writes],
                "reads": [{"file": f, "line": line, "receiver": receiver}
                          for f, _, line, receiver in reads],
                "references": [{"file": f, "line": line}
                               for f, _, line, _ in refs],
            })
        report[group] = rows

    if args.json:
        print(json.dumps({"scanned": scanned, "groups": report,
                          "dead": dead}, ensure_ascii=False, indent=2))
        return 1 if dead else 0

    print("=== 断层扫描：HeartState / HeartFrame / Signals ===")
    print("扫描生产文件 %d 个（不含 engine/tests、*.bak*、__pycache__）；"
          "其中参与字段判定的心层相关文件 %d 个："
          % (len(scanned), len(scoped)))
    for rel in scoped:
        print("  - %s" % rel)
    print("")
    for group, rows in report.items():
        print("## %s（%d 个字段）" % (group, len(rows)))
        for row in rows:
            mark = "OK" if row["status"] == "OK" else row["status"]
            print("  %-22s 写 %-2d 读 %-2d 引用 %-2d  %s"
                  % (row["field"], len(row["writes"]), len(row["reads"]),
                     len(row["references"]), mark))
            if row["status"] != "OK":
                print("      写入点：%s" % _where(row["writes"]))
                print("      读取点：%s" % _where(row["reads"]))
            if args.verbose:
                for kind in ("writes", "reads", "references"):
                    for item in row[kind]:
                        print("      %-10s %s:%s %s"
                              % (kind, item["file"], item["line"],
                                 item.get("receiver") or ""))
        print("")

    if dead:
        print("FAIL：%d 个字段存在断层：%s" % (len(dead), ", ".join(dead)))
        return 1
    print("PASS：%d 个字段全部既有写入点也有读取点。" % len(all_fields))
    return 0


def _where(items, limit=3):
    if not items:
        return "（无）"
    parts = ["%s:%s" % (item["file"], item["line"]) for item in items[:limit]]
    if len(items) > limit:
        parts.append("…共 %d 处" % len(items))
    return ", ".join(parts)


if __name__ == "__main__":
    raise SystemExit(main())
