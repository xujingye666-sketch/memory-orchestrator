"""Put this machine on the memory system, or with verify only report how it differs: the Runtime home, the Vault,
each chosen host's Skill and hooks, the scheduled archive run, and DSH's hook bridge.

The payload is what setup copies into the Runtime home: the Runtime's scripts and templates, the host templates,
and in the packaged app the embedded Python and llama.cpp.  Run from the repository or the app's resources, setup
copies it; run from an installed home, the home is its own payload and only the rest is checked.  Files the
payload owns in the home are replaced or deleted outright: they come back from the payload at any time.  The
config, state, archive, logs and model files are never touched beyond the config values setup owns.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

import memory_config as config
import memory_state as state

HOSTS = ("claude", "codex", "antigravity", "dsh")
HOST_NAMES = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity", "dsh": "DeepSeek Harness"}
SKILL = "skills/agent-memory-vault/SKILL.md"
OWNED_HOOK = re.compile(r"agent_memory_|memory_hooks\.py")
# Codex and DSH hand their hook commands to a shell unquoted, and a session types the memoryctl path unquoted into
# PowerShell, Bash or cmd (! is history in Bash; , and = split arguments in cmd).
UNSAFE_PATH = re.compile(r"[\s\"'`&|<>^%$;(){}\[\]!,=]")
TASK_NAME = "AgentMemorySync"
TASK_DESCRIPTION = "Archive Claude Code, Codex, DeepSeek Harness and Antigravity sessions for the Agent Memory Vault"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DSH_BRIDGE = "@deepseek-ai/dsh-hooks-claude-code"


class SetupError(RuntimeError):
    """Setup cannot go on; the message tells the user what to change."""


@dataclass
class Report:
    home: str
    vault: str = ""
    hosts: list[str] = field(default_factory=list)  # wired to memory
    available: dict[str, bool] = field(default_factory=dict)  # installed on this machine
    changed: list[str] = field(default_factory=list)  # what differed (verify) or was changed
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Payload:
    root: Path
    trees: tuple[tuple[Path, str], ...]  # source directory or file, its place in the home


def payload() -> Payload:
    runtime = config.RUNTIME_ROOT
    if (runtime / "hosts").is_dir():  # an installed home is its own payload
        return Payload(runtime, ())
    root = runtime.parent
    trees = [(runtime / "scripts", "scripts"), (runtime / "templates", "templates"), (runtime / "memoryctl.cmd", "memoryctl.cmd"),
             (root / "hosts", "hosts")]
    for name in ("python", "llama"):  # beside the Runtime in the app's resources, in vendor/ in the repository
        found = next((place for place in (root / name, root / "vendor" / name) if place.is_dir()), None)
        if found:
            trees.append((found, name))
    return Payload(root, tuple(trees))


def default_home() -> Path:
    """The first of the per-user and the shared program-data folder whose path commands can take unquoted."""
    candidates = [Path(os.environ[name]) / "memory-orchestrator" for name in ("LOCALAPPDATA", "ProgramData") if os.environ.get(name)]
    candidates = candidates or [Path.home() / "memory-orchestrator"]
    return next((path for path in candidates if not UNSAFE_PATH.search(_short_path(path))), candidates[0])


def _short_path(path: Path) -> str:
    """The path with forward slashes, through the 8.3 name of its nearest existing folder when the long one has spaces.

    Windows makes 8.3 names only where the volume has them turned on, so the result may still have spaces."""
    resolved = path.resolve()
    if UNSAFE_PATH.search(str(resolved)):
        import ctypes

        existing, rest = resolved, []
        while not existing.exists() and existing.parent != existing:
            rest.insert(0, existing.name)
            existing = existing.parent
        buffer = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.kernel32.GetShortPathNameW(str(existing), buffer, len(buffer)):
            resolved = Path(buffer.value, *rest)
    return str(resolved).rstrip("\\").replace("\\", "/")


def shell_path(path: Path) -> str:
    """The path as hooks and sessions type it unquoted."""
    short = _short_path(path)
    if UNSAFE_PATH.search(short):
        raise SetupError(f"{path} 含空格或特殊字符，命令行里用不了；请换一个只有字母、数字、中文的目录")
    return short


def _private(home: Path) -> None:
    """Let only this user, SYSTEM and administrators into a home outside the profile: it holds keys and every session."""
    listed = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, encoding="mbcs",
                            creationflags=NO_WINDOW, check=False).stdout
    sid = next(iter(re.findall(r'"(S-1-[\d-]+)"', listed)), None)
    if not sid:
        raise SetupError("查不到当前用户，没法把记忆目录设成只有自己能访问")
    granted = subprocess.run(["icacls", str(home), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F",
                              "*S-1-5-32-544:(OI)(CI)F"], capture_output=True, text=True, encoding="mbcs", creationflags=NO_WINDOW, check=False)
    if granted.returncode:
        raise SetupError(f"没能把 {home} 设成只有自己能访问：{granted.stdout.strip() or granted.stderr.strip()}")


def available_hosts() -> dict[str, bool]:
    dsh_cli = config.dsh_app() / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
    return {"claude": config.claude_home().is_dir(), "codex": config.codex_home().is_dir(),
            "antigravity": config.antigravity_home().is_dir(), "dsh": dsh_cli.is_file()}


def setup(home: Path, *, vault: Path | None = None, hosts: list[str] | None = None, task: bool = True, verify: bool = False) -> Report:
    home = home.resolve()
    report = Report(str(home))
    config_path = home / config.CONFIG_PATH
    if not config_path.is_file() and (verify or vault is None):
        raise SetupError(f"{home} 还没装记忆系统" if verify else "第一次安装要选记忆库放在哪个目录")
    shell_path(home)
    if not home.exists():
        home.mkdir(parents=True)
        if not home.is_relative_to(Path.home().resolve()):
            _private(home)
    config.use(config_path)
    fresh = not config_path.is_file()
    try:
        return _setup(home, vault, hosts, task, verify, report)
    except BaseException:
        if fresh:  # a config is what marks a home installed; a first run that failed leaves the wizard to try again
            config_path.unlink(missing_ok=True)
        raise


def _setup(home: Path, vault: Path | None, hosts: list[str] | None, task: bool, verify: bool, report: Report) -> Report:
    source = payload()
    if source.root != home:
        _copy_payload(source, home, report, verify)
    python = _configure(home, source, vault, hosts, report, verify)
    import memory_local as local
    import memory_vault as vault_module

    report.vault = str(config.vault_root())
    if verify:
        if vault_module.file_bytes(vault_module.RULES) != (vault_module.TEMPLATES / vault_module.RULES).read_bytes():
            report.changed.append("vault:rules")
        if vault_module.needs_table_migration():
            report.changed.append("vault:table")
    else:
        local._settings()  # port and key for the local models, before any hook needs them
        outcome = vault_module.create()
        if outcome != "current":
            report.changed.append(f"vault:{outcome}")
    report.available = available_hosts()
    chosen = config.hosts()
    values = {"memoryctl": shell_path(home / "memoryctl.cmd"), "vault": report.vault,
              "python": shell_path(Path(python)), "runtime": shell_path(home)}
    # Hook and Skill templates come from the payload: a preview copies nothing into the home first.
    templates = source.root / "hosts"
    for host in HOSTS:
        wired = host in chosen and report.available[host]
        if wired:
            report.hosts.append(host)
        _host(host, wired, values, templates, report, verify)
    if task:
        _task(home, python, report, verify)
    return report


# ---- the home's files ----

def _same(source: Path, target: Path) -> bool:
    if not target.is_file():
        return False
    a, b = source.stat(), target.stat()
    if a.st_size != b.st_size:
        return False
    return source.read_bytes() == target.read_bytes() if a.st_size < (1 << 20) else int(a.st_mtime) == int(b.st_mtime)


def _copy_payload(source: Payload, home: Path, report: Report, verify: bool) -> None:
    wanted: set[Path] = set()
    stopped = False
    for origin, place in source.trees:
        single_file = origin.is_file()
        destination = home / place
        files = [origin] if single_file else [p for p in origin.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        for file in files:
            target = destination if single_file else destination / file.relative_to(origin)
            wanted.add(target)
            if _same(file, target):
                continue
            report.changed.append(f"file:{target.relative_to(home).as_posix()}")
            if verify:
                continue
            if place == "llama" and not stopped and config.exists():  # the running server holds its program open
                import memory_local as local

                local.stop()
                stopped = True
            target.parent.mkdir(parents=True, exist_ok=True)
            _retry(lambda: shutil.copy2(file, target))
    for origin, place in source.trees:
        if origin.is_file() or not (home / place).is_dir():
            continue
        for stale in (p for p in (home / place).rglob("*") if p.is_file() and p not in wanted and "__pycache__" not in p.parts):
            report.changed.append(f"stale:{stale.relative_to(home).as_posix()}")
            if not verify:
                _retry(stale.unlink)


def _retry(action) -> None:
    """A hook or the scheduled run may hold a Runtime file for a moment."""
    for attempt in range(20):
        try:
            return action()
        except PermissionError:
            if attempt == 19:
                raise SetupError("记忆系统的文件正被占用，请稍后重试安装") from None
            time.sleep(0.5)


def _configure(home: Path, source: Payload, vault: Path | None, hosts: list[str] | None, report: Report, verify: bool) -> str:
    """Settle the config and return the Python the hooks and the scheduled task run, as setup leaves it."""
    embedded = home / "python" / "python.exe"
    bundled = embedded.is_file() or any(place == "python" for _, place in source.trees)  # a preview copies nothing
    current = config.load() if config.exists() else {}
    changes: dict = {}
    python = str(embedded) if bundled else current.get("python") or sys.executable
    if current.get("python") != python:
        changes["python"] = python
    if vault is not None and Path(current.get("memory_root") or "").resolve() != vault.resolve():
        changes["memory_root"] = vault.resolve().as_posix()
    if hosts is not None and current.get("hosts") != hosts:
        unknown = set(hosts) - set(HOSTS)
        if unknown:
            raise SetupError(f"不认识的宿主：{'、'.join(sorted(unknown))}")
        changes["hosts"] = hosts
    if not current:  # host defaults read the config, so a first one goes in before choosing them
        config.update(changes)
        # DSH waits for the user's consent: wiring it changes its default sandbox for hooks.
        changes.setdefault("hosts", [host for host, present in available_hosts().items() if present and host != "dsh"])
        changes |= {"embedding": {"provider": "off"}, "rerank": {"provider": "off"}}
    report.changed += [f"config:{key}" for key in changes]
    if not verify and changes:
        config.update(changes)
    return python


# ---- hosts ----

def _host(host: str, wired: bool, values: dict, templates: Path, report: Report, verify: bool) -> None:
    host_home = {"claude": config.claude_home(), "codex": config.codex_home(), "antigravity": config.antigravity_config(),
                 "dsh": config.dsh_home()}[host]
    skill = (templates / "skill" / "SKILL.md").read_text(encoding="utf-8")
    text = skill.replace("{{actor}}", host).replace("{{memoryctl}}", values["memoryctl"]).replace("{{vault}}", values["vault"])
    _file(host_home / SKILL, text if wired else None, f"skill:{host}", report, verify)
    template = {"claude": "claude.json", "antigravity": "antigravity.json"}.get(host, "shell.json")
    settings = {"claude": host_home / "settings.json", "codex": host_home / "hooks.json",
                "antigravity": host_home / "hooks.json", "dsh": host_home / "hooks" / "agent-memory.json"}[host]
    wanted = {}
    if wired:
        raw = (templates / "hooks" / template).read_text(encoding="utf-8").replace("{{actor}}", host)
        for key in ("python", "runtime"):
            raw = raw.replace("{{" + key + "}}", values[key])
        wanted = json.loads(raw)
    changed = _hooks(settings, wanted, host == "antigravity", f"hooks:{host}", report, verify)
    if changed and wired and host == "codex" and not verify:
        report.warnings.append("Codex 要先信任记忆 Hook 才会运行：打开 Codex，按提示信任即可")
    if host == "dsh" and (wired or (host_home / "profiles" / config.dsh_profile()).is_dir()):
        _dsh_bridge(host_home, settings, wired, values, templates, report, verify)


def _file(path: Path, text: str | None, label: str, report: Report, verify: bool) -> bool:
    current = path.read_text(encoding="utf-8") if path.is_file() else None
    if current == text:
        return False
    report.changed.append(label)
    if not verify:
        if text is None:
            path.unlink()
            if path.parent.is_dir() and not any(path.parent.iterdir()):
                path.parent.rmdir()
        else:
            # pnpm hard-links package files to its store, so replace the inode.
            state.replace_file(path, text.encode("utf-8"))
    return True


def _hook_text(hook: dict) -> str:
    return " ".join([str(hook.get("command", "")), *[str(arg) for arg in hook.get("args") or [] if arg]])


def merged_hooks(settings: dict, wanted: dict, named: bool) -> dict:
    """Settings with this system's hooks set to `wanted` ({} removes them) and every other hook kept.

    Antigravity groups hooks under names and this system owns the names in its template; the other hosts list
    groups per event, where this system's hooks are told by their command."""
    result = copy.deepcopy(settings)
    if named:
        result.pop("agent-memory", None)
        result.update(wanted)
        return result
    events = result.setdefault("hooks", {})
    for event in [*events, *(name for name in wanted if name not in events)]:
        groups = []
        for group in events.get(event) or []:
            others = [hook for hook in group.get("hooks", []) if not OWNED_HOOK.search(_hook_text(hook))]
            if others:
                groups.append({**group, "hooks": others})
        if event in wanted:
            groups.append({"hooks": [wanted[event]]})
        if groups:
            events[event] = groups
        else:
            events.pop(event, None)
    return result


