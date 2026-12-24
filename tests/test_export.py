"""End to end: lost or damaged records rebuilt from the copies sent to the
model, warnings, and where the export may be written."""

import json
import tempfile
import unittest
from pathlib import Path

from session import Session, export


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.home = self.dir / "home"

    def tearDown(self):
        self.tmp.cleanup()

    def run_tool(self, path, *args):
        return export(path, "-o", "-", *args, home=self.home)


def interrupted_twice():
    s = Session()
    s.prompt("deploy to staging")
    call = s.call("t1", "Bash", {"command": "make deploy"}, "Deploying.")
    res = s.result("t1", "The user doesn't want to proceed with this tool use. The tool use was rejected.", err=True)
    s.interrupt()
    s._rec("user", {"role": "user", "content": "wait, run the tests first"})
    s.interrupt()
    s._rec("user", {"role": "user", "content": "actually just lint"})
    s.copy("assistant", call)
    intr = {"type": "text", "text": "[Request interrupted by user]"}
    s.copy("user", [res, intr, {"type": "text", "text": "wait, run the tests first"}, intr, {"type": "text", "text": "actually just lint"}])
    s.reply("Lint is clean.")
    s.prompt("ok")
    s.copy("assistant", [{"type": "text", "text": "Lint is clean."}])
    s.reply("Done.")
    return s


class Rebuilt(Base):
    def test_prompt_between_two_interruptions(self):
        s = interrupted_twice()
        lines = s.jsonl()
        full, _, _ = self.run_tool(s.write(self.dir / "a"))
        self.assertIn("wait, run the tests first", full)
        for i, line in enumerate(lines):
            text = json.loads(line).get("message", {}).get("content")
            if json.loads(line).get("type") == "user" and text in ("wait, run the tests first", "actually just lint") or (
                isinstance(text, list) and text and text[0].get("text") == "[Request interrupted by user]"
            ):
                out, _, _ = self.run_tool(s.write(self.dir / f"d{i}", [x for k, x in enumerate(lines) if k != i]))
                self.assertIn("wait, run the tests first", out, i)
                self.assertIn("actually just lint", out, i)
                self.assertNotIn("hold nothing more here", out, i)

    def test_image_note_kept_on_rebuilt_prompt(self):
        s = Session()
        s.prompt("fix the login bug")
        s.reply("Looking.")
        img = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}
        s.prompt([{"type": "text", "text": "IMGPROMPT see this screenshot"}, img])
        s.copy("assistant", [{"type": "text", "text": "Looking."}])
        s.reply("I see the error.")
        s.prompt("ok")
        lines = s.jsonl()
        k = next(i for i, x in enumerate(lines) if "IMGPROMPT" in x and '"type":"user"' in x)
        lines[k] = lines[k][: lines[k].find('"timestamp"') + 15]
        out, _, _ = self.run_tool(s.write(self.dir / "a", lines))
        self.assertIn("IMGPROMPT see this screenshot", out)
        self.assertIn("_[image attached]_", out)

    def test_cut_after_message_closed_is_whole(self):
        s = Session()
        s.prompt("fix the login bug")
        s.reply("Looking.")
        s.prompt("ok")
        s.copy("assistant", [{"type": "text", "text": "Looking."}])
        s.reply("Done.")
        lines = s.jsonl()
        k = max(i for i, x in enumerate(lines) if '"Done."' in x)
        lines[k] = lines[k][: lines[k].find('"requestId"') + 14]
        out, _, _ = self.run_tool(s.write(self.dir / "a", lines))
        self.assertIn("Done.", out)
        self.assertNotIn("could not be read", out)


def with_subagent(root, drop=(), secret=None):
    m = Session()
    m.prompt("research X")
    call = m.call("tk", "Task", {"description": "look up X", "prompt": "Find X", "subagent_type": "general-purpose"})
    res = m.result("tk", "X is 42", toolUseResult={"agentId": "a1", "status": "completed"})
    m.copy("assistant", call)
    m.copy("user", [res])
    m.reply("The agent found %s." % (secret or "X is 42"))
    path = m.write(root)
    a = Session(side=True)
    a.prompt("Find X")
    c1 = a.call("g1", "Grep", {"pattern": "X"}, "Searching.")
    r1 = a.result("g1", "./.env:DB_PASSWORD=%s" % secret if secret else "x.py:1: X=42")
    a.copy("assistant", c1)
    a.copy("user", [r1])
    c2 = a.call("r1", "Read", {"file_path": "/w/x.py"}, "Found it.")
    r2 = a.result("r1", "X = 42")
    a.copy("assistant", c2)
    a.copy("user", [r2])
    a.reply("X is 42.")
    sub = path.with_suffix("") / "subagents"
    sub.mkdir(parents=True)
    lines = a.jsonl()
    (sub / "agent-a1.jsonl").write_text("".join(x + "\n" for i, x in enumerate(lines) if i not in drop))
    return path, lines


class Subagents(Base):
    def test_loss_in_subagent_warned(self):
        path, lines = with_subagent(self.dir / "full")
        _, err, _ = self.run_tool(path, "--subagents")
        self.assertNotIn("lost whole", err)
        k = max(i for i, x in enumerate(lines) if '"tool_use_id":"r1"' in x and '"uuid"' in x)
        path, _ = with_subagent(self.dir / "cut", drop=(k,))
        _, err, _ = self.run_tool(path, "--subagents")
        self.assertIn("lost whole from 1 subagent transcript", err)

    def test_secret_found_only_by_subagent(self):
        path, _ = with_subagent(self.dir / "a", secret="Zq7Lm3Np9Rt5Vx")
        out, err, _ = self.run_tool(path)
        self.assertNotIn("Zq7Lm3Np9Rt5Vx", out)
        self.assertNotIn("were not read", err)


class Output(Base):
    def test_refuses_transcripts(self):
        s = Session()
        s.prompt("hello")
        s.reply("Hi.")
        src = s.write(self.dir / "r1")
        sibling = s.write(self.dir / "r1", name="22222222-2222-4222-8222-222222222222")
        other = self.dir / "d" / "other.jsonl"
        other.parent.mkdir()
        other.write_text(src.read_text())
        before = src.read_text()
        for target in (sibling, sibling.parent / "new.md", other):
            _, err, code = export(src, "-o", str(target), home=self.home)
            self.assertNotEqual(code, 0, target)
            self.assertIn("Refusing", err)
        self.assertEqual(sibling.read_text(), before)
        self.assertEqual(other.read_text(), before)
        out = self.dir / "d" / "out.md"
        _, err, code = export(src, "-o", str(out), home=self.home)
        self.assertEqual(code, 0, err)
        self.assertIn("Hi.", out.read_text())


if __name__ == "__main__":
    unittest.main()
