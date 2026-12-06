import base64
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

BENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BENCH))
from battery import TASKS, digest, fixture
from providers import decoded, load_profiles, price, read_json, request_body, usage_data, wire_bytes
from pricing import parse_tariff, tariff_tier
from report import decision, summarize
from run import run, schedule
from scoring import score


SETTINGS = {"max_tokens": 1024, "temperature": 0, "seed": None, "repeats": 3}
ANSWERS = {
    "code-audit": {"findings": [
        {"line": 5, "replacement": "if not start <= time < end:", "impact": "A reading at end leaks in."},
        {"line": 7, "replacement": "if reading is None:", "impact": "A legitimate zero is dropped."},
        {"line": 11, "replacement": "return total / count if count else None", "impact": "Unrelated rows dilute the mean."}]},
    "long-context": {"route": "Copper", "shards": 11, "owner": "Bo", "decision": "HOLD",
                     "gate": "until the signed seal arrives", "handoff": "16:40 HKT",
                     "evidence": dict(route="E002", shards="E083", owner="E083", decision="E142", gate="E142", handoff="E142")},
    "vision": dict(blocker="R-819", stage="Seal", failed_checks=3, last_good="14:12", watch="R-268"),
    "cantonese": "Atlas 嘅 dry run 搞掂咗。live rollout 仲要等 May 批先可以開始。阿朗，麻煩星期四 16:30 HKT 前將 rollback log 放喺 #ops-handoff。",
    "extraction": {"expenses": [dict(id=id_, owner=owner, currency=ccy, minor_units=units, status=status)
                                  for id_, owner, ccy, units, status in [
                                      ("E-41", "阿健", "HKD", 10205, "submitted"), ("E-52", "Mina", "JPY", 1240, "submitted"),
                                      ("E-66", None, "USD", 1809, "pending"), ("E-90", "阿晴", "HKD", 0, "submitted")]]},
}


def answer(task):
    return ANSWERS[task] if task == "cantonese" else json.dumps(ANSWERS[task], ensure_ascii=False)


def profile(id_="a", base="https://example.invalid/v1", protocol="chat"):
    return dict(id=id_, model=id_, name=id_, base_url=base, protocol=protocol)


class Scores(unittest.TestCase):
    def test_reference_and_blank(self):
        for task in TASKS:
            with self.subTest(task=task):
                self.assertEqual(score(task, answer(task))["auto"], 100)
                self.assertEqual(score(task, "")["auto"], 0)

    def test_malformed_or_duplicate_json(self):
        self.assertEqual(score("vision", '```json\n' + answer("vision") + '\n```')["auto"], 0)
        self.assertEqual(score("vision", '{"blocker":"R-819","blocker":"R-268"}')["auto"], 0)
        self.assertEqual(score("vision", '{"failed_checks":true}')["auto"], 0)

    def test_false_finding_and_unsafe_code(self):
        data = json.loads(answer("code-audit"))
        data["findings"][0]["replacement"] = "if arbitrary_function():"
        data["findings"].append({"line": 2, "replacement": "total = 5"})
        pts = score("code-audit", json.dumps(data))
        self.assertEqual(pts["checks"]["line 5 repair passes cases"], 0)
        self.assertLess(pts["checks"]["finding precision"], 10)

    def test_wrong_value_cannot_earn_citation_credit(self):
        data = dict(ANSWERS["long-context"], shards=7, gate="no signed seal needed")
        self.assertEqual(score("long-context", json.dumps(data))["checks"]["shards citation"], 0)
        self.assertEqual(score("long-context", json.dumps(data))["checks"]["gate"], 0)

    def test_expense_types_duplicates_and_missing_null(self):
        data = json.loads(answer("extraction"))
        data["expenses"][3]["minor_units"] = False
        del data["expenses"][2]["owner"]
        data["expenses"].append(data["expenses"][0])
        metrics = score("extraction", json.dumps(data))["checks"]
        self.assertEqual(metrics["E-41 fields"], 0)
        self.assertEqual(metrics["E-66 fields"], 15)
        self.assertEqual(metrics["E-90 fields"], 15)
        self.assertEqual(metrics["import schema"], 0)

    def test_writing_markers_do_not_certify_a_contradiction(self):
        fake = "Atlas dry run 未完成。May 話 live rollout 已經開始咗。"
        pts = score("cantonese", fake)["checks"]
        self.assertEqual(pts["dry run complete"], 0)
        self.assertEqual(pts["approval gate wording"], 0)


