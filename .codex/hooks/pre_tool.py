"""Check common shell and patch operations. This is not a sandbox."""

import json
import re
import sys

from quality_check import check

SECRET = re.compile(
    r"(?i)(?:^|[\\/])(?:\.env(?:\..*)?|\.netrc|\.npmrc|credentials\.json|id_rsa|id_ed25519)$"
    r"|\.(?:pem|key|pfx|p12)$"
)
PATCH_PATH = re.compile(r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+)$", re.MULTILINE)
GIT = r"(?:^|[;&|\n(]\s*|&\s*)git(?:\.exe)?\s+(?:(?:-C|-c|--git-dir|--work-tree)\s+(?:\"[^\"]+\"|'[^']+'|\S+)\s+|--\S+\s+)*"
COMMIT = re.compile(GIT + r"commit(?:\s|$|[;&|])", re.I | re.M)
UNSAFE = re.compile(
    GIT
    + r"(?:push\b[^;&|\n]*(?:\s(?:--force|-f|\+main|\+master)\b)|reset\s+--hard|clean\s+-\w*f|checkout\s+--\s+\.|restore\s+\.)"
    r"|(?:^|[;&|\n])\s*(?:printenv\b|env\b|set(?:\s|$)|(?:get-childitem|dir)\s+env:"
    r"|shutdown\b|reboot\b|poweroff\b|halt\b|killall\b|taskkill\s+/f\s+/im|kill\s+-9\s+-1"
    r"|rm\s+-(?:rf|fr|r)\s+(?:/|~|\*|\.{1,2})(?:\s|$)|rmdir\s+/s|del\s+/s\s+/q|format\s|fdisk\b|mkfs\b|dd\s+if="
    r"|(?:s?ftp|scp|ncat|nc)\s|rsync\s+[^;\n]*:|(?:curl|wget)(?:\.exe)?\s+[^;\n]*(?:-X\s*POST|--post|--upload|--data\S*\s*@|-d\s*@))"
    r"|\b(?:echo|write-output|write-host)\s+.*\$\S*(?:key|secret|token|password)",
    re.I | re.M,
)


def reason(payload: dict) -> str:
    command = payload["tool_input"]["command"]
    if payload["tool_name"] == "apply_patch":
        if any(SECRET.search(path.strip()) for path in PATCH_PATH.findall(command)):
            return "Protected credential file."
        return ""
    command = command.strip()
    if UNSAFE.search(command):
        return "Command conflicts with the DRAUGHTS repository safeguards."
    for part in re.split(r"[;&|\n]", command):
        if not re.match(r"\s*(?:cat|type|get-content|gc|git\s+add)\s", part, re.I):
            continue
        if any(SECRET.search(arg.strip("'\"")) for arg in part.split()) or re.search(
            r"credentials|secret|password|token|api_?key", part, re.I
        ):
            return "Do not read or stage credentials."
    if COMMIT.search(command):
        return check()
    return ""


if __name__ == "__main__":
    try:
        error = reason(json.load(sys.stdin.buffer))
    except (ValueError, KeyError, TypeError) as exc:
        error = f"Invalid hook input: {exc}"
    if error:
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": error,
                    }
                }
            )
        )
