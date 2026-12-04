"""Claude through an Anthropic API key (console.anthropic.com), billed per token."""
from app.providers.base import Provider, http_json

ALIASES = [{"id": "", "label": "Default"}, {"id": "opus", "label": "Opus (latest)"},
           {"id": "sonnet", "label": "Sonnet (latest)"}, {"id": "haiku", "label": "Haiku (latest)"}]


class AnthropicApi(Provider):
    id = "anthropic"
    label = "Claude API key"
    key_placeholder = "sk-ant-api03-…"
    key_prefix = "sk-ant-api"
    key_help = "An API key from console.anthropic.com. Requests are billed to that account."

    def env(self, key, model, fast_model, ctx):
        return {"ANTHROPIC_API_KEY": key}

    def fetch_models(self, key):
        data = http_json("https://api.anthropic.com/v1/models?limit=1000",
                         {"x-api-key": key, "anthropic-version": "2023-06-01"})
        found = [{"id": m["id"], "label": m.get("display_name") or m["id"], "vision": True}
                 for m in data.get("data") or [] if m.get("id")]
        return ALIASES + found
