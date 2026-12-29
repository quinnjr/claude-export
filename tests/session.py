"""Synthetic Claude Code transcripts for the tests: records in the order and
key order Claude Code writes them, with the copies it sends to the model."""

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

TOOL = Path(os.environ.get("CLAUDE_EXPORT_TOOL") or Path(__file__).resolve().parent.parent / "claude-export")  # (another copy to test: CLAUDE_EXPORT_TOOL)


def load_tool():
    loader = importlib.machinery.SourceFileLoader("claude_export", str(TOOL))
    spec = importlib.util.spec_from_loader("claude_export", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    sys.modules["claude_export"] = mod  # (dataclasses look the module up while it runs)
    loader.exec_module(mod)
    return mod


class Session:
    def __init__(self, sid="11111111-1111-4111-8111-111111111111", side=False):
        self.sid, self.side = sid, side
        self.lines: list[dict] = []
        self.last = None
        self.n = 0

    def _rec(self, typ, message, **kw):
        self.n += 1
        uid = f"00000000-0000-4000-8000-{self.n:012d}"
        r = {"parentUuid": self.last, "isSidechain": self.side, "message": message, "type": typ, "uuid": uid,
             "timestamp": f"2026-01-01T00:{self.n // 60:02d}:{self.n % 60:02d}.000Z", "sessionId": self.sid, "cwd": "/w/proj", "version": "2.1.0"}
        r.update(kw)
        self.lines.append(r)
        self.last = uid
        return r

    def copy(self, role, content):
        self.lines.append({"type": "api-request-blob", "sessionId": self.sid, "hash": "h", "message": {"role": role, "content": content}})

    def prompt(self, content, copy=True):
        self._rec("user", {"role": "user", "content": content}, promptId="p")
        if copy:
            self.copy("user", content if isinstance(content, list) else [{"type": "text", "text": content}])

    def assistant(self, *blocks):
        mid = f"msg_{self.n:06d}"
        for b in blocks:
            self._rec("assistant", {"id": mid, "type": "message", "role": "assistant", "model": "claude-x", "content": [b]}, requestId="req_1")
        return list(blocks)

    def reply(self, text):
        return self.assistant({"type": "text", "text": text})

    def call(self, tid, name, inp, text=None):
        blocks = ([{"type": "text", "text": text}] if text else []) + [{"type": "tool_use", "id": tid, "name": name, "input": inp}]
        return self.assistant(*blocks)

    def result(self, tid, out, err=False, **kw):
        block = {"type": "tool_result", "tool_use_id": tid, "content": out, **({"is_error": True} if err else {})}
        self._rec("user", {"role": "user", "content": [block]}, **kw)
        return block

    def interrupt(self):
        self._rec("user", {"role": "user", "content": [{"type": "text", "text": "[Request interrupted by user]"}]})

    def jsonl(self):
        return [json.dumps(r, separators=(",", ":")) for r in self.lines]

    def write(self, root, lines=None, name=None):
        d = Path(root) / "projects" / "-w-proj"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{name or self.sid}.jsonl"
        p.write_text("".join(line + "\n" for line in (self.jsonl() if lines is None else lines)))
        return p


def export(path, *args, home):
    """Run the tool on a transcript in a bare environment: (stdout, stderr, exit code)."""
    env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(home)}
    os.makedirs(home, exist_ok=True)
    r = subprocess.run([sys.executable, "-B", str(TOOL), str(path), *args], capture_output=True, text=True, env=env, timeout=300)
    return r.stdout, r.stderr, r.returncode
