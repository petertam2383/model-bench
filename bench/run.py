"""Project-local decision battery. The plan and report commands are offline."""

import argparse
import json
import math
import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from battery import HERE, TASKS, VERSION, digest, fixture
from providers import call, direct_deepseek, load_profiles, read_json, request_body, wire_bytes
from pricing import refresh_tariff
from report import render
from scoring import score


ROOT = HERE.parent
REPORTS = ROOT / "reports"
TAIPEI = timezone(timedelta(hours=8))


def dump(path, value):
    # Keep the last complete record if the process is interrupted during a write.
    temp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf-8", newline="\n") as f:
            json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def controls_for(settings, rep):
    seed = settings["seed"]
    return {"temperature": settings["temperature"], "max_tokens": settings["max_tokens"],
            "seed": None if seed is None else seed + rep - 1}


def schedule(profiles, settings):
    tasks = list(TASKS)
    for r in range(settings["repeats"]):
        order = tasks[r % len(tasks):] + tasks[:r % len(tasks)]
        for i, task in enumerate(order):
            # Rotate who goes first; each model sees the same case and seed in
            # each block. Calls are sequential to reduce shared-limit contention.
            offset = (r + i) % len(profiles)
            for p in profiles[offset:] + profiles[:offset]:
                yield r + 1, task, p


def eligible(p, task):
    return task != "vision" or p.get("vision") is not False


def run(profiles, settings, output_root=REPORTS, transport=call, verbose=True):
    if not profiles:
        raise ValueError("No saved models. Add a provider and its key in the desktop Providers tab.")
    for p in profiles:
        request_body(p, "preflight", None, controls_for(settings, 1))
    card = read_json(HERE / "deepseek-prices.json")
    if any(direct_deepseek(p) and not p.get("rates") for p in profiles):
        card = refresh_tariff(card)
        profiles = [dict(p, _deepseek_card=card) if direct_deepseek(p) else p for p in profiles]
    local = datetime.now(TAIPEI)
    run_id = local.strftime("%H%M%S") + "-" + uuid.uuid4().hex[:10]
    dest = output_root / local.date().isoformat() / run_id
    dest.mkdir(parents=True, exist_ok=False)
    (dest / "calls").mkdir()
    (dest / "requests").mkdir()
    inputs = dest / "inputs"
    inputs.mkdir()
    definitions = {}
    frozen = {}
    for task, spec in TASKS.items():
        prompt, img = fixture(task)
        frozen[task] = prompt, img
        (inputs / (task + ".txt")).write_bytes(prompt.encode("utf-8"))
        if img:
            (inputs / (task + ".png")).write_bytes(img)
        definitions[task] = {"name": spec["name"], "manual": spec["manual"],
                             "text_sha256": digest(prompt.encode("utf-8")), "text_chars": len(prompt),
                             "image_sha256": digest(img) if img else None}
    manifest = {
        "version": VERSION, "run_id": run_id, "started": local.isoformat(), "settings": settings,
        "models": [{k: v for k, v in p.items() if not k.startswith("_")} for p in profiles],
        "tasks": definitions, "transport": "single-turn non-streaming; no retries",
        "code_sha256": {f.name: digest(f.read_bytes()) for f in sorted(HERE.glob("*.py"))},
        "rates_deepseek": card,
    }
    dump(dest / "manifest.json", manifest)
    if verbose:
        print(f"Evidence: {dest}", flush=True)
    stopped = {}
    rejected_tasks = {}
    try:
        for n, (rep, task, p) in enumerate(schedule(profiles, settings), start=1):
            blind = uuid.uuid4().hex[:16]
            path = dest / "calls" / f"{n:04d}.json"
            c = controls_for(settings, rep)
            row = {"blind_id": blind, "provider_id": p["id"], "requested_model": p["model"],
                   "task": task, "repeat": rep, "controls": c,
                   "prompt_sha256": definitions[task]["text_sha256"],
                   "image_sha256": definitions[task]["image_sha256"]}
            account = (p["base_url"], p.get("_key"))
            reason = stopped.get(account) or rejected_tasks.get((p["id"], task))
            if reason or not eligible(p, task):
                row.update(status="skipped", reason=reason or "image input unsupported")
                dump(path, row)
                continue
            prompt, img = frozen[task]
            raw = wire_bytes(request_body(p, prompt, img, c))
            request_hash = digest(raw)
            request_file = dest / "requests" / (request_hash + ".json")
            if not request_file.exists():
                request_file.write_bytes(raw)
            started = datetime.now(timezone.utc)
            row.update(status="started", started_utc=started.isoformat(), request_sha256=request_hash)
            dump(path, row)
            tick = time.monotonic()
            response = transport(p, raw, bool(img), started.astimezone(TAIPEI).date().isoformat())
            if p.get("_key") and p["_key"] in json.dumps(response, ensure_ascii=False):
                response = {"status": "invalid_response", "error": "credential echoed by endpoint"}
            row.update(response, ended_utc=datetime.now(timezone.utc).isoformat(),
                       latency_ms=round(1000 * (time.monotonic() - tick)))
            row.update(score(task, row["answer"]) if row["status"] == "ok" else {"auto": 0, "checks": {}})
            dump(path, row)
            if row.get("http_status") in (401, 402, 403, 429) or row["status"] == "transport_error":
                stopped[account] = f"endpoint stopped after {row.get('http_status') or row['status']}"
            elif row.get("http_status") in (400, 404, 405, 413, 415, 422):
                rejected_tasks[(p["id"], task)] = f"task rejected with HTTP {row['http_status']}"
            if verbose:
                print(f"{p['model']} {task} #{rep} {row['status']}", flush=True)
    finally:
        render(dest)
    return dest


