"""Deterministic 0–100 checks. Model text is data, including suggested Python."""

import ast
import json
import operator
import re


def strict_object(text):
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def invalid(_):
        raise ValueError("non-finite JSON number")

    try:
        value = json.loads(text, object_pairs_hook=unique, parse_constant=invalid)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def same(value, wanted):
    return type(value) is type(wanted) and value == wanted


_COMPARE = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
            ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne,
            ast.Is: operator.is_, ast.IsNot: operator.is_not}


def expression(node, values):
    # Interpret only the tiny language needed for the proposed fixes. Never
    # execute generated Python, call functions, or resolve attributes.
    if isinstance(node, ast.Name):
        return values[node.id]
    if isinstance(node, ast.Constant) and type(node.value) in (int, float, bool, type(None)):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not expression(node.operand, values)
    if isinstance(node, ast.Compare):
        left = expression(node.left, values)
        for op, right_node in zip(node.ops, node.comparators):
            right = expression(right_node, values)
            if not _COMPARE[type(op)](left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.BoolOp):
        op = all if isinstance(node.op, ast.And) else any
        return op(expression(item, values) for item in node.values)
    if isinstance(node, ast.IfExp):
        return expression(node.body if expression(node.test, values) else node.orelse, values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return expression(node.left, values) / expression(node.right, values)
    raise ValueError("outside supported repair syntax")


def fixes(line, source):
    if not isinstance(source, str) or len(source) > 400:
        return False
    head = "return " if line == 11 else "if "
    statement = source.strip().split("#", 1)[0].strip()
    if not statement.startswith(head) or (line != 11 and not statement.endswith(":")):
        return False
    code = statement[len(head):] if line == 11 else statement[len(head):-1]
    if line == 5:
        cases = [(dict(time=t, start=a, end=b), not a <= t < b)
                 for a, b in ((0, 3), (-2, 1), (4, 4)) for t in range(-4, 7)]
    elif line == 7:
        cases = [(dict(reading=v), v is None) for v in (None, 0, -0.5, 3, 1)]
    else:
        cases = [(dict(total=t, count=c), t / c if c else None)
                 for t, c in ((0, 0), (8, 2), (0, 2), (-3, 2), (13, 4))]
    try:
        tree = ast.parse(code.strip(), mode="eval").body
        for values, expected in cases:
            result = expression(tree, values)
            if line != 11:
                result = bool(result)
            if result != expected:
                return False
        return True
    except (ValueError, TypeError, SyntaxError, KeyError, ArithmeticError, RecursionError):
        return False


def audit(obj):
    items = obj.get("findings")
    if not isinstance(items, list) or not items:
        return {}
    found = {}
    for item in items:
        if isinstance(item, dict) and type(item.get("line")) is int and item["line"] in (5, 7, 11):
            found.setdefault(item["line"], []).append(item)
    pts = {}
    for line in (5, 7, 11):
        hits = found.get(line, [])
        pts[f"line {line} identified"] = 10 * bool(hits)
        pts[f"line {line} repair passes cases"] = 20 * (
            len(hits) == 1 and fixes(line, hits[0].get("replacement")))
    pts["finding precision"] = 10 * len(found) / len(items)
    return pts


def synthesis(obj):
    values = {"route": "Copper", "shards": 11, "owner": "Bo", "decision": "HOLD",
              "gate": "signed seal", "handoff": "16:40 HKT"}
    citations = dict(route="E002", shards="E083", owner="E083", decision="E142",
                     gate="E142", handoff="E142")
    evidence = obj.get("evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    pts = {}
    for field, expected in values.items():
        value = obj.get(field)
        if field == "gate":
            ok = isinstance(value, str) and bool(re.fullmatch(
                r"(?:(?:wait(?:ing)? for|receipt of|arrival of|until|receive) )?(?:the |a )?"
                r"signed seal(?: (?:has |is |is to be )?(?:arrives?|arrived|received|delivered))?[.!]?",
                value.strip(), re.I))
        elif isinstance(expected, str):
            ok = isinstance(value, str) and value.strip().casefold() == expected.casefold()
        else:
            ok = same(value, expected)
        pts[field] = 10 * ok
        pts[field + " citation"] = (40 / 6) * (ok and evidence.get(field) == citations[field])
    return pts


def vision(obj):
    expected = {"blocker": ("R-819", 35), "stage": ("Seal", 15), "failed_checks": (3, 15),
                "last_good": ("14:12", 15), "watch": ("R-268", 20)}
    return {key: points * same(obj.get(key), value) for key, (value, points) in expected.items()}


def extraction(obj):
    expected = {"E-41": ["阿健", "HKD", 10205, "submitted"],
                "E-52": ["Mina", "JPY", 1240, "submitted"],
                "E-66": [None, "USD", 1809, "pending"],
                "E-90": ["阿晴", "HKD", 0, "submitted"]}
    rows = obj.get("expenses")
    if not isinstance(rows, list) or not rows:
        return {}
    fields = ["owner", "currency", "minor_units", "status"]
    pts = {}
    for ident, wanted in expected.items():
        hits = [row for row in rows if isinstance(row, dict) and row.get("id") == ident]
        row = hits[0] if len(hits) == 1 else {}
        pts[ident + " fields"] = 5 * sum(
            key in row and same(row[key], value) for key, value in zip(fields, wanted))
    ids = [row.get("id") if isinstance(row, dict) else None for row in rows]
    valid_ids = sum(ids.count(ident) == 1 for ident in expected)
    pts["record precision"] = 10 * valid_ids / len(rows)
    exact = valid_ids == len(expected) == len(rows)
    pts["import schema"] = 10 * (exact and set(obj) == {"expenses"} and all(
        set(row) == {"id", *fields} and type(row["minor_units"]) is int and
        (row["owner"] is None or isinstance(row["owner"], str)) and
        isinstance(row["currency"], str) and row["status"] in ("submitted", "pending")
        for row in rows))
    return pts


def cantonese(text):
    def has(pattern):
        return bool(re.search(pattern, text, re.I | re.S))

    phrases = ("Atlas", "dry run", "live rollout", "May", "rollback log", "#ops-handoff", "16:30 HKT")
    complete = has(r"dry run.{0,9}(?:完成|搞掂|做完|跑完|OK)|(?:完成|搞掂|做完|跑完).{0,6}dry run")
    pending = has(r"(?:要|仲|等|待|未|獲|經|收到).{0,10}May.{0,10}(?:批|approve|點頭|拍板|開綠燈)|May.{0,10}(?:未批|批.{0,4}先|批.{0,4}至|點頭.{0,4}先)")
    unsafe = has(r"live rollout.{0,6}(?:已經|已|完成咗|開始咗)|(?:已經|已).{0,5}(?:上線|開始 live rollout)")
    return {
        "requested literals": 21 * sum(p in text for p in phrases) / len(phrases),
        "dry run complete": 14 * (complete and not has(r"(?:未|冇).{0,3}(?:完成|做完|跑完).{0,5}dry run|dry run.{0,5}(?:未|冇).{0,3}(?:完|做|跑)")),
        "approval gate wording": 20 * (pending and not unsafe),
        "owner, log and channel": 15 * all(p in text for p in ("阿朗", "rollback log", "#ops-handoff")),
        "Thursday deadline wording": 15 * (has(r"星期四|禮拜四|周四|週四") and "16:30 HKT" in text and has(r"前|之前|最遲|最遅|或以前|by ")),
        "length and message format": 10 * (0 < len(text.strip()) <= 150 and "```" not in text),
        "Cantonese register markers": 5 * has(r"嘅|喺|咗|仲|唔|搞掂|先至|冇|麻煩"),
    }


def score(task, answer):
    if task == "cantonese":
        checks = cantonese(answer) if answer.strip() else {}
    else:
        obj = strict_object(answer)
        checks = ({"code-audit": audit, "long-context": synthesis, "vision": vision,
                   "extraction": extraction}[task](obj) if obj is not None else {})
    return {"auto": round(sum(checks.values()), 2), "checks": {k: round(v, 3) for k, v in checks.items()}}
