"""One `claude.exe -p` run: arguments, environment and the process itself.

claude.exe is the only agent engine for every provider: the agents, commands, CLAUDE.md, the deny list and the
permission mode always come from Claude Code. A provider only decides how claude.exe reaches a model (environment
variables, see app.providers) and which model it asks for (--model).
"""
import os
import subprocess
import threading
from pathlib import Path
from typing import Callable

CREATE_NO_WINDOW = 0x08000000

ALLOWED_TOOLS = [
    "Read", "Glob", "Grep", "Edit", "Write", "MultiEdit", "Agent", "Task", "TodoWrite",
    "Bash(py tools/*)", "PowerShell(py tools/*)",
]

SYSTEM_NOTE = (
    "You run inside the PBI Assistant desktop app, in non-interactive mode (no question tool, no popups). "
    "The Power BI project folder chosen by the user is PROJECT = \"{project}\" (file: {pbip}). Use it as the "
    "project folder for every command; do not ask which folder to use. BACKUP policy: {backup} (always = run "
    "backup_pbip.py before any change without asking; never = no backup, say so at the end; never ask). "
    "When you need a decision from the user "
    "(for example: backup before changing anything?), ask it in plain text at the end of your answer and stop; "
    "the user replies in the next message. Images the user attaches are listed in the message with their "
    "full path: open them with the Read tool."
)

TOOLS_NOTE = (
    " The toolkit scripts are in the tools folder of the current working directory: run them exactly "
    "as `py tools/<script>.py ...` from the current folder, never change directory first (any "
    "toolkit path written in the project docs is replaced by this one)."
)

# Variables of a Claude Code session that may have started this app: never inherited.
_SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_EXECPATH",
                 "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_MESSAGING_SOCKET",
                 "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_PID", "CLAUDE_AGENT_SDK_VERSION")

# Variables that choose the backend or the model: always set by the provider only, so that a key of one
# provider (or one set in the user's environment) never reaches another backend.
PROVIDER_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN",
                 "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
                 "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL",
                 "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
                 "ANTHROPIC_CUSTOM_HEADERS", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")


def build_args(claude_exe: str, project: str, extra_dirs: list[str], system_note: str,
               session: str | None, model: str = "", max_budget: str = "") -> list[str]:
    args = [
        claude_exe, "-p",
        "--output-format", "stream-json", "--verbose", "--include-partial-messages",
        "--permission-mode", "acceptEdits",
        "--allowedTools", *ALLOWED_TOOLS,
        "--add-dir", project, *[x for d in extra_dirs for x in ("--add-dir", d)],
        "--append-system-prompt", system_note,
    ]
    if model:
        args += ["--model", model]
    if max_budget:
        args += ["--max-budget-usd", max_budget]
    if session:
        args += ["--resume", session]
    return args


def claude_env(provider_env: dict | None = None, python_dir: str = "") -> dict:
    env = os.environ.copy()
    for k in _SESSION_VARS + PROVIDER_VARS:
        env.pop(k, None)
    # Hide Microsoft Store app aliases (WindowsApps): the Store `pwsh.exe` alias fails with
    # "command line too long" when Claude's PowerShell tool uses it; Windows PowerShell is used instead.
    env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                                  if p and "\\microsoft\\windowsapps" not in p.lower())
    env.setdefault("PYTHONIOENCODING", "utf-8")
    # Always medium effort: Claude Code's own default (xhigh) spends more tokens than these reports need.
    env["CLAUDE_CODE_EFFORT_LEVEL"] = "medium"
    if python_dir and os.path.isfile(os.path.join(python_dir, "py.exe")):
        # Bundled Python first on PATH: `py tools/...` works even on PCs without Python.
        env["PATH"] = python_dir + os.pathsep + env.get("PATH", "")
        env["PYTHONUTF8"] = "1"
        for k in ("PYTHONHOME", "PYTHONPATH"):
            env.pop(k, None)
    env.update(provider_env or {})
    return env


def prepare_run(claude_exe: str, claude_dir: str, project: str, pbip: str, session: str | None,
                provider_env: dict, model: str = "", max_budget: str = "",
                extra_note: str = "", extra_dirs: list[str] | None = None,
                backup: bool = True) -> tuple[list[str], str, dict]:
    """Arguments, working folder and environment of one `claude -p` run."""
    note = SYSTEM_NOTE.format(project=project, pbip=pbip, backup="always" if backup else "never")
    if any((Path(claude_dir).parent / "tools").glob("*.py")):
        note += TOOLS_NOTE
    note += extra_note
    extra = list(extra_dirs or [])
    backups = Path(project).parent / "backups_bi"
    if backups.is_dir():
        extra.append(str(backups))
    args = build_args(claude_exe, project, extra, note, session, model=model, max_budget=max_budget)
    kit = Path(claude_dir).parent
    env = claude_env(provider_env, str(kit / "python"))
    return args, str(kit), env


def start_process(args: list[str], cwd: str, env: dict, prompt: str,
                  on_out: Callable[[str], None], on_err: Callable[[str], None],
                  on_exit: Callable[[int], None]) -> subprocess.Popen:
    """Starts claude.exe, writes the prompt to stdin and reads stdout/stderr line by line in background threads.
    on_exit(code) is called once stdout is closed and the process has ended."""
    proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)

    def write_stdin():
        try:
            proc.stdin.write(prompt.encode("utf-8"))
            proc.stdin.close()
        except OSError:
            pass

    def read_err():
        for raw in iter(proc.stderr.readline, b""):
            on_err(raw.decode("utf-8", errors="replace").rstrip())

    def read_out():
        for raw in iter(proc.stdout.readline, b""):
            on_out(raw.decode("utf-8", errors="replace"))
        code = proc.wait()
        t_err.join(timeout=2)
        on_exit(code)

    threading.Thread(target=write_stdin, daemon=True).start()
    t_err = threading.Thread(target=read_err, daemon=True)
    t_err.start()
    threading.Thread(target=read_out, daemon=True).start()
    return proc


def kill_tree(proc: subprocess.Popen | None):
    """Kills claude and everything it started (subagents, py scripts)."""
    if proc is None or proc.poll() is not None:
        return
    try:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                       creationflags=CREATE_NO_WINDOW, capture_output=True, timeout=15)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
