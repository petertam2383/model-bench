"""Rebuild a decision report exclusively from archived evidence and blind ratings."""

import json
import math
import statistics
import uuid
from collections import Counter

from providers import read_json


def write_text(path, text):
    tmp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def write_json(path, value):
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def reviewers(dest, manifest, rows):
    good = sorted((r for r in rows if r["status"] == "ok"), key=lambda r: r["blind_id"])
    packet = [{"id": r["blind_id"], "task": r["task"], "prompt": "inputs/" + r["task"] + ".txt",
               "image": "inputs/vision.png" if manifest["tasks"][r["task"]]["image_sha256"] else None,
               "criteria": manifest["tasks"][r["task"]]["manual"], "answer": r["answer"]} for r in good]
    write_json(dest / "blind-answers.json", packet)
    path = dest / "manual-scores.json"
    ratings = read_json(path) if path.exists() else {}
    good_ids = {r["blind_id"] for r in good}
    if not isinstance(ratings, dict) or set(ratings) - good_ids:
        raise ValueError("manual-scores.json contains unknown answer IDs")
    missing = not path.exists() or set(ratings) != good_ids
    totals = {}
    for r in good:
        ident = r["blind_id"]
        count = len(manifest["tasks"][r["task"]]["manual"])
        entry = ratings.setdefault(ident, {"scores": [None] * count, "note": ""})
        vals = entry.get("scores") if isinstance(entry, dict) else None
        if not isinstance(vals, list) or len(vals) != count or any(
                v is not None and (type(v) is not int or not 0 <= v <= 4) for v in vals):
            raise ValueError(f"Use {count} integer ratings from 0 to 4 or null for {ident}")
        if None not in vals:
            totals[ident] = sum(vals) * 100 / (count * 4)
    if missing:
        write_json(path, ratings)
    return totals


def summarize(rows, expected, ratings, blended):
    attempts = [r for r in rows if r["status"] != "skipped"]
    finished = [r for r in attempts if r["status"] != "started"]
    successes = [r for r in finished if r["status"] == "ok"]
    points = []
    for r in finished:
        q = r["auto"]
        if blended and r["status"] == "ok":
            q = .7 * q + .3 * ratings[r["blind_id"]]
        points.append(q)
    costs = [r.get("cost_usd") for r in attempts]
    total_cost = sum(costs) if costs and None not in costs else None
    complete = len(finished) == expected
    total_points = sum(points)
    per_point = total_cost / total_points if complete and total_cost is not None and total_points > 0 else None
    models = {r.get("returned_model") for r in successes}
    stable = len(models) == 1 and None not in models
    def total_tokens(key):
        values = [(r.get("tokens") or {}).get(key) for r in attempts]
        return sum(values) if values and None not in values else None

    return {"attempts": len(attempts), "ok": len(successes), "complete": complete, "stable": stable,
            "points": total_points if points else None,
            "rated": sum(r["blind_id"] in ratings for r in successes),
            "mean": statistics.mean(points) if points else None,
            "sd": statistics.stdev(points) if len(points) >= 2 else None,
            "latency": statistics.median(r["latency_ms"] for r in successes) if successes else None,
            "cost": total_cost, "per_point": per_point, "input": total_tokens("input"), "output": total_tokens("output"),
            "reasons": dict(Counter(r.get("reason") or r.get("error") or r["status"]
                                    for r in rows if r["status"] != "ok"))}


def display(value, places=1):
    if value is None:
        return "—"
    return f"{value:.{places}f}"


def dollars(value):
    return "—" if value is None else f"{value:.7g}"


def cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def decision(entries, expected, task, blended):
    if not entries:
        return "No configured model supports this input."
    if not all(s["complete"] for _, s in entries):
        return "Hold. Matched repetitions are incomplete."
    candidates = [(label, s) for label, s in entries if s["ok"] == expected and s["stable"]
                  and s["mean"] is not None and s["mean"] >= 80]
    if not candidates:
        return "Hold. No stable model delivered all repeats at a mean of at least 80."
    if any(s["per_point"] is None for _, s in candidates):
        return "Hold the cost comparison. At least one qualifying model has unknown cost."
    if task == "cantonese" and not blended:
        return "Await blind language ratings before allocating writing quota."
    best = min(s["per_point"] for _, s in candidates)
    selected = [label for label, s in candidates if math.isclose(s["per_point"], best, rel_tol=1e-10)]
    if len(entries) == 1:
        return f"{selected[0]} is the sole measured option meeting the floor."
    if len(selected) > 1:
        return "Tied on cost per point: " + ", ".join(selected) + "."
    return f"{selected[0]} has the lowest USD per point among {len(candidates)} qualifying models."


