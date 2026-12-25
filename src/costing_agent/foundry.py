"""One call to the language model on the company's own Azure AI Foundry resource, with a monthly spending cap.

Settings in the git-ignored .env: AZURE_FOUNDRY_ENDPOINT, AZURE_FOUNDRY_KEY, AZURE_FOUNDRY_DEPLOYMENT, and
optionally AZURE_FOUNDRY_MONTHLY_CAP_USD (default 25). Azure budgets only send e-mails, so the cap lives here:
the worst case of a call is booked in data/interim/foundry_spend.csv BEFORE it is sent (refused above the cap) and
corrected to the real token count afterwards. Answers are kept in data/interim/foundry/<sha256 of the request>.json:
the same question never costs twice.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import threading
import time
from datetime import date
from pathlib import Path

from .azure_di import SpendingCapReached, spent_this_month

CACHE = Path("data/interim/foundry")
LEDGER = Path("data/interim/foundry_spend.csv")
DEFAULT_CAP_USD = 25.0
PRICE = {"gpt-5.4-mini": (0.75, 4.50)}        # USD per 1M tokens in / out, Global Standard, Dec 2026
_LOCK = threading.Lock()


def settings(env_file: Path | None = None) -> dict[str, str]:
    vals: dict[str, str] = {}
    path = env_file or Path(".env")
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*(AZURE_FOUNDRY_\w+)\s*=\s*(.*?)\s*$", line)
            if m:
                vals[m.group(1)] = m.group(2).strip("\"'")
    vals.update({k: v for k, v in os.environ.items() if k.startswith("AZURE_FOUNDRY_") and v})
    from .cloud_auth import use_identity
    need = ("AZURE_FOUNDRY_ENDPOINT", "AZURE_FOUNDRY_DEPLOYMENT") + (() if use_identity() else ("AZURE_FOUNDRY_KEY",))
    missing = [k for k in need if not vals.get(k)]
    if missing:
        raise SystemExit(f"missing {', '.join(missing)} in .env")
    return vals


def base_url(endpoint: str) -> str:
    """The project endpoint (.../api/projects/<name>) or the resource endpoint -> the resource's model API."""
    m = re.match(r"https://[\w.-]+\.azure\.com", endpoint.strip())
    if not m:
        raise SystemExit("AZURE_FOUNDRY_ENDPOINT must be an https://....azure.com address")
    return m.group(0) + "/openai/v1"


def _auth_header(cfg: dict) -> dict:
    """Key from .env, else a token of the managed identity (AZURE_USE_IDENTITY=1)."""
    if cfg.get("AZURE_FOUNDRY_KEY"):
        return {"api-key": cfg["AZURE_FOUNDRY_KEY"]}
    from .cloud_auth import COGNITIVE, bearer
    return {"Authorization": f"Bearer {bearer(COGNITIVE)}"}


def _price(model: str) -> tuple[float, float]:
    if model not in PRICE:
        raise SystemExit(f"no price known for {model}: add it to foundry.PRICE, or the cap cannot be kept")
    return PRICE[model]


def _write(usd: float, what: str, tokens: str, ledger: Path) -> None:
    new = not ledger.is_file()
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with open(ledger, "a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["date", "what", "tokens", "usd"])
        w.writerow([date.today().isoformat(), what, tokens, f"{usd:.6f}"])


def reserve(usd: float, cap: float, what: str, ledger: Path = LEDGER) -> None:
    with _LOCK:
        spent = spent_this_month(ledger)
        if spent + usd > cap:
            raise SpendingCapReached(f"AI cap: USD {spent:.2f} of {cap:.2f} used this month; this call could cost "
                                     f"{usd:.3f}; not sent")
        _write(usd, what + " (reserved)", "", ledger)


IMAGE_TOKENS_WORST = 6000      # booked per image before sending; a high-detail drawing page is about 1-3k


def ask(system: str, user: str, schema: dict, what: str, max_output: int = 6000, cache: Path = CACHE,
        ledger: Path = LEDGER, images: list[bytes] | None = None, effort: str = "low") -> tuple[dict, dict]:
    """(answer as a dict following the JSON schema, info: cached, usd, tokens).
    images: PNG pages sent with the text (drawings whose geometry carries no text)."""
    cfg = settings()
    model = cfg["AZURE_FOUNDRY_DEPLOYMENT"]
    content: str | list = user
    if images:
        import base64
        content = [{"type": "text", "text": user}] + [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(b).decode(),
                                                "detail": "high"}} for b in images]
    body = {"model": model, "max_completion_tokens": max_output, "reasoning_effort": effort,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "answer", "strict": True, "schema": schema}}}
    f = cache / (hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest() + ".json")
    if f.is_file():
        return json.loads(f.read_text(encoding="utf-8"))["answer"], {"cached": True, "usd": 0.0}
    p_in, p_out = _price(model)
    chars = len(system) + len(user) + len(json.dumps(schema))
    worst = ((chars / 2 + IMAGE_TOKENS_WORST * len(images or [])) * p_in
             + max_output * p_out) / 1e6                       # 2 characters a token: more than any real text
    reserve(worst, float(cfg.get("AZURE_FOUNDRY_MONTHLY_CAP_USD") or DEFAULT_CAP_USD), what, ledger)
    import requests
    sent = False
    try:
        for attempt in range(6):
            try:
                r = requests.post(base_url(cfg["AZURE_FOUNDRY_ENDPOINT"]) + "/chat/completions", json=body,
                                  timeout=180, headers=_auth_header(cfg))
            except requests.exceptions.ConnectionError:
                # the dropped call may still be billed: it stays booked at its worst case, the retry books its own
                if attempt == 5:
                    raise
                reserve(worst, float(cfg.get("AZURE_FOUNDRY_MONTHLY_CAP_USD") or DEFAULT_CAP_USD),
                        what + " (retry after a dropped connection)", ledger)
                time.sleep(5 * 2 ** attempt)
                continue
            if r.status_code == 429 or r.status_code >= 500:      # speed limit: wait as told, not billed
                time.sleep(min(float(r.headers.get("retry-after") or 5 * 2 ** attempt), 65))
                continue
            break
        if r.status_code != 200:
            raise RuntimeError(f"model call failed: {r.status_code} {r.text[:300]}")
        sent = True
        data = r.json()
    finally:
        if not sent and "r" in locals():              # answered with an error: not billed. No answer: keep it booked
            with _LOCK:
                _write(-worst, what + " (not billed)", "", ledger)
    u = data.get("usage") or {}
    usd = (u.get("prompt_tokens", 0) * p_in + u.get("completion_tokens", 0) * p_out) / 1e6
    with _LOCK:
        _write(usd - worst, what + " (actual)", f"{u.get('prompt_tokens')}+{u.get('completion_tokens')}", ledger)
    ch = data["choices"][0]
    if ch.get("finish_reason") != "stop" or not ch["message"].get("content"):
        raise RuntimeError(f"incomplete answer ({ch.get('finish_reason')})")
    answer = json.loads(ch["message"]["content"])
    cache.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"answer": answer, "usage": u, "what": what}, ensure_ascii=False), encoding="utf-8")
    return answer, {"cached": False, "usd": usd, "tokens": u}
