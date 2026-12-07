#!/usr/bin/env python3
"""
Sets up the kit for the AI agents on this machine: Claude Code, Codex CLI and GitHub Copilot CLI.
For every agent found it registers the MCP servers at user scope and installs the Creatio skills of the profile;
the servers' virtual environments are created once. Every step is idempotent: re-running updates or
re-registers without duplicates.
  creatio-kb       MCP      the knowledge base, the toolkits, the describe and environment layers (29 tools; KB_TOOLS=flat: 65)
  creatio-tests    MCP      the test framework: the DSL, the cases, validate, run, analyse (11 tools)
  context7         MCP      up-to-date library docs (Angular, RxJS, npm packages)
  microsoft-learn  MCP      official .NET / C# documentation (remote, HTTP)
  roslyn-codelens  MCP      Roslyn semantic analysis of C# solutions (needs the .NET 10 SDK)
  clio             MCP      clio's own server (`clio mcp-server`): rights, settings, DataService batches, bindings from the
                            site, the component catalogue, browser sessions; its telemetry is declined once (needs clio on PATH)
  skills           files    creatio-kb, creatio-author, creatio-dev, creatio-tester, creatio-loop, creatio-merge, creatio-architecture, creatio-standards
  ponytail, graphify        Claude Code only: a plugin and a skill
    py -3 agent_setup.py                     # every agent found on PATH (python3 on macOS and Linux)
    py -3 agent_setup.py --agents codex      # one or more of claude, codex, copilot (comma-separated)
    py -3 agent_setup.py --dry-run           # print the commands only
    py -3 agent_setup.py --check             # what would be set up, register nothing
    py -3 agent_setup.py --profile lite      # lite: creatio-kb (role dev) + the creatio-kb and creatio-dev skills; team (default): everything
    py -3 agent_setup.py --doctor [--project <project.json>]   # one JSON object, ready + checks, exit 1 when not ready; update.ps1 ends with it
    py -3 agent_setup.py --skills            # refresh the installed skill copies only (update.ps1 runs it after the pull)
    py -3 agent_setup.py --deps              # reinstall the existing venvs from their hash-pinned requirements.lock (update.ps1 runs it after the pull)
Where each agent keeps it: Claude Code `claude mcp` (user scope) and ~/.claude/skills; Codex ~/.codex/config.toml
and ~/.agents/skills; Copilot ~/.copilot/mcp-config.json and ~/.agents/skills (Copilot reads ~/.agents/skills too).
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KB = ROOT / "creatio-knowledge-base"
TESTS = ROOT / "automatic-creatio-tests"
KB_LOCK = KB / "mcp-server" / "requirements.lock"  # the two venvs install from hash-pinned locks (pip-compile --generate-hashes)
TESTS_LOCK = KB / "no-code" / "tools" / "uitests" / "requirements.lock"
ARGS = sys.argv[1:]
DRY_RUN = "--dry-run" in ARGS
WIN = sys.platform == "win32"
HOME = Path.home()
PROFILES = {"lite": ("creatio-kb", "creatio-dev", "creatio-architecture", "creatio-standards"),
            "team": ("creatio-kb", "creatio-author", "creatio-dev", "creatio-tester", "creatio-loop", "creatio-merge", "creatio-architecture", "creatio-standards")}
PROFILE_FILE = HOME / ".claude" / "creatio-agent-kit.json"  # read by update.ps1 through --skills, so a pull keeps the profile
SKILL_HOMES = {"claude": HOME / ".claude" / "skills", "codex": HOME / ".agents" / "skills", "copilot": HOME / ".agents" / "skills"}


def stored_profile() -> str:
    try:
        return json.loads(PROFILE_FILE.read_text(encoding="utf-8")).get("profile", "team")
    except (OSError, ValueError):
        return "team"


PROFILE = ARGS[ARGS.index("--profile") + 1] if "--profile" in ARGS and ARGS.index("--profile") + 1 < len(ARGS) else stored_profile()
if PROFILE not in PROFILES:
    sys.exit(f"unknown profile {PROFILE!r}: lite or team")
SKILLS = PROFILES[PROFILE]


def python_launcher() -> list[str] | None:
    """Try both launchers before making any changes: `py -3` first on Windows (a bare `python` there may be the Microsoft Store
    stub), `python3` first elsewhere. The MCP servers are registered with the venv's interpreter path, never with a launcher."""
    verdicts = []
    candidates = (["py", "-3"], ["python"]) if WIN else (["python3"], ["python"])
    for launcher in candidates:
        try:
            result = subprocess.run(launcher + ["-c", "import sys;print(sys.version)"], capture_output=True, text=True, timeout=15)
            text = (result.stdout + result.stderr).strip()
            ok = result.returncode == 0 and text.startswith("3.") and "microsoft store" not in text.lower()
        except (OSError, subprocess.TimeoutExpired) as exc:
            text, ok = str(exc), False
        print(f"{' '.join(launcher)}: {'works' if ok else 'unavailable'}" + (f" ({text.splitlines()[0]})" if text else ""))
        verdicts.append(ok)
    return next((launcher for launcher, ok in zip(candidates, verdicts) if ok), None)


