"""Token use and cost of a chat: per run, per model, and the total of the conversation.

claude.exe ends each run with a `result` line whose `modelUsage` gives, per model, the tokens and a cost computed
with Claude prices. That cost is right for the Claude providers only. For the others (OpenRouter, Gemini) the cost
comes from the prices the user sets in Settings (USD per 1M tokens), stored per provider:

  prices.<provider id>   JSON {"<model id>": {"in": 3.0, "out": 15.0}, "*": {...}}   "*" = any other model

Cache tokens (read and written) are counted as input tokens at the input price for those providers.
A model without a price has cost None ("price not set"), never a guessed one.
"""
import json

from app import config

DEFAULT = "*"


# ---------- prices ----------
def _num(v) -> float | None:
    try:
        f = float(str(v).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    return f if f >= 0 else None


def prices(pid: str) -> dict[str, dict]:
    try:
        data = json.loads(config.Settings().get(f"prices.{pid}") or "{}")
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for model, p in data.items():
        if isinstance(p, dict):
            i, o = _num(p.get("in")), _num(p.get("out"))
            if i is not None or o is not None:
                out[str(model)] = {"in": i, "out": o}
    return out


def set_price(pid: str, model: str, price_in: str, price_out: str) -> str:
    """Saves (or with both empty, removes) the price of one model. Returns an error text or ""."""
    model = (model or "").strip() or DEFAULT
    if len(model) > 200:
        return "This is not a model id."
    vals = []
    for v in (price_in, price_out):
        v = (v or "").strip()
        if not v:
            vals.append(None)
            continue
        n = _num(v)
        if n is None:
            return "Enter a price of 0 or more, in USD per 1M tokens (e.g. 1.25)."
        vals.append(n)
    data = prices(pid)
    if vals == [None, None]:
        data.pop(model, None)
    else:
        data[model] = {"in": vals[0], "out": vals[1]}
    config.Settings().set(f"prices.{pid}", json.dumps(data))
    return ""


def price_for(table: dict[str, dict], model: str) -> dict | None:
    if model in table:
        return table[model]
    low = model.lower()
    for k, v in table.items():
        if k.lower() == low or (k != DEFAULT and low.endswith("/" + k.lower())):
            return v
    return table.get(DEFAULT)


# Built-in prices of the Claude models (USD per 1M tokens, Anthropic list prices), by family, newest first.
# Used for the Claude providers when the user set no price; cache tokens are counted as input (an upper bound).
CLAUDE_PRICES = [("opus-5-5", 4.0, 20.0), ("opus-5", 5.0, 25.0), ("opus-4", 5.0, 25.0), ("opus", 4.0, 20.0),
                 ("sonnet-5", 2.0, 10.0), ("sonnet-4", 3.0, 15.0), ("sonnet", 2.0, 10.0),
                 ("haiku-5", 0.10, 0.50), ("haiku-4", 1.0, 5.0), ("haiku", 0.10, 0.50),
                 ("fable-5-2", 8.0, 40.0), ("fable", 10.0, 50.0), ("mythos-5-2", 8.0, 40.0), ("mythos", 10.0, 50.0)]
CLAUDE_PROVIDERS = ("claude_sub", "anthropic")
TAG = "pbia:"
PROVIDER_LABELS: dict[str, str] = {}   # filled by app.providers


def default_price(pid: str, model: str) -> dict | None:
    if pid not in CLAUDE_PROVIDERS:
        return None
    low = (model or "sonnet").lower()
    for key, i, o in CLAUDE_PRICES:
        if key in low:
            return {"in": i, "out": o}
    return None


def split_model(pid: str, model: str, roles: dict | None = None) -> tuple[str, str]:
    """(provider, model) of a model string: a tag `pbia:<pid>:<model>` names its provider, a role tag
    `pbia:role:<role>` is looked up in the roles of the run; anything else belongs to the provider of the run."""
    if (model or "").startswith(TAG):
        p, _, m = model[len(TAG):].partition(":")
        if p == "role" and roles and m in roles:
            return tuple(roles[m])
        if p and p != "role":
            return p, m or ""
    return pid, model


# ---------- one run ----------
TOKENS = ("input", "output", "cacheRead", "cacheWrite")


def _rows(result: dict) -> list[dict]:
    """Per-model tokens and Claude-priced cost of one run, from claude.exe's `result` line."""
    out = []
    mu = result.get("modelUsage")
    if isinstance(mu, dict) and mu:
        for model, u in mu.items():
            if isinstance(u, dict):
                out.append({"model": str(model), "raw_model": str(model), "input": int(u.get("inputTokens") or 0),
                            "output": int(u.get("outputTokens") or 0),
                            "cacheRead": int(u.get("cacheReadInputTokens") or 0),
                            "cacheWrite": int(u.get("cacheCreationInputTokens") or 0),
                            "cost": float(u.get("costUSD") or 0)})
    else:   # older claude.exe: one total, without the model
        u = result.get("usage") or {}
        out.append({"model": "model", "raw_model": "model", "input": int(u.get("input_tokens") or 0),
                    "output": int(u.get("output_tokens") or 0),
                    "cacheRead": int(u.get("cache_read_input_tokens") or 0),
                    "cacheWrite": int(u.get("cache_creation_input_tokens") or 0),
                    "cost": float(result.get("total_cost_usd") or 0)})
    return [m for m in out if any(m[k] for k in TOKENS)]


def _price(rows: list[dict], pid: str, cost_known: bool, roles: dict | None = None) -> list[dict]:
    """Sets provider, model, cost and priced ("claude" | "user" | "default" | "") on each row.
    claude.exe's own cost is kept only for an untagged model of a Claude provider (it prices by model name).
    A tagged model (team role) or another provider is priced with the user's prices, then the built-in Claude
    prices. Without a price, cost is None."""
    tables: dict[str, dict] = {}
    for m in rows:
        raw = str(m.get("raw_model") or m["model"])
        rp, rm = split_model(pid, raw, roles or m.get("roles"))
        m["pid"], m["provider"], m["model"] = rp, PROVIDER_LABELS.get(rp, rp), rm or "(default model)"
        if cost_known and not raw.startswith(TAG):
            m["priced"] = "claude"
            continue
        if rp not in tables:
            tables[rp] = prices(rp)
        own = price_for(tables[rp], rm)
        p = own or default_price(rp, rm)
        if not p:
            m["cost"], m["priced"] = None, ""
            continue
        tin = m["input"] + m["cacheRead"] + m["cacheWrite"]
        m["cost"] = (tin * (p["in"] or 0) + m["output"] * (p["out"] or 0)) / 1_000_000
        m["priced"] = "user" if own else "default"
    return rows


def run_usage(result: dict, pid: str, cost_known: bool, roles: dict | None = None) -> list[dict]:
    """[{model, input, output, cacheRead, cacheWrite, cost (float | None), priced}] of one run."""
    return _price(_rows(result), pid, cost_known, roles)


def summary(models: list[dict]) -> dict:
    """Totals of per-model rows. cost is None when no row has a price; `unpriced` lists the models without one."""
    tot = {k: 0 for k in TOKENS}
    cost, unpriced = None, []
    for m in models:
        for k in TOKENS:
            tot[k] += m[k]
        if m["cost"] is None:
            unpriced.append(m["model"])
        else:
            cost = (cost or 0) + m["cost"]
    return {**tot, "cost": cost, "unpriced": sorted(set(unpriced)), "models": models}


# ---------- a whole chat ----------
class ChatUsage:
    """Sum of the runs of one conversation, by provider and model.

    Tokens are summed; models of providers without a known cost are priced when shown, with the current prices,
    so a price set after a run also applies to it."""

    def __init__(self):
        self.runs = 0
        self._rows: dict[tuple[str, str], dict] = {}

    def add(self, pid: str, provider_label: str, cost_known: bool, result: dict,
            roles: dict | None = None) -> list[dict]:
        """Adds one run (claude.exe's `result` line, or the router's meter in the same shape). Returns that run's
        priced rows. Role tags are resolved now, with the roles of that run."""
        self.runs += 1
        rows = _rows(result)
        for m in rows:
            rp, rm = split_model(pid, m["raw_model"], roles)
            key = (rp, rm)
            row = self._rows.setdefault(key, {
                "run_pid": pid, "known": cost_known, "model": rm, "raw_model": m["raw_model"], "roles": dict(roles or {}),
                **{k: 0 for k in TOKENS}, "cost": 0.0})
            for k in TOKENS:
                row[k] += m[k]
            row["cost"] += m["cost"]
        return _price([dict(m, roles=roles) for m in rows], pid, cost_known, roles)

    def to_dict(self) -> dict:
        rows = []
        for r in self._rows.values():
            row = {k: v for k, v in r.items() if k not in ("known", "run_pid")}
            rows.append(_price([row], r["run_pid"], r["known"])[0])
        rows.sort(key=lambda r: -sum(r[k] for k in TOKENS))
        return {"runs": self.runs, **summary(rows)}
