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
                    body = out[out.find("## Turn 1 "):] if "## Turn 1 " in out else out
                    for p in PROMPTS:
                        if any(p in json.dumps(json.loads(x)) for x in lines if x.startswith("{")) and p not in body:
                            self.assertIn("⚠️", body, f"{where}: {p!r} gone without a note")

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


def tool_turns(prompt_first: bool, n: int = 4):
    """Tool-using turns; a reply's copy is first sent with the next prompt,
    written before or after that prompt's copy (files differ)."""
    s = Session()
    prev = None
    for i in range(n):
        s._rec("user", {"role": "user", "content": f"prompt number {i} please run things"}, promptId="p")
        mine = [{"type": "text", "text": f"prompt number {i} please run things"}]
        if prev and not prompt_first:
            s.copy("assistant", prev)
        s.copy("user", mine)
        if prev and prompt_first:
            s.copy("assistant", prev)
        call = s.call(f"t{i}", "Bash", {"command": f"ls /w/{i}"}, "Running.")
        res = s.result(f"t{i}", "\n".join(f"line {j} " + "x" * 40 for j in range(10)))
        s.copy("assistant", call)
        s.copy("user", [res])
        prev = s.reply(f"Done {i}.")
    s._rec("user", {"role": "user", "content": "final prompt"}, promptId="p")
    if not prompt_first:
        s.copy("assistant", prev)
    s.copy("user", [{"type": "text", "text": "final prompt"}])
    if prompt_first:
        s.copy("assistant", prev)
    return s


class Order(unittest.TestCase):
    """Two damages at once, one of them a lost prompt: every prompt and
    reply shows, in order, or the export says records are missing there."""

    def run_case(self, s, lines, tmp, where):
        out, err, code = export(s.write(tmp, lines), "-o", "-", "--tools", "summary", home=tmp / "home")
        self.assertEqual(code, 0, where + err[-1500:])
        want = [x for i in range(4) for x in (f"prompt number {i} please run things", f"Done {i}.")] + ["final prompt"]
        body = out[out.find("## Turn 1 "):]
        at = [body.find(w) for w in want]
        shown = [p for p in at if p >= 0]
        self.assertEqual(shown, sorted(shown), where + ": out of order")
        if len(shown) < len(want):
            self.assertIn("⚠️", body, where + ": lost without a note")
        return out

    def test_pairs(self):
        for prompt_first in (False, True):
            s = tool_turns(prompt_first)
            lines = s.jsonl()
            prompts = [i for i, x in enumerate(lines) if '"type":"user"' in x and "please run things" in x and '"uuid"' in x]
            with tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                for p in prompts:
                    for j in range(len(lines)):
                        for how in ("lost", "cut"):
                            if j == p:
                                continue
                            damaged = list(lines)
                            if how == "cut":
                                damaged[j] = damaged[j][: len(damaged[j]) // 2]
                            damaged = [x for k, x in enumerate(damaged) if k != p and not (how == "lost" and k == j)]
                            where = f"prompt_first={prompt_first} prompt record {p} lost, record {j} {how}"
                            out = self.run_case(s, damaged, tmp, where)
                            text = json.loads(lines[p])["message"]["content"]
                            if not lines[j].startswith('{"type":"api-request-blob"'):
                                self.assertIn(text, out, where + ": prompt not rebuilt from its intact copy")


if __name__ == "__main__":
    unittest.main()
