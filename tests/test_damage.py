"""Every record lost or cut in turn: the export never crashes, and each
prompt either shows or has a note saying records are missing there."""

import json
import tempfile
import unittest
from pathlib import Path

from session import Session, export
from test_export import interrupted_twice, with_subagent


def compacted():
    s = Session()
    s.prompt("set up the project")
    s.reply("Set up.")
    s.lines.append({"parentUuid": s.last, "isSidechain": False, "type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
                    "uuid": "00000000-0000-4000-8000-000000000900", "timestamp": "2026-01-01T01:00:00.000Z", "sessionId": s.sid, "compactMetadata": {"trigger": "auto"}})
    s.last = "00000000-0000-4000-8000-000000000900"
    s._rec("user", {"role": "user", "content": "This session is being continued from a previous conversation that ran out of context. The summary below covers it.\n\nSummary: set up."}, isCompactSummary=True)
    s.copy("user", [{"type": "text", "text": "This session is being continued from a previous conversation that ran out of context. The summary below covers it.\n\nSummary: set up."}])
    s.prompt("now add the tests")
    call = s.call("t1", "Bash", {"command": "pytest"}, "Running.")
    res = s.result("t1", "3 passed")
    s.copy("assistant", call)
    s.copy("user", [res])
    s.reply("All 3 pass.")
    s.prompt("thanks")
    return s


PROMPTS = ("deploy to staging", "wait, run the tests first", "actually just lint", "research X", "now add the tests", "thanks")


class Damage(unittest.TestCase):
    def check(self, name, lines, path_for, extra=()):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for i in range(len(lines)):
                for cut in (None, 40, 90, 160, len(lines[i]) - 30):
                    damaged = list(lines)
                    if cut is None:
                        del damaged[i]
                    elif 0 < cut < len(lines[i]):
                        damaged[i] = lines[i][:cut]
                    else:
                        continue
                    path = path_for(tmp / "s", damaged)
                    out, err, code = export(path, "-o", "-", *extra, home=tmp / "home")
                    where = f"{name}: record {i} {'lost' if cut is None else f'cut at {cut}'}"
                    self.assertEqual(code, 0, where + "\n" + err[-2000:])
                    self.assertNotIn("Traceback", err, where)
                    for p in PROMPTS:
                        if any(p in json.dumps(json.loads(x)) for x in lines if x.startswith("{")) and p not in out:
                            self.assertIn("⚠️", out, f"{where}: {p!r} gone without a note")

    def test_interrupted_twice(self):
        s = interrupted_twice()
        self.check("interrupted", s.jsonl(), lambda root, lines: s.write(root, lines))

    def test_compacted(self):
        s = compacted()
        self.check("compacted", s.jsonl(), lambda root, lines: s.write(root, lines))
        self.check("compacted --since-compact", s.jsonl(), lambda root, lines: s.write(root, lines), ("--since-compact",))

    def test_subagent(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, sub_lines = with_subagent(Path(tmp) / "x")

        def path_for(root, lines):
            path, _ = with_subagent(root / str(len(list(root.glob("*"))) if root.exists() else 0))
            (path.with_suffix("") / "subagents" / "agent-a1.jsonl").write_text("".join(x + "\n" for x in lines))
            return path

        self.check("subagent", sub_lines, path_for, ("--subagents",))


if __name__ == "__main__":
    unittest.main()
