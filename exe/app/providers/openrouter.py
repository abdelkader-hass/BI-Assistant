"""OpenRouter, through its Anthropic-compatible endpoint (claude.exe talks to it directly)."""
from app.providers.base import Provider, ProviderError, http_json, mapped_models

BASE = "https://openrouter.ai/api"


class OpenRouter(Provider):
    id = "openrouter"
    label = "OpenRouter"
    key_placeholder = "sk-or-v1-…"
    key_prefix = "sk-or-"
    key_help = "An API key from openrouter.ai/keys. Only models that support tools are listed."
    cost_known = False
    claude_models = False
    model_required = True
    note = ("The agents were written for Claude: with other models, building pages can be less reliable. "
            "Anthropic models (anthropic/…) work best.")

    def env(self, key, model, fast_model, ctx):
        env = {"ANTHROPIC_BASE_URL": BASE, "ANTHROPIC_AUTH_TOKEN": key,
               "ANTHROPIC_API_KEY": ""}   # must be set and empty, or claude.exe looks for an Anthropic key
        env.update(mapped_models(model, fast_model))
        return env

    def fetch_models(self, key):
        data = http_json(f"{BASE}/v1/models")
        out = []
        for m in data.get("data") or []:
            if "tools" not in (m.get("supported_parameters") or []):
                continue   # the agents cannot work without tool calls
            mods = ((m.get("architecture") or {}).get("input_modalities")) or []
            out.append({"id": m["id"], "label": m.get("name") or m["id"], "vision": "image" in mods})
        out.sort(key=lambda m: (not m["id"].startswith("anthropic/"), m["id"]))
        return out

    def check(self, key, ctx):
        if not key:
            return {"ok": False, "error": "No key saved."}
        try:
            d = (http_json(f"{BASE}/v1/key", {"Authorization": f"Bearer {key}"}).get("data")) or {}
        except ProviderError as e:
            return {"ok": False, "error": str(e)}
        left = d.get("limit_remaining")
        detail = "Key accepted" + (f" · {d['label']}" if d.get("label") else "")
        if left is not None:
            detail += f" · ${left:.2f} left"
        return {"ok": True, "detail": detail}
