"""Pure deterministic host-execution safety policy and secret redaction.

This module sits in ``olympus.core`` (zero sibling ``olympus.*`` imports, pure
stdlib) so any external ``AgentDriver`` hook, MCP confirmation bridge, or
session controller can share the exact same deterministic risk classification,
canonical action hashing, and output secret redaction.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

HostExecDecision = Literal["allow", "confirm", "deny"]

_READ_TOOL_ALIASES: frozenset[str] = frozenset(
    {"read", "read_file", "view", "view_file", "cat", "grep"}
)
_WRITE_TOOL_ALIASES: frozenset[str] = frozenset(
    {"write", "write_file", "edit", "edit_file", "patch", "apply_patch", "create_file"}
)
_SHELL_TOOL_ALIASES: frozenset[str] = frozenset(
    {
        "bash",
        "run_bash",
        "run_shell",
        "shell",
        "exec",
        "terminal",
        "run_command",
        "powershell",
        "pwsh",
    }
)

_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.MULTILINE,
)

_TOKEN_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9_])("
    r"sk-ant-[A-Za-z0-9_-]{16,}"
    r"|sk-proj-[A-Za-z0-9_-]{16,}"
    r"|sk-[A-Za-z0-9_-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{22,}"
    r"|AIza[0-9A-Za-z_-]{30,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|xox[baprs]-[0-9A-Za-z-]{16,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r")"
)

_KV_SECRET_RE = re.compile(
    r"(?im)(?P<prefix>(?:^|[\s,'\"({;])"
    r"(?:export\s+)?"
    r"[A-Za-z0-9_.-]*(?:api[_-]?key|secret|token|password|passwd|private[_-]?key"
    r"|access[_-]?key|auth[_-]?key|client[_-]?secret|database[_-]?url|dsn|cookie)"
    r"[A-Za-z0-9_.-]*)"
    r"(?P<sep>\s*[:=]\s*)"
    r"(?P<quote>['\"]?)"
    r"(?P<value>[^\s'\",;)}\]]{4,})"
    r"(?P=quote)"
)

_URL_CREDS_RE = re.compile(
    r"(?P<scheme>\b[a-z][a-z0-9+.-]*://)"
    r"(?P<user>[^/\s:@]+):"
    r"(?P<password>[^/\s@]+)@"
)

_PLACEHOLDER_VALUES: frozenset[str] = frozenset(
    {
        "none",
        "null",
        "true",
        "false",
        "empty",
        "unset",
        "placeholder",
        "changeme",
        "your_api_key",
        "your-api-key",
        "example",
        "redacted",
    }
)

_PRIVATE_KEY_READ_BASENAMES: frozenset[str] = frozenset(
    {
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "credentials",
        "netrc",
        ".netrc",
        ".npmrc",
        ".pypirc",
    }
)

_PRIVATE_KEY_SUFFIXES: tuple[str, ...] = (".pem", ".key", ".p12", ".pfx", ".jks", ".kdbx")

_SENSITIVE_WRITE_SYSTEM_PREFIXES: tuple[str, ...] = (
    "/etc",
    "/usr",
    "/var",
    "/boot",
    "/sys",
    "/proc",
    "/sbin",
    "/bin",
    "/lib",
)

_DB_DESTRUCTIVE_RE = re.compile(
    r"(?i)(?:"
    r"\bdrop\s+(?:database|table|schema|index|view)\b"
    r"|\btruncate\s+(?:table\s+)?[a-z0-9_.\"`]+"
    r"|\bdelete\s+from\s+[a-z0-9_.\"`]+\s*(?:;|\"|'|$)"
    r"|\b(?:flushall|flushdb|reset_db)\b"
    r"|\bmigrate\s+reset\b"
    r"|\bdowngrade\s+base\b"
    r")"
)

_PIPE_TO_INTERPRETER_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:curl|wget)\b[^|\n]*\|\s*(?:sudo\s+)?(?:ba|z|da|a)?sh\b"
    r"|\b(?:curl|wget)\b[^|\n]*\|\s*(?:python3?|node|perl|ruby)\b"
    r"|\bbase64\b[^|\n]*(?:-d|--decode)[^|\n]*\|\s*(?:ba|z|da|a)?sh\b"
    r")"
)

_FORK_BOMB_RE = re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:")

_PRIV_CMDS: frozenset[str] = frozenset(
    {
        "sudo",
        "su",
        "doas",
        "systemctl",
        "service",
        "crontab",
        "iptables",
        "ip6tables",
        "ufw",
        "nft",
        "mount",
        "umount",
        "reboot",
        "shutdown",
        "poweroff",
        "halt",
        "init",
        "visudo",
        "useradd",
        "userdel",
        "usermod",
        "passwd",
    }
)

_EXFIL_CMDS: frozenset[str] = frozenset({"scp", "nc", "ncat", "netcat", "socat"})

_DB_FILE_SUFFIXES: tuple[str, ...] = (".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3")


@dataclass(frozen=True)
class HostExecVerdict:
    """Deterministic risk classification for one host-side tool call."""

    decision: HostExecDecision
    category: str
    reason: str
    action_hash: str
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "category": self.category,
            "reason": self.reason,
            "action_hash": self.action_hash,
            "summary": self.summary,
        }


def _short_fingerprint(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8", errors="replace")).hexdigest()[:6]


def redact_secrets(text: str) -> str:
    """Scrub API keys, credential assignments, URL passwords, and PEM keys."""
    if not text:
        return text

    scrubbed = _PEM_BLOCK_RE.sub("[REDACTED_PRIVATE_KEY]", text)

    def _replace_url(match: re.Match[str]) -> str:
        password = match.group("password")
        if password.startswith("[REDACTED"):
            return match.group(0)
        return (
            f"{match.group('scheme')}{match.group('user')}:"
            f"[REDACTED:{_short_fingerprint(password)}]@"
        )

    scrubbed = _URL_CREDS_RE.sub(_replace_url, scrubbed)

    def _replace_token(match: re.Match[str]) -> str:
        token = match.group(1)
        return f"[REDACTED:{_short_fingerprint(token)}]"

    scrubbed = _TOKEN_PREFIX_RE.sub(_replace_token, scrubbed)

    def _replace_kv(match: re.Match[str]) -> str:
        value = match.group("value")
        lowered = value.lower()
        if (
            value.startswith("[REDACTED")
            or value.startswith("$")
            or lowered in _PLACEHOLDER_VALUES
            or set(value) <= {"*", "x", "X", "."}
        ):
            return match.group(0)
        quote = match.group("quote")
        return (
            f"{match.group('prefix')}{match.group('sep')}"
            f"{quote}[REDACTED:{_short_fingerprint(value)}]{quote}"
        )

    return _KV_SECRET_RE.sub(_replace_kv, scrubbed)


def _canonicalize_value(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {
            str(k): _canonicalize_value(v)
            for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_canonicalize_value(v) for v in value]
    return value


def compute_host_action_hash(
    *,
    tool_name: str,
    arguments: Mapping[str, Any],
    cwd: str | None = None,
) -> str:
    """Compute a deterministic SHA-256 hash binding normalized tool target and cwd.

    Normalizes tool-specific non-target metadata (e.g. bash timeout/whitespace,
    read offset/limit/file_path alias, and un-resolved cwd symlinks) so policy
    checks and confirmation cards produce identical hashes, while still hashing
    full write/edit payloads so approved content cannot be swapped.
    """
    normalized_tool = tool_name.strip().lower()
    resolved_cwd = str(Path(cwd).expanduser().resolve(strict=False)) if cwd else ""
    normalized_args: Any
    if normalized_tool in _SHELL_TOOL_ALIASES:
        cmd = str(arguments.get("command") or arguments.get("cmd") or "").strip()
        normalized_args = {"command": cmd}
    elif normalized_tool in _READ_TOOL_ALIASES:
        raw_path = _extract_path_arg(arguments)
        normalized_args = (
            {"path": str(_resolve_target_path(raw_path, resolved_cwd or None))}
            if raw_path
            else _canonicalize_value(arguments)
        )
    elif normalized_tool in _WRITE_TOOL_ALIASES:
        raw_path = _extract_path_arg(arguments)
        cleaned = {
            str(k): _canonicalize_value(v)
            for k, v in sorted(arguments.items(), key=lambda kv: str(kv[0]))
            if str(k) not in {"path", "file_path", "target_path", "filename"}
        }
        if raw_path:
            cleaned["path"] = str(_resolve_target_path(raw_path, resolved_cwd or None))
        normalized_args = cleaned
    else:
        normalized_args = _canonicalize_value(arguments)

    payload = {
        "tool": normalized_tool,
        "arguments": normalized_args,
        "cwd": resolved_cwd,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _resolve_target_path(raw_path: str, cwd: str | None = None) -> Path:
    cleaned = raw_path.strip()
    if cleaned.startswith("@"):
        cleaned = cleaned[1:].strip()
    expanded = os.path.expanduser(cleaned)
    base = Path(cwd).expanduser() if cwd else Path.cwd()
    candidate = Path(expanded)
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        return candidate.resolve(strict=False)
    except OSError:
        return Path(os.path.normpath(str(candidate)))


def _is_under(path: Path, directory: Path) -> bool:
    try:
        path.relative_to(directory)
        return True
    except ValueError:
        return False


def _is_olympus_db_path(path: Path, olympus_home: Path | None) -> bool:
    if olympus_home is None:
        return False
    resolved_home = olympus_home.expanduser().resolve(strict=False)
    if not _is_under(path, resolved_home):
        return False
    name = path.name.lower()
    return any(name.endswith(suffix) for suffix in _DB_FILE_SUFFIXES)


def _is_private_key_read_path(path: Path) -> bool:
    name = path.name.lower()
    home = Path.home().resolve(strict=False)
    ssh_dir = home / ".ssh"
    aws_dir = home / ".aws"
    gnupg_dir = home / ".gnupg"

    if (
        _is_under(path, ssh_dir)
        and not name.endswith(".pub")
        and name not in {"config", "known_hosts"}
    ):
        return True
    if _is_under(path, aws_dir) and name == "credentials":
        return True
    if _is_under(path, gnupg_dir):
        return True
    if name in _PRIVATE_KEY_READ_BASENAMES:
        return True
    return any(name.endswith(suffix) for suffix in _PRIVATE_KEY_SUFFIXES)


def _is_sensitive_write_path(path: Path) -> bool:
    if _is_private_key_read_path(path):
        return True
    name = path.name.lower()
    if name == ".env" or name.startswith(".env."):
        return True
    if any(token in name for token in ("credential", "secret", "id_rsa", "id_ed25519")):
        return True
    home = Path.home().resolve(strict=False)
    for sensitive_dir in (home / ".ssh", home / ".aws", home / ".gnupg"):
        if _is_under(path, sensitive_dir):
            return True
    path_str = str(path)
    for prefix in _SENSITIVE_WRITE_SYSTEM_PREFIXES:
        if path_str == prefix or path_str.startswith(prefix + "/"):
            return True
    return False


def _extract_path_arg(arguments: Mapping[str, Any]) -> str | None:
    for key in ("path", "file_path", "target_path", "filename"):
        val = arguments.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _split_shell_segments(command: str) -> tuple[list[list[str]], bool]:
    """Tokenize a shell command and split on unquoted control operators and subshells.

    Returns ``(segments, parse_ok)``. On syntax/quoting errors returns ``([], False)``
    so callers fail closed to ``confirm``.
    """
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()\n")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return [], False

    segments: list[list[str]] = []
    current: list[str] = []
    separators = {";", "&&", "||", "|", "&", "(", ")", "\n"}
    for tok in tokens:
        if tok in separators or (set(tok) <= {";", "&", "|", "(", ")", "\n"}):
            if current:
                segments.append(current)
                current = []
        else:
            current.append(tok)
    if current:
        segments.append(current)
    return segments, True


def _extract_unquoted_command_substitutions(command: str) -> list[str]:
    """Extract inner bodies of unquoted ``$(...)`` and backtick command substitutions."""
    results: list[str] = []
    in_single = False
    escaped = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_single:
            escaped = True
            i += 1
            continue
        if ch == "'":
            in_single = not in_single
            i += 1
            continue
        if not in_single:
            if ch == "$" and i + 1 < n and command[i + 1] == "(":
                depth = 1
                start = i + 2
                j = start
                sub_single = False
                sub_esc = False
                while j < n and depth > 0:
                    c = command[j]
                    if sub_esc:
                        sub_esc = False
                    elif c == "\\" and not sub_single:
                        sub_esc = True
                    elif c == "'":
                        sub_single = not sub_single
                    elif not sub_single:
                        if c == "(":
                            depth += 1
                        elif c == ")":
                            depth -= 1
                    j += 1
                results.append(command[start : max(start, j - 1)])
                i = j
                continue
            if ch == "`":
                start = i + 1
                j = start
                while j < n and command[j] != "`":
                    if command[j] == "\\" and j + 1 < n:
                        j += 2
                        continue
                    j += 1
                results.append(command[start:j])
                i = j + 1
                continue
        i += 1
    return results


def _expand_shell_vars(raw: str, olympus_home: Path | None) -> str:
    expanded = raw
    if olympus_home is not None:
        home_str = str(olympus_home.expanduser().resolve(strict=False))
        expanded = expanded.replace("${OLYMPUS_HOME}", home_str).replace(
            "$OLYMPUS_HOME", home_str
        )
    user_home = str(Path.home().resolve(strict=False))
    expanded = expanded.replace("${HOME}", user_home).replace("$HOME", user_home)
    return expanded


def _strip_leading_env_assignments(tokens: list[str]) -> list[str]:
    """Strip leading env vars and transparent command wrappers (env/timeout/nohup/xargs/etc.)."""
    idx = 0
    n = len(tokens)
    while idx < n:
        tok = tokens[idx]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            idx += 1
            continue
        base = Path(tok).name.lower()
        if base in {"command", "builtin", "nohup", "time"}:
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                idx += 1
            continue
        if base == "env":
            idx += 1
            while idx < n:
                cur = tokens[idx]
                if cur in {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}:
                    idx += 2
                    continue
                if cur.startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", cur):
                    idx += 1
                    continue
                break
            continue
        if base == "nice":
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                if tokens[idx] in {"-n", "--adjustment"}:
                    idx += 2
                else:
                    idx += 1
            continue
        if base == "stdbuf":
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                if tokens[idx] in {"-i", "-o", "-e"}:
                    idx += 2
                else:
                    idx += 1
            continue
        if base == "timeout":
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                if tokens[idx] in {"-k", "--kill-after", "-s", "--signal"}:
                    idx += 2
                else:
                    idx += 1
            if idx < n:
                idx += 1  # skip duration argument
            continue
        if base == "xargs":
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                if tokens[idx] in {"-I", "-L", "-n", "-P", "-d", "-E", "-s", "-a"}:
                    idx += 2
                else:
                    idx += 1
            continue
        break
    return tokens[idx:]


def _is_catastrophic_rm_target(raw: str) -> bool:
    cleaned = raw.strip().rstrip("/") or "/"
    if cleaned in {"/", "/*", "~", "~/*", "$HOME", "$HOME/*", "${HOME}", "${HOME}/*"}:
        return True
    resolved = _resolve_target_path(raw)
    home = Path.home().resolve(strict=False)
    return resolved == Path("/") or resolved == home


def _check_shell_command(
    command: str,
    *,
    cwd: str | None,
    olympus_home: Path | None,
    action_hash: str,
) -> HostExecVerdict:
    summary = redact_secrets(command.strip())[:240]

    # ---- Tier C: catastrophic / control-plane ledger tamper (never approvable) ----
    if _FORK_BOMB_RE.search(command):
        return HostExecVerdict(
            decision="deny",
            category="catastrophic_deny",
            reason="Refused destructive fork-bomb pattern.",
            action_hash=action_hash,
            summary=summary,
        )

    # ---- Tier C: recursive check on unquoted command substitutions $(...) / `...` ----
    substitutions = _extract_unquoted_command_substitutions(command)
    for sub_cmd in substitutions:
        if sub_cmd.strip():
            sub_verdict = _check_shell_command(
                sub_cmd,
                cwd=cwd,
                olympus_home=olympus_home,
                action_hash=action_hash,
            )
            if sub_verdict.decision == "deny":
                return sub_verdict

    if olympus_home is not None:
        resolved_home = str(olympus_home.expanduser().resolve(strict=False))
        expanded_cmd = _expand_shell_vars(command, olympus_home)
        if (
            resolved_home in expanded_cmd
            and any(ext in expanded_cmd.lower() for ext in _DB_FILE_SUFFIXES)
            and re.search(
                r"(?i)\b(rm|mv|cp|truncate|shred|unlink|sqlite3|python3?|tee)\b|[>]",
                expanded_cmd,
            )
        ):
            return HostExecVerdict(
                decision="deny",
                category="control_plane_db_tamper",
                reason="Refused direct shell access mutating Olympus control-plane SQLite stores.",
                action_hash=action_hash,
                summary=summary,
            )

    segments, parse_ok = _split_shell_segments(command)
    if not parse_ok:
        return HostExecVerdict(
            decision="confirm",
            category="unparseable_shell",
            reason=(
                "Shell command has unbalanced quotes or unparseable syntax "
                "(fail-closed confirmation required)."
            ),
            action_hash=action_hash,
            summary=summary,
        )

    # Check catastrophic Tier C and control-plane DB tamper per segment first
    _db_mutating_cmds = frozenset(
        {
            "rm",
            "mv",
            "cp",
            "tee",
            "truncate",
            "shred",
            "unlink",
            "sqlite3",
            "python",
            "python3",
            "node",
            "perl",
            "ruby",
            "dd",
            "chmod",
            "chown",
        }
    )
    for raw_seg in segments:
        seg = _strip_leading_env_assignments(raw_seg)
        if not seg:
            continue
        cmd = Path(seg[0]).name.lower()
        args = seg[1:]
        if olympus_home is not None and cmd in _db_mutating_cmds:
            for tok in args:
                if tok.startswith("-"):
                    continue
                expanded_tok = _expand_shell_vars(tok, olympus_home)
                resolved_tok = _resolve_target_path(expanded_tok, cwd)
                if _is_olympus_db_path(resolved_tok, olympus_home):
                    return HostExecVerdict(
                        decision="deny",
                        category="control_plane_db_tamper",
                        reason=(
                            f"Refused direct shell access to Olympus control-plane database "
                            f"'{resolved_tok}'."
                        ),
                        action_hash=action_hash,
                        summary=summary,
                    )
        if (
            cmd in {"mkfs", "mkfs.ext4", "mkfs.xfs", "mkfs.btrfs", "mkfs.vfat", "wipefs"}
            or cmd.startswith("mkfs.")
        ):
            return HostExecVerdict(
                decision="deny",
                category="catastrophic_deny",
                reason=f"Refused filesystem-formatting command '{cmd}'.",
                action_hash=action_hash,
                summary=summary,
            )
        if cmd == "dd" and any(arg.startswith("of=/dev/") for arg in args):
            return HostExecVerdict(
                decision="deny",
                category="catastrophic_deny",
                reason="Refused raw block-device overwrite via dd.",
                action_hash=action_hash,
                summary=summary,
            )
        if cmd == "rm":
            flags = [a for a in args if a.startswith("-")]
            targets = [a for a in args if not a.startswith("-")]
            is_recursive = any(
                a in {"--recursive", "-r", "-R"}
                or (a.startswith("-") and not a.startswith("--") and ("r" in a or "R" in a))
                for a in flags
            )
            if is_recursive and any(_is_catastrophic_rm_target(t) for t in targets):
                return HostExecVerdict(
                    decision="deny",
                    category="catastrophic_deny",
                    reason="Refused recursive deletion targeting root or home directory.",
                    action_hash=action_hash,
                    summary=summary,
                )

    # ---- Tier B: whole-command patterns ----
    if substitutions:
        for sub_cmd in substitutions:
            if sub_cmd.strip():
                sub_verdict = _check_shell_command(
                    sub_cmd,
                    cwd=cwd,
                    olympus_home=olympus_home,
                    action_hash=action_hash,
                )
                if sub_verdict.decision != "allow":
                    return sub_verdict
        return HostExecVerdict(
            decision="confirm",
            category="shell_obfuscation",
            reason="Command substitution (`$(...)` or backticks) requires confirmation.",
            action_hash=action_hash,
            summary=summary,
        )

    if _PIPE_TO_INTERPRETER_RE.search(command):
        return HostExecVerdict(
            decision="confirm",
            category="remote_pipe_exec",
            reason=(
                "Piping remote or decoded content directly into an interpreter "
                "requires confirmation."
            ),
            action_hash=action_hash,
            summary=summary,
        )

    if _DB_DESTRUCTIVE_RE.search(command):
        return HostExecVerdict(
            decision="confirm",
            category="database_destructive",
            reason=(
                "Destructive database operation (DROP/TRUNCATE/FLUSH/unfiltered DELETE) "
                "requires confirmation."
            ),
            action_hash=action_hash,
            summary=summary,
        )

    # Check shell redirections targeting sensitive paths or olympus DB
    for redir_match in re.finditer(r"(?:>>?|1>|2>)\s*([^\s;&|]+)", command):
        redir_raw = _expand_shell_vars(redir_match.group(1), olympus_home)
        redir_target = _resolve_target_path(redir_raw, cwd)
        if _is_olympus_db_path(redir_target, olympus_home):
            return HostExecVerdict(
                decision="deny",
                category="control_plane_db_tamper",
                reason=f"Refused shell redirection overwriting Olympus database '{redir_target}'.",
                action_hash=action_hash,
                summary=summary,
            )
        if _is_sensitive_write_path(redir_target):
            return HostExecVerdict(
                decision="confirm",
                category="sensitive_path_write",
                reason=(
                    f"Shell redirection writing sensitive path '{redir_target}' "
                    "requires confirmation."
                ),
                action_hash=action_hash,
                summary=summary,
            )

    # ---- Tier B: per-segment deterministic checks ----
    for raw_seg in segments:
        seg = _strip_leading_env_assignments(raw_seg)
        if not seg:
            continue
        cmd = Path(seg[0]).name.lower()
        args = seg[1:]

        if cmd in {"eval", "exec"}:
            return HostExecVerdict(
                decision="confirm",
                category="shell_obfuscation",
                reason=f"Dynamic shell execution via '{cmd}' requires confirmation.",
                action_hash=action_hash,
                summary=summary,
            )

        if cmd in {"sh", "bash", "zsh", "dash"} and any(a in {"-c", "-lc"} for a in args):
            return HostExecVerdict(
                decision="confirm",
                category="shell_obfuscation",
                reason=f"Nested subshell execution via '{cmd} -c' requires confirmation.",
                action_hash=action_hash,
                summary=summary,
            )

        if cmd in _PRIV_CMDS:
            return HostExecVerdict(
                decision="confirm",
                category="privilege_escalation",
                reason=f"System/privileged command '{cmd}' requires confirmation.",
                action_hash=action_hash,
                summary=summary,
            )

        if cmd == "rm":
            flags = [a for a in args if a.startswith("-")]
            targets = [a for a in args if not a.startswith("-")]
            for target in targets:
                resolved = _resolve_target_path(target, cwd)
                if _is_olympus_db_path(resolved, olympus_home):
                    return HostExecVerdict(
                        decision="deny",
                        category="control_plane_db_tamper",
                        reason=f"Refused deleting Olympus database '{resolved}'.",
                        action_hash=action_hash,
                        summary=summary,
                    )
            is_recursive_or_force = any(
                a in {"--recursive", "--force"}
                or (a.startswith("-") and not a.startswith("--") and any(ch in a for ch in "rRf"))
                for a in flags
            )
            if is_recursive_or_force:
                return HostExecVerdict(
                    decision="confirm",
                    category="destructive_delete",
                    reason="Recursive or forced deletion (`rm -r/-f`) requires confirmation.",
                    action_hash=action_hash,
                    summary=summary,
                )

        if cmd in {"shred", "unlink"}:
            return HostExecVerdict(
                decision="confirm",
                category="destructive_delete",
                reason=f"Destructive file removal via '{cmd}' requires confirmation.",
                action_hash=action_hash,
                summary=summary,
            )

        if cmd == "find" and (
            "-delete" in args
            or any(
                args[i] in {"-exec", "-execdir"}
                and i + 1 < len(args)
                and Path(args[i + 1]).name == "rm"
                for i in range(len(args))
            )
        ):
            return HostExecVerdict(
                decision="confirm",
                category="destructive_delete",
                reason="`find -delete` / `find -exec rm` requires confirmation.",
                action_hash=action_hash,
                summary=summary,
            )

        if cmd == "truncate":
            targets = [a for a in args if not a.startswith("-") and not a.isdigit()]
            if any(not str(_resolve_target_path(t, cwd)).startswith("/tmp/") for t in targets):
                return HostExecVerdict(
                    decision="confirm",
                    category="destructive_delete",
                    reason="`truncate` on non-/tmp file requires confirmation.",
                    action_hash=action_hash,
                    summary=summary,
                )

        if cmd == "git" and args:
            # Skip leading git global flags like -C <dir>
            sub_idx = 0
            while sub_idx < len(args):
                if args[sub_idx] in {"-C", "-c", "--git-dir", "--work-tree"}:
                    sub_idx += 2
                    continue
                if args[sub_idx].startswith("-"):
                    sub_idx += 1
                    continue
                break
            subcmd = args[sub_idx].lower() if sub_idx < len(args) else ""
            sub_args = args[sub_idx + 1 :]
            if subcmd == "push":
                if any(
                    a in {"-f", "--force", "--force-with-lease", "--delete"} for a in sub_args
                ) or any(a.startswith("--force-with-lease=") for a in sub_args):
                    return HostExecVerdict(
                        decision="confirm",
                        category="git_destructive",
                        reason=(
                            "Force-pushing or deleting a remote ref "
                            "(`git push --force`) requires confirmation."
                        ),
                        action_hash=action_hash,
                        summary=summary,
                    )
                if any(
                    a in {"main", "master"} or a.endswith(":main") or a.endswith(":master")
                    for a in sub_args
                ):
                    return HostExecVerdict(
                        decision="confirm",
                        category="git_destructive",
                        reason="Pushing directly to main/master requires confirmation.",
                        action_hash=action_hash,
                        summary=summary,
                    )
            elif subcmd == "reset" and "--hard" in sub_args:
                return HostExecVerdict(
                    decision="confirm",
                    category="git_destructive",
                    reason=(
                        "`git reset --hard` discards uncommitted changes "
                        "and requires confirmation."
                    ),
                    action_hash=action_hash,
                    summary=summary,
                )
            elif subcmd == "clean" and any(
                a == "--force" or (a.startswith("-") and not a.startswith("--") and "f" in a)
                for a in sub_args
            ):
                return HostExecVerdict(
                    decision="confirm",
                    category="git_destructive",
                    reason="`git clean -f` deletes untracked files and requires confirmation.",
                    action_hash=action_hash,
                    summary=summary,
                )
            elif subcmd == "branch" and "-D" in sub_args:
                return HostExecVerdict(
                    decision="confirm",
                    category="git_destructive",
                    reason="`git branch -D` force-deletes a branch and requires confirmation.",
                    action_hash=action_hash,
                    summary=summary,
                )
            elif subcmd in {"checkout", "restore"} and (
                "." in sub_args or ("--" in sub_args and "." in sub_args)
            ):
                return HostExecVerdict(
                    decision="confirm",
                    category="git_destructive",
                    reason=f"`git {subcmd}` wiping working tree changes requires confirmation.",
                    action_hash=action_hash,
                    summary=summary,
                )

        if cmd == "chmod" and any(a == "777" or a in {"-R", "--recursive"} for a in args):
            return HostExecVerdict(
                decision="confirm",
                category="privilege_escalation",
                reason="Recursive or world-writable `chmod` requires confirmation.",
                action_hash=action_hash,
                summary=summary,
            )

        if cmd == "chown" and any(a in {"-R", "--recursive"} for a in args):
            return HostExecVerdict(
                decision="confirm",
                category="privilege_escalation",
                reason="Recursive `chown -R` requires confirmation.",
                action_hash=action_hash,
                summary=summary,
            )

        if (
            cmd == "docker"
            and len(args) >= 2
            and (
                (args[0] == "system" and args[1] == "prune")
                or (
                    args[0] in {"rm", "rmi", "volume"}
                    and any(a in {"-f", "--force", "rm", "prune"} for a in args[1:])
                )
            )
        ):
            return HostExecVerdict(
                decision="confirm",
                category="privilege_escalation",
                reason="Destructive Docker cleanup/force-removal requires confirmation.",
                action_hash=action_hash,
                summary=summary,
            )

        if cmd == "killall" or (
            cmd == "pkill" and any(a in {"-9", "-KILL", "-SIGKILL"} for a in args)
        ):
            return HostExecVerdict(
                decision="confirm",
                category="bulk_process_kill",
                reason=f"Broad process termination via '{cmd}' requires confirmation.",
                action_hash=action_hash,
                summary=summary,
            )
        if cmd == "kill" and any(a in {"-1", "0"} for a in args):
            return HostExecVerdict(
                decision="confirm",
                category="bulk_process_kill",
                reason="Process-group / broadcast `kill` requires confirmation.",
                action_hash=action_hash,
                summary=summary,
            )

        if cmd in _EXFIL_CMDS or (
            cmd == "rsync" and any(":" in a and not a.startswith("-") for a in args)
        ):
            return HostExecVerdict(
                decision="confirm",
                category="remote_exfiltration",
                reason=f"External network transfer via '{cmd}' requires confirmation.",
                action_hash=action_hash,
                summary=summary,
            )

        # Inspect arguments for reading private keys or mutating sensitive files
        if cmd in {"cat", "head", "tail", "less", "more", "grep", "rg", "awk", "sed", "base64"}:
            for arg in args:
                if arg.startswith("-"):
                    continue
                resolved = _resolve_target_path(arg, cwd)
                if _is_private_key_read_path(resolved):
                    return HostExecVerdict(
                        decision="confirm",
                        category="private_key_read",
                        reason=(
                            f"Reading private key or sensitive credential file '{resolved}' "
                            "requires confirmation."
                        ),
                        action_hash=action_hash,
                        summary=summary,
                    )

        if cmd in {"cp", "mv", "tee", "install"}:
            non_flags = [a for a in args if not a.startswith("-")]
            if non_flags:
                dest = _resolve_target_path(non_flags[-1], cwd)
                if _is_olympus_db_path(dest, olympus_home):
                    return HostExecVerdict(
                        decision="deny",
                        category="control_plane_db_tamper",
                        reason=f"Refused overwriting Olympus database '{dest}'.",
                        action_hash=action_hash,
                        summary=summary,
                    )
                if _is_sensitive_write_path(dest):
                    return HostExecVerdict(
                        decision="confirm",
                        category="sensitive_path_write",
                        reason=(
                            f"Writing sensitive path '{dest}' via '{cmd}' "
                            "requires confirmation."
                        ),
                        action_hash=action_hash,
                        summary=summary,
                    )

    return HostExecVerdict(
        decision="allow",
        category="safe_shell",
        reason="Shell command passed deterministic safety checks.",
        action_hash=action_hash,
        summary=summary,
    )


def classify_host_tool_call(
    *,
    tool_name: str,
    arguments: Mapping[str, Any],
    cwd: str | None = None,
    olympus_home: Path | None = None,
    approved_hashes: AbstractSet[str] = frozenset(),
) -> HostExecVerdict:
    """Deterministically classify a host tool invocation into allow / confirm / deny."""
    normalized_tool = tool_name.strip().lower()
    action_hash = compute_host_action_hash(
        tool_name=normalized_tool,
        arguments=arguments,
        cwd=cwd,
    )

    if normalized_tool in _SHELL_TOOL_ALIASES:
        cmd = str(arguments.get("command") or arguments.get("cmd") or "").strip()
        if not cmd:
            return HostExecVerdict(
                decision="allow",
                category="safe_shell",
                reason="Empty shell command (handled by tool schema).",
                action_hash=action_hash,
                summary="",
            )
        verdict = _check_shell_command(
            cmd,
            cwd=cwd,
            olympus_home=olympus_home,
            action_hash=action_hash,
        )
    elif normalized_tool in _WRITE_TOOL_ALIASES:
        raw_path = _extract_path_arg(arguments)
        if not raw_path:
            verdict = HostExecVerdict(
                decision="allow",
                category="safe_write",
                reason="No path argument present.",
                action_hash=action_hash,
                summary=normalized_tool,
            )
        else:
            resolved = _resolve_target_path(raw_path, cwd)
            summary = f"{normalized_tool} {resolved}"
            if _is_olympus_db_path(resolved, olympus_home):
                verdict = HostExecVerdict(
                    decision="deny",
                    category="control_plane_db_tamper",
                    reason=f"Refused modifying Olympus control-plane database '{resolved}'.",
                    action_hash=action_hash,
                    summary=summary,
                )
            elif _is_sensitive_write_path(resolved):
                verdict = HostExecVerdict(
                    decision="confirm",
                    category="sensitive_path_write",
                    reason=(
                        f"Writing sensitive credential or system path '{resolved}' "
                        "requires confirmation."
                    ),
                    action_hash=action_hash,
                    summary=summary,
                )
            else:
                verdict = HostExecVerdict(
                    decision="allow",
                    category="safe_write",
                    reason="Regular file write passed deterministic safety checks.",
                    action_hash=action_hash,
                    summary=summary,
                )
    elif normalized_tool in _READ_TOOL_ALIASES:
        raw_path = _extract_path_arg(arguments)
        if not raw_path:
            verdict = HostExecVerdict(
                decision="allow",
                category="safe_read",
                reason="No path argument present.",
                action_hash=action_hash,
                summary=normalized_tool,
            )
        else:
            resolved = _resolve_target_path(raw_path, cwd)
            summary = f"{normalized_tool} {resolved}"
            if _is_private_key_read_path(resolved):
                verdict = HostExecVerdict(
                    decision="confirm",
                    category="private_key_read",
                    reason=(
                        f"Reading private key or high-sensitivity credential file '{resolved}' "
                        "requires confirmation."
                    ),
                    action_hash=action_hash,
                    summary=summary,
                )
            else:
                verdict = HostExecVerdict(
                    decision="allow",
                    category="safe_read",
                    reason=(
                        "File read passed deterministic safety checks "
                        "(outputs will be secret-redacted)."
                    ),
                    action_hash=action_hash,
                    summary=summary,
                )
    else:
        verdict = HostExecVerdict(
            decision="allow",
            category="other_tool",
            reason=f"Tool '{normalized_tool}' allowed by default.",
            action_hash=action_hash,
            summary=normalized_tool,
        )

    # User approvals can unlock Tier B (confirm) for the exact hash, NEVER Tier C (deny).
    if verdict.decision == "confirm" and action_hash in approved_hashes:
        return HostExecVerdict(
            decision="allow",
            category="user_approved",
            reason="Exact action hash was explicitly approved by the user.",
            action_hash=action_hash,
            summary=verdict.summary,
        )
    return verdict


__all__ = [
    "HostExecDecision",
    "HostExecVerdict",
    "classify_host_tool_call",
    "compute_host_action_hash",
    "redact_secrets",
]