def _hooks(path: Path, wanted: dict, named: bool, label: str, report: Report, verify: bool) -> bool:
    exists = path.is_file()
    if not exists and not wanted:
        return False
    try:
        current = json.loads(path.read_text(encoding="utf-8")) if exists else {}
    except ValueError as exc:
        raise SetupError(f"{path} 不是有效的 JSON，请先修好：{exc}") from exc
    result = merged_hooks(current, wanted, named)
    if exists and result == current:
        return False
    report.changed.append(label)
    if not verify:
        content = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        state.replace_file(path, content.encode("utf-8"))
    return True


# ---- the scheduled archive run ----

def _task_values(home: Path, python: str) -> dict:
    return {"Command": str(Path(python).with_name("pythonw.exe")), "Arguments": f'-X utf8 "{home / "scripts" / "memoryctl.py"}" sync',
            "WorkingDirectory": str(home), "Interval": "PT15M", "ExecutionTimeLimit": "PT2H", "Description": TASK_DESCRIPTION}


def _task(home: Path, python: str, report: Report, verify: bool) -> None:
    wanted = _task_values(home, python)
    queried = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/XML"], capture_output=True, creationflags=NO_WINDOW, check=False)
    if queried.returncode == 0:
        root = ET.fromstring(queried.stdout.decode("mbcs", errors="replace").split("?>", 1)[-1])
        found = {element.tag.rsplit("}", 1)[-1]: (element.text or "").strip() for element in root.iter()}
        # schtasks prints in the ANSI code page: compare with what that code page can say of the wanted values.
        if all(found.get(key) == value.encode("mbcs", errors="replace").decode("mbcs") for key, value in wanted.items()):
            return
    report.changed.append(f"task:{TASK_NAME}")
    if verify:
        return
    start = dt.datetime.now().replace(microsecond=0).isoformat()
    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{escape(wanted["Description"])}</Description></RegistrationInfo>
  <Triggers><TimeTrigger><Repetition><Interval>{wanted["Interval"]}</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    <StartBoundary>{start}</StartBoundary><Enabled>true</Enabled></TimeTrigger></Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>{wanted["ExecutionTimeLimit"]}</ExecutionTimeLimit><Enabled>true</Enabled></Settings>
  <Actions Context="Author"><Exec><Command>{escape(wanted["Command"])}</Command><Arguments>{escape(wanted["Arguments"])}</Arguments>
    <WorkingDirectory>{escape(wanted["WorkingDirectory"])}</WorkingDirectory></Exec></Actions>
