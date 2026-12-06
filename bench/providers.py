"""One request per slot, with read-only access to the desktop provider store."""

import base64
import ctypes
import json
import math
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from pricing import tariff_tier

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def store_path():
    return Path(os.environ["APPDATA"]) / "dev.modelbench.app" / "providers.json" if os.getenv("APPDATA") else None


def windows_key(ident):
    # keyring 3's windows-native backend uses a generic UTF-16 credential.
    if os.name != "nt":
        return None
    from ctypes import wintypes as w

    class Credential(ctypes.Structure):
        _fields_ = [("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR),
                    ("Comment", w.LPWSTR), ("LastWritten", w.FILETIME), ("Size", w.DWORD),
                    ("Blob", ctypes.c_void_p), ("Persist", w.DWORD), ("AttributeCount", w.DWORD),
                    ("Attributes", ctypes.c_void_p), ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR)]

    api = ctypes.WinDLL("Advapi32", use_last_error=True)
    ptr = ctypes.POINTER(Credential)()
    api.CredReadW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.POINTER(type(ptr))]
    api.CredReadW.restype = w.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    if not api.CredReadW(f"{ident}.dev.modelbench.app", 1, 0, ctypes.byref(ptr)):
        if ctypes.get_last_error() == 1168:  # ERROR_NOT_FOUND (keyless local endpoint is valid)
            return None
        raise OSError("could not read the saved Model Bench credential")
    try:
        return ctypes.string_at(ptr.contents.Blob, ptr.contents.Size).decode("utf-16-le")
    finally:
        api.CredFree(ptr)


