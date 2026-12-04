"""What every provider must say: how claude.exe reaches it, and which models it has."""
import json
import urllib.error
import urllib.request

TIMEOUT = 25


def http_json(url: str, headers: dict | None = None, timeout: float = TIMEOUT) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "PBI-Assistant", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ProviderError(http_error_text(e)) from None
    except urllib.error.URLError as e:
        raise ProviderError(f"Cannot reach the provider: {e.reason}") from None


def http_error_text(e: "urllib.error.HTTPError") -> str:
    try:
        body = e.read().decode("utf-8", errors="replace")
        data = json.loads(body)
        err = data.get("error") if isinstance(data, dict) else None
        msg = (err.get("message") if isinstance(err, dict) else err) or body
    except Exception:  # noqa: BLE001
        msg = ""
    if e.code in (401, 403):
        return f"The key was refused ({e.code}). {msg}".strip()
    return f"HTTP {e.code}: {msg}"[:300]


class ProviderError(Exception):
    pass


class Provider:
    id = ""
    label = ""
    needs_key = True          # a request cannot run without a key
    key_label = "API key"
    key_placeholder = ""
    key_prefix = ""           # quick format check, "" = none
    key_help = ""
    cost_known = True         # claude.exe's cost figure is right for this provider
    claude_models = True      # agents' `model: opus|sonnet|haiku` keep their meaning
    model_required = False    # "" (default model) is not allowed
    note = ""                 # shown under the provider in Settings

    def check_key_format(self, key: str) -> str:
        if self.key_prefix and not key.startswith(self.key_prefix):
            return f"This does not look like a {self.label} key (it should start with {self.key_prefix})."
        return ""

    def env(self, key: str, model: str, fast_model: str, ctx: dict) -> dict:
        """Environment variables that point claude.exe at this provider."""
        raise NotImplementedError

    def fetch_models(self, key: str) -> list[dict]:
        """[{id, label, vision?}] (network call: run it off the UI thread)."""
        return []

    def check(self, key: str, ctx: dict) -> dict:
        """{ok: bool|None, detail, error} (network call)."""
        if self.needs_key and not key:
            return {"ok": False, "error": "No key saved."}
        try:
            n = len(self.fetch_models(key))
        except ProviderError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "detail": f"Key accepted · {n} models"}


def mapped_models(model: str, fast_model: str) -> dict:
    """For non-Claude models: the agents' opus/sonnet aliases use the chosen model, haiku the fast one."""
    fast = fast_model or model
    return {
        "ANTHROPIC_MODEL": model,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": fast,
        "ANTHROPIC_SMALL_FAST_MODEL": fast,
        # No telemetry, update checks or error reports to Anthropic when Anthropic is not the provider.
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