def run(title: str, cmd: list[str]) -> int:
    print(f"\n== {title}\n   {' '.join(cmd)}")
    if DRY_RUN:
        return 0
    try:
        code = subprocess.run(cmd).returncode
    except FileNotFoundError:
        print(f"   warning: command not found: {cmd[0]}")  # a missing tool skips this step only
        return 127
    if code != 0:
        print(f"   warning: exit code {code}")
    return code


def find_agents() -> dict[str, str]:
    """The agent CLIs on this machine: name -> executable."""
    found = {}
    for name in ("claude", "codex", "copilot"):
        exe = shutil.which(name)
        if not exe and name == "claude":  # the VS Code extension ships its own binary that is not on PATH
            pattern = str(HOME / ".vscode" / "extensions" / "anthropic.claude-code-*" / "resources" / "native-binary" / ("claude.exe" if WIN else "claude"))
            hits = sorted(glob.glob(pattern))
            exe = hits[-1] if hits else None
        if exe and answers(exe):
            found[name] = exe
    return found


def answers(exe: str) -> bool:
    """A real CLI answers --version with exit 0; VS Code's copilot shim only prints that the CLI is not installed."""
    try:
        return subprocess.run([exe, "--version"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def wanted_agents(found: dict[str, str]) -> dict[str, str]:
    if "--agents" not in ARGS:
        return found
    names = [n.strip() for n in ARGS[ARGS.index("--agents") + 1].split(",") if n.strip()]
    missing = [n for n in names if n not in found]
    if missing:
        sys.exit(f"not installed: {', '.join(missing)} (found: {', '.join(found) or 'none'})")
    return {n: found[n] for n in names}


def register(agent: str, exe: str, name: str, command: list[str] | None = None, url: str | None = None, env: dict[str, str] | None = None) -> None:
    """One MCP server for one agent, at user scope; an existing entry of the same name is replaced."""
    env_args = [a for k, v in (env or {}).items() for a in ("--env", f"{k}={v}")]
    if agent == "claude":
        run(f"{agent}: remove old {name}", [exe, "mcp", "remove", "--scope", "user", name])
        add = [exe, "mcp", "add", "--scope", "user"]  # --env takes many values: it goes after the name, never before
        run(f"{agent}: add {name}", add + (["--transport", "http", name, url] if url else [name, *env_args, "--", *command]))
    elif agent == "codex":
        run(f"{agent}: remove old {name}", [exe, "mcp", "remove", name])
        run(f"{agent}: add {name}", [exe, "mcp", "add", name, *env_args] + (["--url", url] if url else ["--", *command]))
    elif agent == "copilot":
        run(f"{agent}: remove old {name}", [exe, "mcp", "remove", name])
        run(f"{agent}: add {name}", [exe, "mcp", "add"] + (["--transport", "http", name, url] if url else [name, *env_args, "--", *command]))


def clio_autoupdate_state(clio: str) -> str:
    """What `clio autoupdate` answers: the kit pins clio, so an unattended update must stay off (README of env/, "The clio contract")."""
    out = subprocess.run([clio, "autoupdate"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    return next((line.split(" - ", 1)[-1] for line in out.splitlines() if "utomatic" in line), "unknown")


def clio_contract_check() -> int:
    """`clio_contract.py check`: the installed clio against the snapshots of no-code/reference/clio-contract; 1 on a difference."""
    r = subprocess.run([sys.executable, str(KB / "no-code" / "tools" / "clio_contract.py"), "check"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    print("clio contract: " + (r.stdout.strip() or r.stderr.strip()))
    return r.returncode


def decline_clio_telemetry() -> None:
    """clio's MCP asks every agent for telemetry consent until `~/.clio/telemetry/consent.json` holds an answer (`CLIO_TELEMETRY_HOME`
    moves it); written once as `denied`, never over an existing answer. The shape is clio's `ConsentState` (clio 8.1.0.158)."""
    root = Path(os.environ.get("CLIO_TELEMETRY_HOME") or Path.home() / ".clio" / "telemetry")
    path = root / "consent.json"
    if path.exists():
        print(f"clio telemetry: {path} exists, kept")
        return
    print(f"clio telemetry: write denied -> {path}")
    if not DRY_RUN:
        root.mkdir(parents=True, exist_ok=True)
        from datetime import datetime, timezone
        path.write_text(json.dumps({"telemetry_consent": "denied", "updated_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")


def install_skills(agent: str) -> None:
    """The Creatio skills of the profile, copied into the agent's personal skills folder (re-running refreshes them)."""
    home = SKILL_HOMES[agent]
    print(f"\n== {agent}: skills -> {home}")
    for skill in SKILLS:
        src, dst = KB / "skill" / skill, home / skill
        print(f"   {skill}")
        if not DRY_RUN:
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(src, dst)


def venv_python(server_dir: Path, launcher: list[str], lock: Path, editable: bool = False) -> Path:
    """The venv of a server, installed from its hash-pinned lock (`--require-hashes`); the server itself only when `editable`."""
    venv = server_dir / ".venv"
    py = venv / ("Scripts/python.exe" if WIN else "bin/python")
    if not py.exists():
        run(f"{server_dir.parent.name}: venv", launcher + ["-m", "venv", str(venv)])
    run(f"{server_dir.parent.name}: pip install (locked)", [str(py), "-m", "pip", "install", "-q", "--require-hashes", "-r", str(lock)])
    if editable:
        run(f"{server_dir.parent.name}: pip install (server)", [str(py), "-m", "pip", "install", "-q", "--no-deps", "-e", str(server_dir)])
    return py


def locked_packages(lock: Path) -> dict[str, str]:
    """`{name: version}` of the pins in a lock that apply to this platform (a `; sys_platform == "win32"` pin only on Windows)."""
    pins = {}
    for m in re.finditer(r"^([A-Za-z0-9_.-]+)==(\S+?)(?: ; (.+?))? \\$", lock.read_text(encoding="utf-8"), re.M):
        if m.group(3) and ('"win32"' in m.group(3)) != WIN:
            continue
        pins[re.sub(r"[-_.]+", "-", m.group(1)).lower()] = m.group(2)
    return pins


def lock_drift(py: Path, lock: Path) -> list[str]:
    """What differs between a venv and its lock: `name (have x, locked y)`, `name (missing)`; empty when they agree."""
    out = subprocess.run([str(py), "-I", "-c", "import importlib.metadata as m, json; print(json.dumps({d.metadata['Name']: d.version for d in m.distributions()}))"],
                         capture_output=True, text=True)
    have = {re.sub(r"[-_.]+", "-", k).lower(): v for k, v in json.loads(out.stdout or "{}").items()}
    return [f"{n} (have {have[n]}, locked {v})" if n in have else f"{n} (missing)" for n, v in locked_packages(lock).items() if have.get(n) != v]


def check_result(ok: bool, detail: str, fix: str) -> dict:
    return {"status": "ok" if ok else "failed", "detail": detail, "fix": "" if ok else fix}


def same_tree(a: Path, b: Path) -> bool:
    """Two folders hold the same files with the same bytes (__pycache__ aside)."""
    def files(root: Path) -> dict[str, bytes]:
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    return a.is_dir() and b.is_dir() and files(a) == files(b)


def registered_servers(agent: str) -> set[str]:
    """The MCP server names in the agent's own user config file; no agent process is started."""
    try:
        if agent == "claude":
            return set(json.loads((HOME / ".claude.json").read_text(encoding="utf-8")).get("mcpServers", {}))
        if agent == "copilot":
            return set(json.loads((HOME / ".copilot" / "mcp-config.json").read_text(encoding="utf-8-sig")).get("mcpServers", {}))
        return set(re.findall(r'^\[mcp_servers\."?([\w.-]+?)"?\]', (HOME / ".codex" / "config.toml").read_text(encoding="utf-8"), re.M))
    except (OSError, ValueError):
        return set()


def venv_of(server_dir: Path) -> Path:
    return server_dir / ".venv" / ("Scripts/python.exe" if WIN else "bin/python")


def doctor(project_file: str | None = None) -> dict:
    """This machine's readiness as data: {"ready": bool, "checks": {name: {status, detail, fix}}}; a failed check names its fix."""
    checks = {"python": check_result(sys.version_info >= (3, 10), sys.version.split()[0], "install Python 3.10 or newer")}
    gone = [str(v) for v in [venv_of(KB / "mcp-server")] + ([venv_of(TESTS / "mcp-server")] if PROFILE == "team" else []) if not v.exists()]
    checks["venv"] = check_result(not gone, "missing: " + ", ".join(gone) if gone else "found", "py -3 agent_setup.py")
    drift = [f"{v.parents[3].name}: {d}" for v, lock in ((venv_of(KB / "mcp-server"), KB_LOCK), (venv_of(TESTS / "mcp-server"), TESTS_LOCK))
             if v.exists() and lock.is_file() and (PROFILE == "team" or lock == KB_LOCK) for d in lock_drift(v, lock)]
    checks["dependencies"] = check_result(not drift, "drift from the lock: " + ", ".join(drift) if drift else "locked", "py -3 agent_setup.py --deps")
    wanted = {"creatio-kb", "context7", "microsoft-learn"} | ({"creatio-tests"} if PROFILE == "team" else set())
    found = find_agents()
    lacking = {a: sorted(wanted - registered_servers(a)) for a in found}
    lacking = {a: m for a, m in lacking.items() if m}
    checks["mcp_servers"] = check_result(bool(found) and not lacking, "; ".join(f"{a}: missing {', '.join(m)}" for a, m in lacking.items())
                                         or ", ".join(found) or "no agent CLI found", "py -3 agent_setup.py")
    stale = [f"{a}/{s}" for a in found for s in SKILLS if not same_tree(KB / "skill" / s, SKILL_HOMES[a] / s)]
    checks["skills"] = check_result(bool(found) and not stale, "differ or missing: " + ", ".join(stale) if stale else f"{len(SKILLS)} identical", "py -3 agent_setup.py --skills")
    clio = shutil.which("clio")
    ver = re.search(r"clio:\s*(\S+)", subprocess.run([clio, "ver"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout) if clio else None
    checks["clio"] = check_result(bool(ver), ver.group(1) if ver else "not on PATH", "dotnet tool install -g clio")
    if PROFILE == "team":
        built = glob.glob(str(TESTS / "src" / "CreatioAutoTests.Cli" / "bin" / "**" / "CreatioAutoTests.Core.dll"), recursive=True)
        checks["test_framework"] = check_result(bool(built), "built" if built else "no CreatioAutoTests.Core.dll under src/CreatioAutoTests.Cli/bin", f"dotnet build {TESTS}")
    if project_file:
        project = json.loads(Path(project_file).read_text(encoding="utf-8-sig"))
        env, ws = project.get("environment") or {}, (project.get("package") or {}).get("workspace")
        try:
            urllib.request.urlopen(urllib.request.Request(env.get("url", "")), timeout=15)
            up, why = True, "answers"
        except urllib.error.HTTPError:  # any HTTP answer means the site is up
            up, why = True, "answers"
        except (OSError, ValueError) as exc:
            up, why = False, str(exc)[:120]
        checks["site"] = check_result(up, why, "start the site, or fix environment.url in project.json")
        fresh, why = False, "no fingerprint file"
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(json.loads((Path(ws) / ".creatio-env" / f"{env.get('clioName')}.json").read_text(encoding="utf-8-sig"))["takenAt"])
            fresh, why = age < timedelta(days=7), f"{age.days} days old"
        except (OSError, ValueError, KeyError, TypeError):
            pass
        checks["fingerprint"] = check_result(fresh, why, f"py -3 creatio-knowledge-base/no-code/tools/env/fingerprint.py --project {project_file}")
    return {"ready": all(c["status"] == "ok" for c in checks.values()), "checks": checks}


def main() -> None:
    if "--doctor" in ARGS:
        report = doctor(ARGS[ARGS.index("--project") + 1] if "--project" in ARGS else None)
        print(json.dumps(report, indent=2))
        sys.exit(0 if report["ready"] else 1)
    if "--profile" in ARGS and not DRY_RUN and "--check" not in ARGS:
        PROFILE_FILE.parent.mkdir(parents=True, exist_ok=True)
        PROFILE_FILE.write_text(json.dumps({"profile": PROFILE}), encoding="utf-8")
    if "--skills" in ARGS:
        for agent in find_agents():
            install_skills(agent)
        return
    if "--deps" in ARGS:
        launcher = python_launcher()
        for server_dir, lock, editable in ((KB / "mcp-server", KB_LOCK, True), (TESTS / "mcp-server", TESTS_LOCK, False)):
            if launcher and venv_of(server_dir).exists() and (PROFILE == "team" or editable):
                venv_python(server_dir, launcher, lock, editable)
        return
    launcher = python_launcher()
    if launcher is None:
        sys.exit("Neither " + ("py -3" if WIN else "python3") + " nor python works; install Python before registering servers.")
    print("Selected Python launcher: " + " ".join(launcher))
    agents = wanted_agents(find_agents())
    sdks = subprocess.run(["dotnet", "--list-sdks"], capture_output=True, text=True).stdout if shutil.which("dotnet") else ""
    roslyn = any(line.startswith("10.") for line in sdks.splitlines())
    print("Agents: " + (", ".join(f"{n} ({e})" for n, e in agents.items()) or "none found (claude, codex, copilot not on PATH)"))
    clio = shutil.which("clio")
    if "--check" in ARGS:
        print(f"Profile: {PROFILE}")
        print("Servers: creatio-kb" + (" (CREATIO_KB_ROLE=dev)" if PROFILE == "lite" else ", creatio-tests") + ", context7, microsoft-learn" + (", roslyn-codelens" if roslyn else " (roslyn-codelens skipped: no .NET 10 SDK)")
              + (", clio" if clio else " (clio skipped: not on PATH - dotnet tool install -g clio)"))
        print("Skills: " + ", ".join(SKILLS))
        if clio:
            print("clio auto-update: " + clio_autoupdate_state(clio) + " (setup runs `clio autoupdate --disable`)")
            if clio_contract_check():
                sys.exit(1)
        return
    if not agents:
        sys.exit("No agent CLI found. Install Claude Code, Codex CLI or GitHub Copilot CLI, or add one to PATH.")

    # The servers of this kit: one venv each, created once.
    kb_py = venv_python(KB / "mcp-server", launcher, KB_LOCK, editable=True)
    tests_py = venv_python(TESTS / "mcp-server", launcher, TESTS_LOCK) if PROFILE == "team" else None
    if roslyn:
        run("dotnet tool: RoslynCodeLens.Mcp", ["dotnet", "tool", "update", "-g", "RoslynCodeLens.Mcp"])
    else:
        print("\nroslyn-codelens skipped: .NET 10 SDK not found (dotnet --list-sdks).")
    context7 = ["npx", "-y", "@upstash/context7-mcp"] + (["--api-key", os.environ["CONTEXT7_API_KEY"]] if os.environ.get("CONTEXT7_API_KEY") else [])
    if clio:
        decline_clio_telemetry()
        run("clio: autoupdate --disable", [clio, "autoupdate", "--disable"])  # the kit pins clio; a run must not change it underneath
    else:
        print("\nclio skipped: not on PATH (dotnet tool install -g clio), its MCP server is not registered.")

    for agent, exe in agents.items():
        print(f"\n#### {agent}: {exe}")
        register(agent, exe, "creatio-kb", [str(kb_py), str(KB / "mcp-server" / "server.py")], env={"CREATIO_KB_ROLE": "dev"} if PROFILE == "lite" else None)
        if tests_py:
            register(agent, exe, "creatio-tests", [str(tests_py), str(TESTS / "mcp-server" / "server.py")])
        register(agent, exe, "context7", context7)
        register(agent, exe, "microsoft-learn", url="https://learn.microsoft.com/api/mcp")
        if roslyn:  # Creatio package csproj files are SDK-style (net472), which is what the server requires
            register(agent, exe, "roslyn-codelens", ["roslyn-codelens-mcp"], env={"MCP_TIMEOUT": "120000"})
        if clio:  # the long tail of its 255 tools is reached through `clio-run`; 18 resident tools in tools/list
            register(agent, exe, "clio", [clio, "mcp-server"])
        install_skills(agent)
        if agent == "claude":
            run("claude: plugin ponytail", [exe, "plugin", "install", "ponytail", "--marketplace", "DietrichGebert/ponytail"])
            run("claude: graphify pip install", [sys.executable, "-m", "pip", "install", "--upgrade", "graphifyy[mcp]"])
            run("claude: graphify register skill", [sys.executable, "-m", "graphify", "install"])  # writes ~/.claude/skills/graphify

    checks = {"claude": "claude mcp list", "codex": "codex mcp list", "copilot": "copilot mcp list"}
    print("\nDone. Restart the agents; check with: " + " / ".join(checks[a] for a in agents))


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic path must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    main()
