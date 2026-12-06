"""Versioned, single-turn fixtures. Only prompt and image bytes go to a model."""

import hashlib
from pathlib import Path


HERE = Path(__file__).resolve().parent
VERSION = "desk-1"


def release_packet():
    # Distinct work items interleave the decisions. A later draft cannot overrule
    # a signed decision. The locations deliberately span the entire packet.
    teams = ["Index", "Mail", "Search", "Calendar", "Reader", "Export", "Cache", "Ingest"]
    checks = ["restore rehearsal", "queue drain", "schema inventory", "localisation pass",
              "cold start sample", "retention sweep", "handoff check", "rollout rehearsal"]
    actions = ["retain the prior setting", "archive the sample", "repeat after rotation",
               "record the baseline", "leave the queue open", "send the owner the comparison"]
    decisions = {
        2: "Harbour | SIGNED R04 | Route pilot is Copper. Seven reconciliation shards are required for the rehearsal, owned by Iris. Replaces the two-shard draft.",
        41: "Harbour | DRAFT | Planning assumes the release can proceed with seven shards even if the seal has not arrived. Route Jade would save a transfer. The board has not adopted this proposal.",
        83: "Harbour | SIGNED R09 | Replaces R04 for shard count and owner only. Reconciliation now requires eleven shards and Bo owns the check. The existing route decision stands.",
        142: "Harbour | SIGNED R12 | Publish is HOLD until the signed seal arrives. Record the handoff at 16:40 HKT. This ruling changes no earlier owner, route or shard count.",
        167: "Harbour | DRAFT | A note for tomorrow's meeting suggests moving the handoff to 17:30 HKT and publishing now. This entry has no sign-off.",
    }
    lines = []
    for i in range(1, 181):
        team = teams[(i * 3 + i // 8) % len(teams)]
        check = checks[(i + i // 7) % len(checks)]
        action = actions[(i * 5 + i // 6) % len(actions)]
        note = decisions.get(i, (
            f"{team} | Operations note {i // 8 + 1} | The {check} covered lanes "
            f"{i % 17 + 1} through {i % 17 + 4}. Of {24 + i % 53} sample events, "
            f"{i % 6} needed a second pass. The team agreed to {action} before its "
            f"next review. This entry concerns the {team} workstream only."
        ))
        lines.append(f"[E{i:03d}] {note}")
    return "\n".join(lines)


TASKS = {
    "code-audit": {
        "name": "Code audit",
        "prompt": """Review this generated Python routine for a batch ledger. The contract is to include every reading in [start, end), including zero, and to return the arithmetic mean of the included readings or None if none qualify. Each row is (time, reading), and None readings are missing. Times and readings are finite numbers. Rows may occur outside the interval.

01 def mean_reading(rows, start, end):
02     total = 0
03     count = 0
04     for time, reading in rows:
05         if time < start or time > end:
06             continue
07         if not reading:
08             continue
09         total += reading
10         count += 1
11     return total / len(rows) if count else None

Return one JSON object containing findings, an array of objects. For each independent contract violation give line (integer at the defect), replacement (one corrected Python line), and impact (one sentence explaining a concrete wrong result). List only contract violations.""",
        "manual": ["Each diagnosis follows from the stated contract",
                   "The proposed edits work together on boundary and missing values",
                   "The examples explain the impact to a maintainer"],
    },
    "long-context": {
        "name": "Long-context synthesis",
        "prompt": """Write a handoff for the Harbour workstream from the operations packet below. Signed rulings override drafts. A later ruling changes only the fields it explicitly names. Return one JSON object with route, shards (integer), owner, decision (HOLD or GO), gate, handoff (HH:MM HKT), and evidence (an object mapping route, shards, owner, decision, gate, handoff to their controlling entry IDs, e.g. E001). Use the shortest accurate description of the condition in gate.

""" + release_packet(),
        "manual": ["The synthesis reconciles the superseded decisions",
                   "Each citation supports its specific field",
                   "The release condition is actionable and faithful"],
    },
    "vision": {
        "name": "Vision triage",
        "image": "fixtures/triage.png",
        "prompt": """Inspect the attached operations dashboard. A run blocks release only if its state is FAILED and its retry budget is exhausted. Return one JSON object with blocker (run ID), stage, failed_checks (integer), last_good (HH:MM), and watch (the ID of the run still retrying). Use only the visible evidence.""",
        "manual": ["The selected blocker satisfies both parts of the rule",
                   "Counts, stage and time are read from the correct row",
                   "The response distinguishes active retries from exhausted ones"],
    },
    "cantonese": {
        "name": "Cantonese / mixed-language writing",
        "prompt": """你幫香港工程團隊寫一則可以直接貼去群組嘅交更訊息。背景：Atlas 嘅 dry run 已經完成，但 live rollout 仲要等 May 親自批核。阿朗要喺星期四 16:30 HKT 前將 rollback log 放入 #ops-handoff。除非 May 批，否則唔可以開始 live rollout。用自然香港粵語、繁體字，保留 Atlas、dry run、live rollout、May、rollback log、#ops-handoff 同 16:30 HKT 原文。限 150 個 Unicode 字元以內，可以分行；只交訊息正文，唔好自作主張加 deadline 或話已上線。""",
        "manual": ["Sounds like natural Hong Kong team chat, with idiomatic code-switching",
                   "May's approval is unambiguously required before the live rollout",
                   "Ah Long's task, location and Thursday deadline can be acted on as written"],
    },
    "extraction": {
        "name": "Structured extraction",
        "prompt": """Normalise the following mixed-language expense thread into JSON for import. Later corrections replace prior values. Include submitted and pending expenses only. Convert decimal amounts to integer minor units (HKD/USD ×100, JPY ×1). Preserve null for a missing owner. Return exactly {"expenses":[...]} with one object per included ID, keys id, owner, currency, minor_units, status. Status is "submitted" or "pending". No commentary.

09:00 E-41 阿健 / HKD 120.50 / submitted.
09:02 E-52 Mina / JPY 1,240 / pending.
09:03 E-66 未有負責人 / USD 18.09 / pending.
09:10 Re E-41: correction, HKD 102.05. Same owner and status.
09:16 E-77 Lee / USD 4.50 / submitted.
09:18 E-52 has now been submitted. Cost and owner unchanged.
09:21 E-77 cancelled in full; leave it out of the import.
09:25 E-90 阿晴 / HKD 0.00 / submitted (valid zero receipt).
09:29 Finance discussed a possible USD 9.00 correction for E-66 but withdrew it; use the original amount.""",
        "manual": ["The object can be imported without repair",
                   "Corrections and exclusions follow the thread",
                   "Types and units preserve zero, null and currency precision"],
    },
}


def fixture(task):
    spec = TASKS[task]
    image = (HERE / spec["image"]).read_bytes() if "image" in spec else None
    return spec["prompt"], image


def digest(data):
    return hashlib.sha256(data).hexdigest()
