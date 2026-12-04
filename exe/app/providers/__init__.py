"""AI providers: which backend claude.exe uses, the keys (DPAPI-encrypted per Windows user), the chosen models.

Settings (registry, per user):
  provider                  id of the active provider (the main model's provider)
  model.<id>, fast_model.<id>
  key_enc.<id>              encrypted key (the Claude subscription keeps the older name `token_enc`)
  actions                   JSON {"<request type>": {"provider": "...", "model": "..."}}: main model per action
  team.<role>               JSON {"provider": "...", "model": "..."}: who runs the analyst / builder / docs agents

Every run goes through the local router (app.proxy.router): claude.exe talks to it, and it forwards each request
to the provider of the model named in the request, so the roles of a team can live on different providers.

Thread-safe: used by the window (Qt thread) and by the report panel server (HTTP threads).
"""
import json
import threading
import time

from app import config, secret, usage
from app.providers.anthropic_api import AnthropicApi
from app.providers.base import Provider, ProviderError
from app.providers.claude_sub import ClaudeSubscription
from app.providers.gemini import Gemini
from app.providers.openrouter import OpenRouter
from app.providers.base import mapped_models
from app.proxy.router import Router

PROVIDERS: dict[str, Provider] = {p.id: p for p in (ClaudeSubscription(), AnthropicApi(), OpenRouter(), Gemini())}
DEFAULT = "claude_sub"
MODELS_TTL = 600.0
usage.PROVIDER_LABELS.update({pid: p.label for pid, p in PROVIDERS.items()})

# The agent files name their role as their model (`model: pbia:role:analyst`); the router sends each role to the
# provider and model of the Team setting. Default when a role is "same as main" on a Claude provider: the analyst
# and the builder run on Sonnet, the docs agent on Haiku.
ROLES = ("analyst", "builder", "docs")
ROLE_DEFAULT = {"analyst": "sonnet", "builder": "sonnet", "docs": "haiku"}
ROLE_LABEL = {"analyst": "Analyst (and first-time analysis)", "builder": "Builder", "docs": "Documentation"}

__all__ = ["PROVIDERS", "DEFAULT", "ROLES", "ProviderManager", "ProviderError"]


class ProviderManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._models: dict[str, tuple[float, list[dict]]] = {}
        self._status: dict[str, dict] = {}
        self._router: Router | None = None

    # ---------- settings ----------
    @staticmethod
    def _s() -> config.Settings:
        return config.Settings()   # one per call: QSettings objects are not shared between threads

    def active(self) -> str:
        pid = self._s().get("provider")
        return pid if pid in PROVIDERS else DEFAULT

    def set_active(self, pid: str):
        self._s().set("provider", pid)

    def model(self, pid: str) -> str:
        # The hidden `model` setting of version 1.0 was never applied: it is not migrated on purpose.
        return self._s().get(f"model.{pid}")

    def fast_model(self, pid: str) -> str:
        return self._s().get(f"fast_model.{pid}")

    def set_model(self, pid: str, model: str, fast: bool = False):
        self._s().set(f"{'fast_model' if fast else 'model'}.{pid}", model.strip())

    @staticmethod
    def _model_ok(model: str) -> bool:
        return len(model) <= 200 and not any(c.isspace() for c in model)

    # ---------- main provider and model per action (request type): setting `actions` ----------
    def actions(self) -> dict[str, dict]:
        try:
            data = json.loads(self._s().get("actions") or "{}")
        except ValueError:
            return {}
        if not isinstance(data, dict):
            return {}
        out = {}
        for mode, v in data.items():
            if isinstance(v, dict) and v.get("provider") in PROVIDERS:
                out[str(mode)] = {"provider": v["provider"], "model": str(v.get("model") or "")}
        return out

    def set_action(self, mode: str, pid: str, model: str) -> str:
        pid, model = (pid or "").strip(), (model or "").strip()
        if pid and pid not in PROVIDERS:
            return "Unknown provider."
        if not self._model_ok(model):
            return "This is not a model id."
        if pid and pid not in self.configured():
            return f"{PROVIDERS[pid].label} is not set up: paste its key first."
        if pid and PROVIDERS[pid].model_required and not model:
            return f"Choose a {PROVIDERS[pid].label} model for this action."
        with self._lock:
            data = self.actions()
            if pid:
                data[mode] = {"provider": pid, "model": model}
            else:
                data.pop(mode, None)
            self._s().set("actions", json.dumps(data))
        return ""

    def for_mode(self, mode: str, pid: str, model: str, explicit: bool = False) -> tuple[str, str]:
        """(provider, main model) of a request of this type. `pid`/`model` is the app's choice (quick selector), or
        the one chosen in a report panel (explicit: it then wins over the action's setting)."""
        if explicit:
            return pid, model
        a = self.actions().get(mode)
        if a and a.get("provider"):
            return a["provider"], a.get("model") or ""
        return pid, model

    @staticmethod
    def same_conversation(pid: str, old_model: str | None, new_model: str) -> bool:
        """Can a conversation written with old_model continue with new_model? Claude Code switches between Claude
        models inside one conversation; other models break it (tool formats, thinking signatures)."""
        return old_model == new_model or PROVIDERS[pid].claude_models

    # ---------- team: provider and model of each role ----------
    def team(self) -> dict[str, dict]:
        out = {}
        for role in ROLES:
            try:
                v = json.loads(self._s().get(f"team.{role}") or "{}")
            except ValueError:
                v = {}
            pid = str(v.get("provider") or "") if isinstance(v, dict) else ""
            out[role] = {"provider": pid if pid in PROVIDERS else "", "model": str(v.get("model") or "") if isinstance(v, dict) else ""}
        return out

    def set_team(self, role: str, pid: str, model: str) -> str:
        if role not in ROLES:
            return "Unknown role."
        pid, model = (pid or "").strip(), (model or "").strip()
        if pid and pid not in PROVIDERS:
            return "Unknown provider."
        if not self._model_ok(model):
            return "This is not a model id."
        if pid and pid not in self.configured():
            return f"{PROVIDERS[pid].label} is not set up: paste its key first."
        if pid and PROVIDERS[pid].model_required and not model:
            return f"Choose a {PROVIDERS[pid].label} model for this role."
        self._s().set(f"team.{role}", json.dumps({"provider": pid, "model": model}) if pid or model else "")
        return ""

    def resolve_role(self, role: str, main_pid: str, main_model: str) -> tuple[str, str]:
        """(provider, model) a role runs on. Empty provider = the main provider, with the role's default alias on
        a Claude provider, or the main / fast model elsewhere."""
        t = self.team().get(role) or {}
        if t.get("provider"):
            return t["provider"], t.get("model") or ""
        if PROVIDERS[main_pid].claude_models:
            return main_pid, t.get("model") or ROLE_DEFAULT[role]
        if role == "docs":
            return main_pid, t.get("model") or self.fast_model(main_pid) or main_model
        return main_pid, t.get("model") or main_model

    def team_summary(self, main_pid: str, main_model: str) -> dict:
        """{role: "Provider · model"} for the UI."""
        out = {}
        for role in ROLES:
            pid, model = self.resolve_role(role, main_pid, main_model)
            out[role] = f"{PROVIDERS[pid].label} · {model or 'default'}"
        return out

    def team_problem(self, main_pid: str, main_model: str) -> str:
        """Why the team cannot run ("" = it can): every member needs its key or sign-in."""
        for role in ROLES:
            pid, model = self.resolve_role(role, main_pid, main_model)
            if pid != main_pid:
                err = self.problem(pid, model)
                if err:
                    return f"{ROLE_LABEL[role]}: {err}"
        return ""

    # ---------- keys ----------
    @staticmethod
    def _key_name(pid: str) -> str:
        return "token_enc" if pid == "claude_sub" else f"key_enc.{pid}"

    def key(self, pid: str) -> str:
        return secret.unprotect(self._s().get(self._key_name(pid)))

    def save_key(self, pid: str, key: str) -> str:
        key = (key or "").strip()
        if not key:
            return "Paste a key first."
        err = PROVIDERS[pid].check_key_format(key)
        if err:
            return err
        try:
            self._s().set(self._key_name(pid), secret.protect(key))
        except OSError as e:
            return str(e)
        self.forget(pid)
        return ""

    def clear_key(self, pid: str):
        self._s().set(self._key_name(pid), "")
        self.forget(pid)

    def forget(self, pid: str):
        with self._lock:
            self._models.pop(pid, None)
            self._status.pop(pid, None)

    @staticmethod
    def key_hint(key: str) -> str:
        return (key[:10] + "…" + key[-4:]) if len(key) > 20 else ("set" if key else "")

    # ---------- status and models (network: call off the UI thread) ----------
    def status(self, pid: str) -> dict:
        with self._lock:
            return dict(self._status.get(pid) or {})

    def set_status(self, pid: str, st: dict):
        with self._lock:
            self._status[pid] = dict(st)

    def check(self, pid: str, claude_exe: str = "") -> dict:
        self.set_status(pid, {"checking": True})
        st = PROVIDERS[pid].check(self.key(pid), {"claude_exe": claude_exe})
        self.set_status(pid, st)
        return st

    def models(self, pid: str, refresh: bool = False) -> list[dict]:
        with self._lock:
            hit = self._models.get(pid)
        if hit and not refresh and time.time() - hit[0] < MODELS_TTL:
            return hit[1]
        p, key = PROVIDERS[pid], self.key(pid)
        if p.needs_key and not key:
            return []
        lst = p.fetch_models(key)
        with self._lock:
            self._models[pid] = (time.time(), lst)
        return lst

    def cached_models(self, pid: str) -> list[dict]:
        with self._lock:
            hit = self._models.get(pid)
        return hit[1] if hit else []

    # ---------- readiness ----------
    def problem(self, pid: str, model: str, auth: dict | None = None) -> str:
        """Why a request with this provider/model cannot run ("" = it can)."""
        p = PROVIDERS.get(pid)
        if not p:
            return "Unknown AI provider."
        if pid == "claude_sub":
            if (auth or {}).get("loggedIn") is False:
                return "Claude is not signed in: open Settings and paste a login token, or sign in with the browser."
            return ""
        if not self.key(pid):
            return f"No {p.label} key: open Settings > AI provider and paste one."
        if p.model_required and not model:
            return f"Choose a {p.label} model in Settings > AI provider."
        if self.status(pid).get("ok") is False:
            return f"{p.label}: {self.status(pid).get('error') or 'the key was refused'}."
        return ""

    def configured(self) -> list[str]:
        """Providers usable from the report panel: the subscription, and those with a key."""
        return [pid for pid, p in PROVIDERS.items() if pid == "claude_sub" or self.key(pid)]

    # ---------- run ----------
    def run_config(self, pid: str, model: str) -> tuple[dict, str, bool]:
        """(environment for claude.exe, --model value, cost known?) of a run whose main model is `model` on `pid`.
        claude.exe is pointed at the router; each role gets a tagged model that the router sends to its provider."""
        router = self.router()
        roles = {role: self.resolve_role(role, pid, model) for role in ROLES}
        members = {pid} | {rp for rp, _m in roles.values()}
        env = {"ANTHROPIC_BASE_URL": router.url, "ANTHROPIC_API_KEY": "",
               "ANTHROPIC_CUSTOM_HEADERS": f"X-PBIA-Secret: {router.secret}"}
        if "claude_sub" in members:
            # claude.exe keeps its own sign-in and sends the OAuth bearer, which the router forwards.
            token = self.key("claude_sub")
            if token:
                env["CLAUDE_CODE_OAUTH_TOKEN"] = token
        else:
            env["ANTHROPIC_AUTH_TOKEN"] = router.secret   # no sign-in needed
            env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        if not PROVIDERS[pid].claude_models:
            # claude.exe asks for Claude names in its small background tasks: map them onto the main / fast model.
            env.update(mapped_models(model, self.fast_model(pid)))
        # The main model is passed as chosen (an alias or "" is resolved by claude.exe); untagged -> main provider.
        self.current_roles = roles
        router.configure(pid, roles)
        return env, model, PROVIDERS[pid].cost_known

    current_roles: dict[str, tuple[str, str]] = {}

    def run_usage(self) -> dict | None:
        """Tokens metered by the router for the run in progress (None before any run)."""
        with self._lock:
            router = self._router
        return router.take_usage() if router else None

    def router(self) -> Router:
        with self._lock:
            if self._router is None:
                self._router = Router(self.key, lambda: (self.model("gemini"), self.fast_model("gemini")))
                self._router.start()
            return self._router

    def shutdown(self):
        with self._lock:
            router, self._router = self._router, None
        if router:
            router.stop()

    # ---------- for the UI ----------
    def describe(self, pid: str | None = None) -> list[dict]:
        out = []
        for i, p in PROVIDERS.items():
            if pid and i != pid:
                continue
            key = self.key(i)
            out.append({
                "id": i, "label": p.label, "needsKey": p.needs_key, "keyLabel": p.key_label,
                "keyPlaceholder": p.key_placeholder, "keyHelp": p.key_help, "note": p.note,
                "hasKey": bool(key), "keyHint": self.key_hint(key), "costKnown": p.cost_known,
                "modelRequired": p.model_required, "model": self.model(i), "fastModel": self.fast_model(i),
                "claudeModels": p.claude_models, "status": self.status(i),
                "prices": usage.prices(i),
                "models": self.cached_models(i) or (p.fetch_models("") if i == "claude_sub" else []),
            })
        return out

    def describe_models(self, main_pid: str, main_model: str) -> dict:
        """The "Models used" page: provider and model of each action and of each agent role."""
        team, actions = self.team(), self.actions()
        summary = self.team_summary(main_pid, main_model)
        return {
            "actions": {m: {"provider": a["provider"], "model": a["model"]} for m, a in actions.items()},
            "roles": [{"id": r, "label": ROLE_LABEL[r], "provider": team[r]["provider"], "model": team[r]["model"],
                       "effective": summary[r],
                       "default": ROLE_DEFAULT[r] if PROVIDERS[main_pid].claude_models else
                       (self.fast_model(main_pid) or main_model if r == "docs" else main_model)}
                      for r in ROLES],
            "configured": self.configured(),
            "main": {"provider": main_pid, "label": PROVIDERS[main_pid].label, "model": main_model},
        }
