import json
import re


MAX_DIAGNOSTIC_BYTES = 65536
_SOURCE = re.compile(r"^\s*(?:\d+\s*\||\|\s*[\^~])")
_SECRET = re.compile(r"password|passwd|credential|api[_-]?key|secret|token", re.I)
_DIAGNOSTIC = re.compile(
    r"error|failed|failure|undefined reference|not found|no such|exception|"
    r"exit (?:code|status)|timed out|overflow|exceed|inspect .*\.log",
    re.I,
)
_LITERAL = re.compile(r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""")


def diagnostic_text(*outputs):
    lines = []
    for output in outputs:
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        for line in str(output or "").splitlines():
            if line.lstrip().startswith("{"):
                try:
                    value = json.loads(line)
                except json.JSONDecodeError:
                    pass
                else:
                    if isinstance(value, dict) and isinstance(value.get("error"), str):
                        lines.extend(diagnostic_text(value["error"]).splitlines())
                        continue
            if _SOURCE.search(line) or not _DIAGNOSTIC.search(line):
                continue
            if _SECRET.search(line):
                line = "[credential-related diagnostic omitted]"
            else:
                line = _LITERAL.sub("[quoted value omitted]", line)
            lines.append(line[:2000])
    encoded = "\n".join(lines).encode("utf-8")
    return encoded[:MAX_DIAGNOSTIC_BYTES].decode("utf-8", "ignore")