class Accounting(unittest.TestCase):
    def test_controls_and_same_image_bytes(self):
        prompt, png = fixture("vision")
        chat = request_body(profile(), prompt, png, SETTINGS)
        native = request_body(profile(protocol="messages"), prompt, png, SETTINGS)
        left, right = chat["messages"][0]["content"], native["messages"][0]["content"]
        self.assertEqual(left[0], right[0])
        self.assertEqual(base64.b64decode(left[1]["image_url"]["url"].split(",")[1]), png)
        self.assertEqual(base64.b64decode(right[1]["source"]["data"]), png)
        self.assertNotIn("seed", chat)
        self.assertEqual(request_body(profile(), "hi", None, dict(SETTINGS, seed=0))["seed"], 0)
        with self.assertRaises(ValueError):
            request_body(profile(protocol="messages"), prompt, png, dict(SETTINGS, seed=1))

    def test_symmetric_blocks_and_seed_schedule(self):
        ps = [profile("a"), profile("b")]
        slots = list(schedule(ps, SETTINGS))
        self.assertEqual(len(slots), 30)
        self.assertEqual(len({(r, t, p["id"]) for r, t, p in slots}), 30)
        self.assertEqual([p["id"] for _, _, p in slots[:4]], ["a", "b", "b", "a"])

    def test_native_usage_and_incomplete_output(self):
        p = profile(protocol="messages")
        u = dict(input_tokens=10, output_tokens=5, cache_read_input_tokens=40, cache_creation_input_tokens=7)
        b = dict(model="a", usage=u, stop_reason="max_tokens", content=[{"type":"text","text":"partial"}])
        rec = decoded(p, b, False, "2026-12-01")
        self.assertEqual(rec["tokens"], dict(input=57, cached=40, written=7, output=5))
        self.assertEqual(rec["status"], "incomplete")
        self.assertIsNone(rec["cost_usd"])
        self.assertEqual(decoded(p, dict(b, stop_reason="refusal"), False, "2026-12-01")["status"], "refused")
        self.assertEqual(decoded(p, dict(b, stop_reason="end_turn", content=[]), False, "2026-12-01")["status"], "incomplete")

    def test_fresh_flat_rate_and_unknown_cache(self):
        p = profile()
        p["rates"] = dict(verified_on="2026-12-01", input=1, output=4, cached_input=.2)
        counts = dict(input=100, output=10, cached=25, written=0)
        calc = lambda day, c, m="a", img=False: price(p, {}, c, m, img, day)[0]
        self.assertAlmostEqual(calc("2026-12-01", counts), .00012)
        self.assertIsNone(calc("2026-12-02", counts))
        self.assertIsNone(calc("2026-12-01", counts, "unpriced"))
        self.assertIsNone(calc("2026-12-01", counts, img=True))
        self.assertIsNone(calc("2026-12-01", dict(counts, cached=None)))
        self.assertIsNone(calc("2026-12-01", dict(counts, written=2)))
        self.assertIsNone(calc("2026-12-01", dict(counts, input=None)))
        self.assertIsNone(calc("2026-12-01", dict(counts, cached=101)))

    def test_openrouter_reported_cost_zero_and_byok(self):
        p = profile(base="https://openrouter.ai/api/v1")
        self.assertEqual(price(p, {"cost":0}, {}, "a", False, "2026-12-01")[0], 0)
        self.assertIsNone(price(p, {"cost":0,"is_byok":True}, {}, "a", False, "2026-12-01")[0])
        self.assertIsNone(price(profile(), {"cost":0}, {}, "a", False, "2026-12-01")[0])

    def test_deepseek_tariff_date_cache_and_boundary(self):
        p = profile("deepseek-flash", "https://api.deepseek.com/anthropic", "messages")
        counts = usage_data(p, dict(input_tokens=80, cache_read_input_tokens=20, cache_creation_input_tokens=0, output_tokens=10))
        def estimate(h1, h2, day=1):
            times = tuple(datetime(2026, 12, day, h, tzinfo=timezone.utc) for h in (h1, h2))
            return price(p, {}, counts, p["model"], False, times[0].date().isoformat(), times)[0]
        self.assertAlmostEqual(estimate(8,9), (80*.3+20*.006+10*1.2)/1e6)
        self.assertAlmostEqual(estimate(11,12), estimate(8,9)/2)
        self.assertIsNone(estimate(9,10))
        self.assertIsNone(estimate(8,9,2))
        self.assertIsNone(usage_data(p, {"input_tokens":10,"output_tokens":4})["input"])

    def test_public_price_refresh_rejects_unrecognised_tariff(self):
        ref = read_json(BENCH / "deepseek-prices.json")
        schedule_text = ("Peak hours are 01:00 - 04:00 and 06:00 - 10:00 UTC, Monday through Friday, "
                         "excluding Chinese public holidays.")
        def row(*cells):
            return "<tr>" + "".join(f"<td>{s}</td>" for s in cells) + "</tr>"
        page = "<table>" + row("MODEL","deepseek-flash (1)") + row("MODEL VERSION","Flash-1017")
        for field in ("1M INPUT TOKENS (CACHE HIT)", "1M INPUT TOKENS (CACHE MISS)", "1M OUTPUT TOKENS"):
            page += row(field, "OFF-PEAK","$0.25") + row("PEAK","$0.5")
        page += "</table>" + schedule_text
        when = datetime(2026,12,2,8,tzinfo=timezone.utc)
        card = parse_tariff(page,ref,when)
        self.assertEqual(card["verified_on"], "2026-12-02")
        self.assertEqual(card["models"]["deepseek-flash"]["peak"]["output"], .5)
        for invalid in (page.replace("Friday","Saturday"),page.replace("1M OUTPUT TOKENS","images"),page.replace("$0.5","TBD")):
            with self.assertRaises(ValueError):
                parse_tariff(invalid,ref,when)
        for day, result in ((datetime(2026,10,1,8,tzinfo=timezone.utc),"off_peak"),
                            (datetime(2026,12,5,8,tzinfo=timezone.utc),"off_peak"),
                            (datetime(2027,3,1,8,tzinfo=timezone.utc),None)):
            self.assertEqual(tariff_tier(dict(card,verified_on=day.date().isoformat()),day,day),result)

    def test_routing_floor_missing_cost_unrated_writing_and_ties(self):
        best = {"complete":True,"ok":3,"stable":True,"mean":90,"per_point":.0001}
        low = dict(best, mean=70, per_point=.00001)
        self.assertIn("A has the lowest", decision([("A",best),("B",low)],3,"vision",False))
        self.assertIn("Tied", decision([("A",best),("B",dict(best))],3,"vision",False))
        self.assertIn("unknown cost", decision([("A",best),("B",dict(best,per_point=None))],3,"vision",False))
        self.assertIn("blind language", decision([("A",best)],3,"cantonese",False))

    def test_ratio_uses_sums_and_withholds_unknown_spend(self):
        rows = [dict(status="ok", blind_id=str(i), auto=q, cost_usd=c, returned_model="m", latency_ms=10)
                for i,(q,c) in enumerate(((100,.04),(50,.02),(90,.012)))]
        data = summarize(rows, 3, {}, False)
        self.assertAlmostEqual(data["per_point"], .072/240)
        self.assertGreater(data["sd"], 0)
        rows[-1].update(status="http_error", auto=0, cost_usd=None)
        data = summarize(rows, 3, {}, False)
        self.assertEqual(data["mean"], 50)
        self.assertIsNone(data["per_point"])
        self.assertIn("Hold", decision([("m",data)],3,"vision",False))
        self.assertIsNone(summarize(rows[:2], 3, {}, False)["per_point"])