def number_or_omit(value, converter):
    return None if value.lower() == "omit" else converter(value)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cmd = cli.add_subparsers(dest="command", required=True)
    for mode in ("plan", "run"):
        sub = cmd.add_parser(mode)
        sub.add_argument("--provider", action="append", help="Saved UI provider ID. Repeat to select a cohort.")
        sub.add_argument("--policy", type=Path, help="Per-provider capabilities and verified flat rates (no keys).")
        sub.add_argument("--repeats", type=int, choices=range(3, 11), default=3)
        sub.add_argument("--max-tokens", type=int, default=1024)
        sub.add_argument("--temperature", default="0", help="0–2 or omit for all models.")
        sub.add_argument("--seed", default="omit", help="First paired repeat seed, or omit for all models.")
        if mode == "run":
            sub.add_argument("--show-report", action="store_true", help="Print the decision report upon completion.")
    sub = cmd.add_parser("report")
    sub.add_argument("directory", type=Path, help="Existing run directory beneath reports/")
    args = cli.parse_args(argv)
    if args.command == "report":
        path = args.directory.resolve()
        if not path.is_relative_to(REPORTS.resolve()):
            raise ValueError("Select an existing run within this project's reports folder.")
        render(path)
        print(path / "REPORT.md")
        return
    settings = {"repeats": args.repeats, "max_tokens": args.max_tokens,
                "temperature": number_or_omit(args.temperature, float), "seed": number_or_omit(args.seed, int)}
    t, seed = settings["temperature"], settings["seed"]
    if not 1 <= args.max_tokens <= 32768 or (t is not None and (not math.isfinite(t) or not 0 <= t <= 2)):
        raise ValueError("Use a positive token cap up to 32768 and temperature 0–2 or omit.")
    if seed is not None and not 0 <= seed <= 2**31 - args.repeats:
        raise ValueError("Choose a nonnegative seed that fits all repeats in a signed 32-bit integer.")
    profiles = load_profiles(read_json(args.policy) if args.policy else None, args.provider,
                             credentials=args.command == "run")
    if args.command == "run":
        dest = run(profiles, settings, verbose=not args.show_report)
        print(dest / "REPORT.md")
        if args.show_report:
            print((dest / "REPORT.md").read_text(encoding="utf-8"))
    else:
        for p in profiles:
            request_body(p, "preflight", None, controls_for(settings, 1))
            count = args.repeats * sum(eligible(p, task) for task in TASKS)
            print(f"{p['id']}  {p['model']}  {p['protocol']}  {count} planned calls")
        print(f"{len(profiles)} saved providers; {len(TASKS)} tasks; {args.repeats} paired repeats. No network calls.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(str(error))