def render(dest):
    m = read_json(dest / "manifest.json")
    rows = [read_json(f) for f in sorted((dest / "calls").glob("*.json"))]
    tasks = m["tasks"]
    ids = {p["id"] for p in m["models"]}
    reps = m["settings"]["repeats"]
    slots = {(r["provider_id"], r["task"], r["repeat"]) for r in rows}
    if len(slots) != len(rows) or len({r["blind_id"] for r in rows}) != len(rows) or any(
            p not in ids or t not in tasks or not 1 <= n <= reps for p, t, n in slots):
        raise ValueError("Unexpected or duplicate result slots")
    ratings = reviewers(dest, m, rows)
    summary = []
    choices = []
    notes = []
    for task, info in tasks.items():
        task_rows = [r for r in rows if r["task"] == task]
        good = [r for r in task_rows if r["status"] == "ok"]
        blended = bool(good) and all(r["blind_id"] in ratings for r in good)
        entries = []
        for p in m["models"]:
            label = p["model"] + (f" ({p['name']})" if p.get("name") and p["name"] != p["model"] else "")
            selected = [r for r in task_rows if r["provider_id"] == p["id"]]
            s = summarize(selected, reps, ratings, blended)
            supported = task != "vision" or p.get("vision") is not False
            if supported:
                entries.append((label, s))
            status = " + ".join(f"{k} ×{v}" for k, v in s["reasons"].items())
            if status:
                notes.append(f"- {cell(info['name'])} / {cell(label)} — {cell(status)}.")
            summary.append("| " + " | ".join(map(cell, (
                info["name"], label, f"{s['ok']}/{s['attempts']}/{reps}" if supported else "unsupported",
                display(s["mean"]), display(s["sd"]), f"{s['rated']}/{s['ok']}",
                display(s["input"], 0), display(s["output"], 0), display(s["latency"], 0),
                display(s["points"]), dollars(s["cost"]), dollars(s["per_point"])))) + " |")
        choices.append(f"| {cell(info['name'])} | {'70% auto + 30% manual' if blended else 'Automated'} | "
                       f"{cell(decision(entries, reps, task, blended))} |")
    text = [
        "# Cost per quality point", "", f"Run {m['run_id']} · {m['started']} · {m['version']}", "",
        "| Task | Quality basis | Quota decision |", "|---|---|---|", *choices, "",
        "| Task | Model | OK / attempted / planned | Quality /100 | Sample SD | Rated / OK | Input tok | Output tok | Median ms (OK) | Total points | Total USD | USD / point |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|", *summary, "",
        "USD per point divides the sum of all attempted charges by the total quality points delivered. "
        "An incomplete cohort, a missing charge, or zero total points leaves the ratio unavailable. "
        "Reported USD and rate-card estimates are identified per call. A failed completed request contributes zero delivered points. "
        "Unattempted slots and interrupted requests have unknown quality. Token totals require usage for every attempt.", "",
        "The routing floor is 80/100 with all repeats successful and a consistent returned model ID. "
        "Each task uses one fixed case. Sample SD describes repeatability on that case. "
        "These small samples cannot establish general performance or statistical superiority.", "",
        "## Sampling and manual review", "",
        f"Matched repeats {reps}. Output cap {m['settings']['max_tokens']}. "
        f"Temperature {m['settings']['temperature'] if m['settings']['temperature'] is not None else 'omitted'}. "
        f"First paired seed {m['settings']['seed'] if m['settings']['seed'] is not None else 'omitted'}. "
        "When supplied, the seed increases by one each repeat. Endpoint defaults and backend changes can still vary. "
        "Non-stream latency includes the whole HTTP call.", "",
        "Review the responses in [blind-answers.json](blind-answers.json) using the three listed criteria per task. "
        "Enter 0–4 for each criterion in [manual-scores.json](manual-scores.json). "
        "0 = unusable or wrong, 1 = major errors, 2 = material edits, 3 = minor edits, 4 = ready to use. "
        "A task switches to the blended score once all of its successful answers are rated. "
        "The manifest, archived inputs and call records preserve the original automated scores and billing evidence.", "",
    ]
    if notes:
        text.extend(["## Unavailable or failed slots", "", *notes, ""])
    write_text(dest / "REPORT.md", "\n".join(text))