class LocalRun(unittest.TestCase):
    def setUp(self):
        # Tests use a project-local directory under ignored build output.
        base = BENCH.parent / "src-tauri/target"
        base.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)

    def test_desktop_selection_cannot_redirect_a_saved_key(self):
        cfg = self.work / "providers.json"
        p = dict(profile(), api_key="mock-credential", price_input=999, price_output=999)
        cfg.write_text(json.dumps([p]), encoding="utf-8")
        with patch("providers.store_path",return_value=cfg):
            self.assertNotIn("_key", load_profiles()[0])
            self.assertNotIn("rates", load_profiles()[0])
            self.assertEqual(load_profiles(selected=["a"],credentials=True)[0]["_key"], "mock-credential")
            with self.assertRaises(ValueError):
                load_profiles({"a":{"base_url":"https://different.invalid"}})
            with self.assertRaises(ValueError):
                load_profiles({"a":{"rates":{"base_url":p["base_url"],"model":"b","input":1,"output":2,
                                             "source":"https://example.invalid/prices","verified_on":"2026-12-01"}}})
            with self.assertRaises(ValueError):
                load_profiles(selected=["absent"])

    def test_socket_to_report_and_blind_rescore(self):
        texts = {fixture(t)[0]: t for t in TASKS}
        captured = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                if "synthetic-loopback-test" not in (self.headers.get("Authorization") or self.headers.get("x-api-key") or ""):
                    self.send_error(401)
                    return
                data = self.rfile.read(int(self.headers["Content-Length"]))
                body = json.loads(data)
                captured.append((self.path, data))
                content = body["messages"][0]["content"]
                prompt = content if isinstance(content,str) else content[0]["text"]
                text = answer(texts[prompt])
                if self.path == "/anthropic/v1/messages":
                    response = dict(model=body["model"], stop_reason="end_turn", usage={"input_tokens":9,"output_tokens":5},
                                    content=[{"type":"text","text":text}])
                else:
                    response = dict(model=body["model"], usage={"prompt_tokens":9,"completion_tokens":5},
                                    choices=[{"message":{"content":text},"finish_reason":"stop"}])
                data = wire_bytes(response)
                self.send_response(200)
                self.send_header("Content-Length",str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def log_message(self, *_):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        checkout = self.work / "checkout"
        shutil.copytree(BENCH, checkout / "bench", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        appdata = self.work / "roaming"
        config = appdata / "dev.modelbench.app/providers.json"
        config.parent.mkdir(parents=True)
        models = [dict(p,api_key="synthetic-loopback-test") for p in (
            profile("alpha",base), profile("beta",base+"/anthropic","messages"))]
        config.write_text(json.dumps(models), encoding="utf-8")
        policy = self.work / "policy.json"
        today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        policy.write_text(json.dumps({"alpha":{"rates":{"base_url":base,"model":"alpha","input":1,"output":2,
            "source":"https://fixture.invalid/prices","verified_on":today,"image_in_input":True}}}),encoding="utf-8")
        cmd = [sys.executable,"-B",str(checkout / "bench/run.py")]
        env = dict(os.environ, APPDATA=str(appdata), PYTHONIOENCODING="utf-8")
        cli = subprocess.run([*cmd,"run","--show-report","--provider","alpha","--provider","beta","--policy",str(policy)],
                             cwd=checkout, env=env, capture_output=True, text=True, encoding="utf-8", check=True)
        dest = Path(cli.stdout.splitlines()[0]).parent
        self.assertTrue(dest.is_relative_to(checkout / "reports"))
        self.assertIn("# Cost per quality point", cli.stdout)
        self.assertEqual(len(captured), 30)
        rows = [read_json(p) for p in sorted((dest/"calls").glob("*.json"))]
        self.assertTrue(all(r["auto"] == 100 and r["status"] == "ok" for r in rows))
        self.assertTrue(all(abs(r["cost_usd"]-.000019) < 1e-12 for r in rows if r["provider_id"]=="alpha"))
        self.assertEqual([digest(raw) for _,raw in captured], [r["request_sha256"] for r in rows])
        for r in rows:
            self.assertEqual(digest((dest/"inputs"/(r["task"]+".txt")).read_bytes()),r["prompt_sha256"])
            self.assertEqual(digest((dest/"requests"/(r["request_sha256"]+".json")).read_bytes()), r["request_sha256"])
        self.assertEqual(len(list((dest/"requests").glob("*.json"))),10)
        self.assertIn("unknown cost", (dest/"REPORT.md").read_text(encoding="utf-8"))
        packet = read_json(dest/"blind-answers.json")
        self.assertFalse(any("provider" in entry or "model" in entry for entry in packet))
        template = read_json(dest/"manual-scores.json")
        for entry in template.values():
            entry["scores"] = [4,3,2]
        (dest/"manual-scores.json").write_text(json.dumps(template),encoding="utf-8")
        subprocess.run([*cmd,"report",str(dest)],cwd=checkout,env=env,capture_output=True,check=True)
        self.assertEqual(read_json(dest/"manual-scores.json"),template)
        self.assertIn("92.5", (dest/"REPORT.md").read_text(encoding="utf-8"))
        self.assertEqual(len(captured),30)

    def test_billing_failure_stops_shared_account_without_retries(self):
        calls = []
        def fail(*args):
            calls.append(1)
            return {"status":"http_error","http_status":402,"error":"billing_error"}
        ps = [dict(profile("a"),_key="test-secret-once"),dict(profile("b"),_key="test-secret-once")]
        with contextlib.redirect_stdout(io.StringIO()):
            dest = run(ps, SETTINGS, self.work, fail)
        self.assertEqual(len(calls),1)
        rows=[read_json(f) for f in (dest/"calls").glob("*.json")]
        self.assertEqual(sum(r["status"] == "skipped" for r in rows),29)
        self.assertNotIn("test-secret-once", (dest/"manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn("lowest USD", (dest/"REPORT.md").read_text(encoding="utf-8"))