</Task>
"""
    with tempfile.TemporaryDirectory() as scratch:
        definition = Path(scratch) / "task.xml"
        definition.write_text(xml, encoding="utf-16")
        created = subprocess.run(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(definition), "/F"],
                                 capture_output=True, creationflags=NO_WINDOW, check=False)
    if created.returncode != 0:
        raise SetupError(f"注册后台存档任务失败：{created.stderr.decode('mbcs', errors='replace').strip()}")


# ---- DSH's hook bridge ----

def _dsh(arguments: list[str]) -> str:
    cli = config.dsh_app() / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
    # A desktop program marked RUNASADMIN makes a background .cmd exit 0 without output; run it as the invoker.
    env = {**os.environ, "__COMPAT_LAYER": "RunAsInvoker", "DSH_HOME": str(config.dsh_home())}
    completed = subprocess.run([str(cli), *arguments], capture_output=True, text=True, encoding="utf-8", errors="replace",
                               env=env, creationflags=NO_WINDOW, check=False)
    if completed.returncode != 0:
        raise SetupError(f"DSH 命令行出错（{completed.returncode}）：{completed.stderr.strip()[:300]}")
    return completed.stdout


def _dsh_bridge(dsh_home: Path, hooks_file: Path, wired: bool, values: dict, templates: Path, report: Report, verify: bool) -> None:
    sys.path.insert(0, str(templates / "dsh"))
    import prepare

    profile = dsh_home / "profiles" / config.dsh_profile()
    patch = profile / "cordis.patch.yml"
    if not wired:
        if patch.is_file() and prepare.BEGIN in patch.read_text(encoding="utf-8"):
            _file(patch, prepare.profile_text(patch.read_text(encoding="utf-8"), ""), "dsh:patch", report, verify)
        return
    version = _dsh(["--version"]).strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version):
        raise SetupError("DSH 命令行没有给出有效版本号，先确认 DSH 能正常启动")
    packages = (DSH_BRIDGE, "@deepseek-ai/dsh-hook-protocol")  # the bridge's peer, which profiles do not auto-install
    try:
        manifest = json.loads((profile / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    missing = [name for name in packages if (manifest.get("dependencies") or {}).get(name) != version]
    if missing:
        report.changed.append("dsh:plugin")
        if verify:
            return
        _dsh(["plugin", "--profile", config.dsh_profile(), "add", "--save-exact", *(f"{name}@{version}" for name in missing)])
    # The bridge runs hooks without the session's policy, so they fall back to the deployment default.
    # workspace-write cannot be used: on Windows it needs Full control on the root and runs hooks at Low
    # integrity, so the default is full access; sessions keep their own.
    block = "\n".join([
        prepare.BEGIN, "- id: sandbox-policy", "  name: '@deepseek-ai/dsh-sandbox-policy'", "  config:",
        "    mode: danger-full-access", "    workspaceRoot: !!js process.cwd()", "- insert:", "    - id: agent-memory-hooks",
        f"      name: '{DSH_BRIDGE}'", "      config:", f"        configPath: '{shell_path(hooks_file)}'", prepare.END])
    bridge = profile / "node_modules" / DSH_BRIDGE / "lib" / "index.js"
    if not bridge.is_file():
        report.changed.append("dsh:bridge")
        if not verify:
            raise SetupError(f"DSH 的桥接插件没装上：{bridge}")
        return
    try:
        bridge_text = prepare.bridge_text(bridge.read_text(encoding="utf-8"))
        patch_text = prepare.profile_text(patch.read_text(encoding="utf-8") if patch.is_file() else "", block)
    except ValueError as exc:
        raise SetupError(f"DSH 的配置不认识，没有改动：{exc}") from exc
    _file(bridge.with_name("agent-memory-lifecycle.js"), (templates / "dsh" / "lifecycle.js").read_text(encoding="utf-8"),
          "dsh:lifecycle", report, verify)
    _file(bridge, bridge_text, "dsh:bridge", report, verify)
    current = patch.read_text(encoding="utf-8") if patch.is_file() else ""
    # DSH's settings UI may move blank lines around; that is no change.
    if [line.rstrip() for line in current.splitlines() if line.strip()] != [line.rstrip() for line in patch_text.splitlines() if line.strip()]:
        _file(patch, patch_text, "dsh:patch", report, verify)