def amount(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def tokens(value):
    return value if type(value) is int and value >= 0 else None


def direct_deepseek(p):
    return p["base_url"].rstrip("/") in {
        "https://api.deepseek.com", "https://api.deepseek.com/v1",
        "https://api.deepseek.com/anthropic", "https://api.deepseek.com/anthropic/v1"}


def validate_profile(p):
    if not isinstance(p, dict) or any(not isinstance(p.get(k), str) or not p[k].strip()
                                      for k in ("id", "model", "base_url")):
        raise ValueError("Each profile needs a nonempty id, model and base_url.")
    url = urlsplit(p["base_url"])
    if (url.scheme not in ("https", "http") or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment):
        raise ValueError("Use an HTTP(S) base URL without credentials, query or fragment.")
    if p.get("protocol", "chat") not in ("chat", "messages"):
        raise ValueError("protocol must be chat or messages")
    if p.get("token_limit_field", "max_tokens") not in ("max_tokens", "max_completion_tokens"):
        raise ValueError("Unrecognised token limit field")
    if "vision" in p and type(p["vision"]) is not bool:
        raise ValueError("vision must be true or false")
    rates = p.get("rates")
    if rates is not None:
        if not isinstance(rates, dict) or not all(amount(rates.get(k)) for k in ("input", "output")):
            raise ValueError("A flat USD rate card needs nonnegative input and output rates per million.")
        if not isinstance(rates.get("source"), str) or not rates["source"].startswith("https://"):
            raise ValueError("Specify the provider's HTTPS price source.")
        allowed = {"model", "base_url", "source", "verified_on", "input", "output", "cached_input",
                   "cache_write", "returned_models", "image_in_input"}
        if set(rates) - allowed:
            raise ValueError("Unexpected rate-card field.")
        date.fromisoformat(rates["verified_on"])
        if rates.get("model") != p["model"] or rates.get("base_url") != p["base_url"].rstrip("/"):
            raise ValueError("Rate card model and base_url must match the saved provider.")
        for k in ("cached_input", "cache_write"):
            if k in rates and not amount(rates[k]):
                raise ValueError(f"Invalid {k} rate")
        if "returned_models" in rates and not (
                isinstance(rates["returned_models"], list) and all(isinstance(x, str) for x in rates["returned_models"])):
            raise ValueError("returned_models must list covered model IDs")
        if "image_in_input" in rates and type(rates["image_in_input"]) is not bool:
            raise ValueError("image_in_input must be true or false")
    return p


def load_profiles(policy=None, selected=None, credentials=False):
    saved = store_path()
    raw = saved.read_text(encoding="utf-8-sig") if saved and saved.exists() else ""
    entries = json.loads(raw) if raw.strip() else []
    if not isinstance(entries, list):
        raise ValueError("Expected a JSON array of provider profiles.")
    if policy is not None and (not isinstance(policy, dict) or set(policy) - {e["id"] for e in entries}):
        raise ValueError("A policy must be keyed by existing desktop provider IDs.")
    profiles = []
    for entry in entries:
        # Never import the desktop's undated manual prices for quota decisions.
        p = {k: entry[k] for k in ("id", "model", "name", "base_url")}
        # Policies describe pricing/capability only. They cannot move a saved
        # key to a new endpoint or model.
        options = (policy or {}).get(p["id"], {})
        if not isinstance(options, dict) or set(options) - {"vision", "rates", "token_limit_field"}:
            raise ValueError("Policy accepts only vision, rates and token_limit_field.")
        p.update(options)
        base_path = urlsplit(p["base_url"]).path.rstrip("/")
        p["protocol"] = "messages" if base_path.endswith(("/anthropic", "/anthropic/v1")) else "chat"
        validate_profile(p)
        if selected and p["id"] not in selected:
            continue
        p = {k: v for k, v in p.items() if k in (
            "id", "model", "name", "base_url", "protocol", "vision", "rates", "token_limit_field")}
        p["base_url"] = p["base_url"].rstrip("/")
        p.setdefault("protocol", "chat")
        if direct_deepseek(p) and p["model"] == "deepseek-v4-pro":
            p["vision"] = False
        if credentials:
            p["_key"] = entry.get("api_key") or windows_key(p["id"])
        profiles.append(p)
    if len({p["id"] for p in profiles}) != len(profiles):
        raise ValueError("Provider IDs must be unique.")
    if selected and set(selected) - {p["id"] for p in profiles}:
        raise ValueError("Unknown saved provider ID.")
    return profiles


def request_body(p, prompt, image, controls):
    native = p["protocol"] == "messages"
    content = prompt
    if image:
        encoded = base64.b64encode(image).decode("ascii")
        img = ({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": encoded}}
               if native else {"type": "image_url", "image_url": {"url": "data:image/png;base64," + encoded}})
        content = [{"type": "text", "text": prompt}, img]
    body = {"model": p["model"], "messages": [{"role": "user", "content": content}], "stream": False}
    field = "max_tokens" if native else p.get("token_limit_field", "max_tokens")
    body[field] = controls["max_tokens"]
    if controls["temperature"] is not None:
        body["temperature"] = controls["temperature"]
    # DeepSeek fixes temperature at 1 in thinking mode. Disable thinking
    # explicitly on this provider for the battery's standard answering mode.
    if direct_deepseek(p):
        body["thinking"] = {"type": "disabled"}
    if controls["seed"] is not None:
        if native or direct_deepseek(p):
            raise ValueError("This endpoint has no supported seed control. Use --seed omit for this cohort.")
        body["seed"] = controls["seed"]
    return body


def wire_bytes(body):
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def usage_data(p, usage):
    usage = usage if isinstance(usage, dict) else {}
    if p["protocol"] == "messages":
        fresh = tokens(usage.get("input_tokens"))
        cache = tokens(usage.get("cache_read_input_tokens", None if direct_deepseek(p) else 0))
        written = tokens(usage.get("cache_creation_input_tokens", None if direct_deepseek(p) else 0))
        total = fresh + cache + written if None not in (fresh, cache, written) else None
        return {"input": total, "output": tokens(usage.get("output_tokens")), "cached": cache, "written": written}
    details = usage.get("prompt_tokens_details")
    details = details if isinstance(details, dict) else {}
    return {"input": tokens(usage.get("prompt_tokens")), "output": tokens(usage.get("completion_tokens")),
            "cached": tokens(details.get("cached_tokens", usage.get("prompt_cache_hit_tokens"))),
            "written": tokens(details.get("cache_write_tokens", 0))}


def price(p, usage, counts, returned, image, run_day, times=None):
    # OpenRouter documents usage.cost in USD credits. BYOK may be billed separately.
    router = p["base_url"] == "https://openrouter.ai/api/v1"
    if router and usage.get("is_byok") is True:
        return None, "BYOK upstream charge unverified"
    if router and amount(usage.get("cost")):
        return usage["cost"], "OpenRouter reported USD"
    rates = p.get("rates")
    basis = "verified flat rate × provider usage"
    if not rates and direct_deepseek(p) and times:
        card = p.get("_deepseek_card") or read_json(Path(__file__).with_name("deepseek-prices.json"))
        model = card["models"].get(p["model"])
        if model and all(t.date().isoformat() == card["verified_on"] for t in times):
            tier = tariff_tier(card, *times)
            if tier is None:
                return None, "tariff boundary or unverified holiday calendar"
            rates = dict(model[tier], verified_on=run_day, returned_models=[model["version"]],
                         image_in_input=p["model"] == "deepseek-flash")
            basis = "DeepSeek verified " + tier + " × provider usage"
    if not rates or rates["verified_on"] != run_day:
        return None, "no rate card verified for run date"
    if returned not in [p["model"], *rates.get("returned_models", [])]:
        return None, "returned model outside rate card"
    if image and rates.get("image_in_input") is not True:
        return None, "image pricing unverified"
    pin, pout, cached, written = (counts[k] for k in ("input", "output", "cached", "written"))
    if pin is None or pout is None:
        return None, "missing provider usage"
    if cached is None:
        if rates.get("cached_input", rates["input"]) != rates["input"]:
            return None, "cache breakdown missing"
        cached = 0
    if written is None or cached + written > pin or (written and "cache_write" not in rates):
        return None, "invalid or unpriced cache breakdown"
    usd = ((pin - cached - written) * rates["input"] + pout * rates["output"]
           + cached * rates.get("cached_input", rates["input"]) + written * rates.get("cache_write", 0)) / 1e6
    return usd, basis


def decoded(p, body, image, run_day, times=None):
    if not isinstance(body, dict) or body.get("error"):
        raise ValueError("provider returned an error envelope or invalid response")
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    counts = usage_data(p, usage)
    model = body.get("model") if isinstance(body.get("model"), str) else None
    usd, basis = price(p, usage, counts, model, image, run_day, times)
    if p["protocol"] == "messages":
        blocks = body.get("content") or []
        answer = "".join(b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text"
                         and isinstance(b.get("text"), str))
        finish = body.get("stop_reason")
        complete = finish in ("end_turn", "stop_sequence")
        refused = finish == "refusal"
    else:
        choices = body.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        msg = choice.get("message")
        msg = msg if isinstance(msg, dict) else {}
        answer = msg.get("content")
        if isinstance(answer, list):
            answer = "".join(b["text"] for b in answer if isinstance(b, dict) and b.get("type") == "text"
                             and isinstance(b.get("text"), str))
        answer = answer if isinstance(answer, str) else ""
        finish = choice.get("finish_reason")
        complete = finish == "stop"
        refused = bool(msg.get("refusal")) or finish == "content_filter"
    status = "ok" if complete and answer.strip() else "incomplete"
    if refused:
        status = "refused"
    return {"returned_model": model, "fingerprint": body.get("system_fingerprint"),
            "upstream_provider": body.get("provider"), "response_id": body.get("id"),
            "status": status, "finish_reason": finish, "answer": answer, "tokens": counts,
            "usage": usage, "cost_usd": usd, "cost_basis": basis}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def call(p, raw, image, run_day):
    native = p["protocol"] == "messages"
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if native:
        headers["anthropic-version"] = "2023-06-01"
    if p.get("_key"):
        if native:
            headers["x-api-key"] = p["_key"]
        else:
            headers["Authorization"] = "Bearer " + p["_key"]
    if native:
        url = p["base_url"] + ("/messages" if p["base_url"].endswith("/v1") else "/v1/messages")
    else:
        url = p["base_url"] + "/chat/completions"
    req = Request(url, raw, headers)
    started = datetime.now(timezone.utc)
    try:
        with build_opener(NoRedirect).open(req, timeout=120) as response:
            data = response.read(8 * 1024 * 1024 + 1)
            if len(data) > 8 * 1024 * 1024:
                raise ValueError("response exceeded 8 MiB")
            result = decoded(p, json.loads(data), image, run_day, (started, datetime.now(timezone.utc)))
            result["http_status"] = response.status
            return result
    except HTTPError as e:
        # Error bodies can echo auth headers or request data. Store only a
        # short machine-readable error code, never a provider's free text.
        try:
            err = json.loads(e.read(4096)).get("error", {})
            code = err.get("code") or err.get("type")
            code = code if isinstance(code, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", code) else None
            if p.get("_key") and code and p["_key"] in code:
                code = None
        except (ValueError, TypeError, AttributeError):
            code = None
        return {"status": "http_error", "http_status": e.code, "error": code or f"HTTP {e.code}"}
    except (URLError, TimeoutError, OSError) as e:
        return {"status": "transport_error", "error": type(getattr(e, "reason", e)).__name__}
    except (ValueError, TypeError, KeyError) as e:
        return {"status": "invalid_response", "error": type(e).__name__}
