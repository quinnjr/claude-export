"""End to end: lost or damaged records rebuilt from the copies sent to the
model, warnings, and where the export may be written."""

import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import layouts
import session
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


class Rewind(Base):
    def test_cut_reply_is_not_a_rewind(self):
        """A reply cut in half, its copy lost, and an earlier reply lost:
        the turns between are kept (not taken for an abandoned branch)."""
        s = Session()
        prev = None
        for i in range(6):
            s.prompt(f"prompt number {i} please")
            if prev:
                s.copy("assistant", prev)
            prev = s.reply(f"Done {i}.")
        lines = []
        for x in s.jsonl():
            d = json.loads(x)
            text = json.dumps(d.get("message", {}))
            blob = d["type"] == "api-request-blob"
            if "Done 1." in text and not blob:
                continue
            if "Done 4." in text and blob:
                continue
            lines.append(x[: len(x) // 2] if "Done 4." in text else x)
        out, _, _ = self.run_tool(s.write(self.dir / "a", lines))
        for i in range(6):
            self.assertIn(f"prompt number {i} please", out)
        for i in (0, 1, 2, 3, 5):
            self.assertIn(f"Done {i}.", out)


IMG = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"}}


def image_session(content):
    s = Session()
    s.prompt("PROMPT_A fix the login bug")
    s.reply("REPLY_A Looking.")
    s.prompt(content)
    s.copy("assistant", [{"type": "text", "text": "REPLY_A Looking."}])
    s.reply("REPLY_B I see the error.")
    s.prompt("PROMPT_C ok")
    s.copy("assistant", [{"type": "text", "text": "REPLY_B I see the error."}])
    s.reply("REPLY_C done")
    return s


class Round100(Base):
    def test_image_notes_in_gaps(self):
        text = {"type": "text", "text": "PROMPT_B see this screenshot"}
        for name, content, cut in (("cut in image", [IMG, text], 160), ("text then image lost", [text, IMG], None), ("image only lost", [IMG], None)):
            s = image_session(content)
            lines = s.jsonl()
            lines = lines[:3] + ([lines[3][:cut]] if cut else []) + lines[4:]
            out, _, _ = self.run_tool(s.write(self.dir / name.replace(" ", "_"), lines))
            body = out[out.find("REPLY_A"):]
            self.assertIn("_[image attached]_", body, name)
            self.assertLess(body.find("_[image attached]_"), body.find("REPLY_B"), name)
            if any(b.get("type") == "text" for b in content):
                self.assertIn("PROMPT_B see this screenshot", body, name)

    def test_rewind_then_lost_prompt(self):
        s = Session()
        s.prompt("PROMPT_A start")
        s.reply("REPLY_A one")
        fork = s.last
        s.prompt("PROMPT_X abandoned")
        s.copy("assistant", [{"type": "text", "text": "REPLY_A one"}])
        s.reply("REPLY_X abandoned reply")
        s.last = fork
        s.prompt("PROMPT_B instead")
        s.reply("REPLY_B two")
        s.prompt("PROMPT_C ok")
        s.copy("assistant", [{"type": "text", "text": "REPLY_B two"}])
        s.reply("REPLY_C done")
        lines = s.jsonl()
        k = next(i for i, x in enumerate(lines) if "PROMPT_B" in x and '"uuid"' in x)
        out, _, _ = self.run_tool(s.write(self.dir / "a", [x for i, x in enumerate(lines) if i != k]))
        for w in ("PROMPT_A", "REPLY_A", "PROMPT_B", "REPLY_B", "PROMPT_C"):
            self.assertIn(w, out)
        # (a rewind looks the same as a reply whose copy was lost: the turns
        # are kept, with a note that they may be ones the rewind left behind)
        self.assertIn("not among the copies", out)
        self.assertLess(out.find("REPLY_X"), out.find("not among the copies"))
        self.assertLess(out.find("not among the copies"), out.find("PROMPT_B"))

    def test_deep_subagent_record(self):
        m = Session()
        m.prompt("hello")
        m.reply("hi")
        path = m.write(self.dir / "a")
        deep = cur = {}
        for _ in range(3000):
            cur["a"] = {}
            cur = cur["a"]
        a = Session(side=True)
        a.prompt("x")
        a.assistant({"type": "tool_use", "id": "t", "name": "X", "input": deep}, {"type": "text", "text": "the api key: Zq7Lm3Np9Rt5Vx"})
        sub = path.with_suffix("") / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-a1.jsonl").write_text("\n".join(a.jsonl()) + "\n")
        _, err, code = self.run_tool(path)
        self.assertEqual(code, 0, err[-1500:])

    def test_tool_reference_and_document_results(self):
        s = Session()
        s.prompt("load tools")
        s.call("t1", "ToolSearch", {"query": "select:WebFetch"})
        s._rec("user", {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "tool_reference", "tool_name": "WebFetch"}]}]})
        s.call("t2", "Read", {"file_path": "/w/spec.pdf"})
        s._rec("user", {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "document", "title": "spec.pdf", "source": {"type": "base64", "media_type": "application/pdf", "data": "x"}}]}]})
        s.reply("Loaded.")
        out, _, _ = self.run_tool(s.write(self.dir / "a"), "--tools", "full")
        self.assertIn("WebFetch", out.split("## Turn 2", 1)[-1])
        self.assertIn("document attached: spec.pdf", out)

    def test_record_written_again_at_end(self):
        s = Session()
        for w in ("AAA", "BBB", "CCC"):
            s.prompt("prompt " + w)
            s.reply("reply " + w)
        lines = s.jsonl()
        out, err, _ = self.run_tool(s.write(self.dir / "a", lines + [lines[0]]))
        for w in ("prompt AAA", "prompt BBB", "prompt CCC", "reply CCC"):
            self.assertIn(w, out)

    def test_two_live_branches_warned(self):
        s = Session()
        s.prompt("start here")
        s.reply("ok")
        a = b = s.last
        for i in range(3):
            s.last = a
            s.prompt(f"branch A prompt {i}")
            s.reply(f"A {i}")
            a = s.last
            s.last = b
            s.prompt(f"branch B prompt {i}")
            s.reply(f"B {i}")
            b = s.last
        _, err, _ = self.run_tool(s.write(self.dir / "i"))
        self.assertIn("another branch", err)
        r = Session()
        r.prompt("start here")
        r.reply("ok")
        fork = r.last
        for i in range(3):
            r.prompt(f"dead {i}")
            r.reply(f"D {i}")
        r.last = fork
        for i in range(3):
            r.prompt(f"kept {i}")
            r.reply(f"K {i}")
        _, err, _ = self.run_tool(r.write(self.dir / "r"))
        self.assertNotIn("another branch", err)

    def test_byte_order_mark(self):
        s = Session()
        s.prompt("the real first prompt")
        s.reply("ok")
        s.prompt("second prompt")
        path = s.write(self.dir / "a")
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
        out, _, _ = self.run_tool(path)
        self.assertIn('title: "the real first prompt"', out)


class Round101(Base):
    WORDS = ("prompt AAA", "reply AAA", "prompt BBB", "let me look BBB", "file1 file2", "reply BBB", "prompt CCC", "reply CCC")

    def build(self):
        s = Session()
        for w in ("AAA", "BBB", "CCC"):
            s.prompt("prompt " + w)
            if w == "BBB":
                s.call("t1", "Bash", {"command": "ls"}, text="let me look BBB")
                s.result("t1", "file1 file2")
            s.reply("reply " + w)
        return s

    def check(self, name, lines, s):
        out, err, _ = self.run_tool(s.write(self.dir / name, lines), "--tools", "full")
        body = out[out.find("## Turn 1 "):]
        at = [body.find(w) for w in self.WORDS]
        self.assertNotIn(-1, at, name)
        self.assertEqual(at, sorted(at), name)
        for w in self.WORDS:
            self.assertEqual(body.count(w), 1, (name, w))
        return out, err

    def test_record_written_again_changed(self):
        s = self.build()
        lines = s.jsonl()
        recs = [json.loads(x) for x in lines]
        idx = [i for i, x in enumerate(lines) if '"uuid"' in x]
        later = dict(recs[idx[0]], timestamp="2026-01-01T05:00:00.000Z")
        extra = dict(recs[idx[1]], extra=1)
        for name, changed in (
            ("spaces", lines + [json.dumps(recs[idx[2]])]),
            ("extra", lines + [json.dumps(extra, separators=(",", ":"))]),
            ("later", lines + [json.dumps(later, separators=(",", ":"))]),
            ("middle", lines[: idx[4] + 1] + [json.dumps(recs[idx[1]])] + lines[idx[4] + 1 :]),
            ("middle_prompt", lines[: idx[4] + 1] + [json.dumps(recs[idx[0]])] + lines[idx[4] + 1 :]),
        ):
            self.check(name, changed, s)

    def test_text_documents_and_search_results(self):
        s = Session()
        s.prompt([{"type": "text", "text": "read this"}, {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "DOCBODY-PROMPT-XYZ"}}])
        s.call("t1", "mcp__x__get", {"q": "a"})
        s.result("t1", [
            {"type": "document", "source": {"type": "content", "content": [{"type": "text", "text": "DOCBODY-RESULT-XYZ"}]}},
            {"type": "search_result", "title": "T", "source": "S", "content": 5},
            {"type": "search_result", "title": "T2", "source": "S2", "content": "SR-PLAIN-STRING"},
            {"type": "search_result", "title": "T3", "source": "S3", "content": [{"type": "text", "text": "SR-LIST-TEXT"}]},
        ])
        s.reply("done")
        out, err, code = self.run_tool(s.write(self.dir / "a"), "--tools", "full")
        self.assertEqual(code, 0, err[-1500:])
        for w in ("DOCBODY-PROMPT-XYZ", "DOCBODY-RESULT-XYZ", "SR-PLAIN-STRING", "SR-LIST-TEXT", "done"):
            self.assertIn(w, out)

    def test_prompt_cut_before_its_text_keeps_attachment(self):
        doc = {"type": "document", "title": "spec.pdf", "source": {"type": "base64", "media_type": "application/pdf", "data": "JVBERi0x"}}
        for content in ([{"type": "text", "text": "prompt number 1 look at this"}, doc], [doc, {"type": "text", "text": "prompt number 1 look at this"}], [IMG, {"type": "text", "text": "prompt number 1 look at this"}]):
            s = image_session(content)
            lines = s.jsonl()
            line = lines[3]
            starts = [line.index('"message":{') + 12, line.index('"content":[') + 12, line.index('"content":[') + 30]
            for cut in starts:
                out, _, _ = self.run_tool(s.write(self.dir / "c", lines[:3] + [line[:cut]] + lines[4:]))
                body = out[out.find("REPLY_A"):]
                note = "document attached: spec.pdf" if content[0] is doc or content[1] is doc else "image attached"
                self.assertIn("prompt number 1 look at this", body, cut)
                self.assertIn(note, body, (content[0].get("type"), cut))
                first = body.find(note) < body.find("prompt number 1 look at this")
                self.assertEqual(first, content[0].get("type") != "text", (content[0].get("type"), cut))

    def test_mark_on_every_line(self):
        s = self.build()
        for name, mark in (("bom", "\ufeff"), ("two", "\ufeff\ufeff"), ("space", " \ufeff")):
            _, err = self.check(name, [mark + x for x in s.jsonl()], s)
            self.assertNotIn("damaged", err, name)
        _, err = self.check("end", [x + "\ufeff" for x in s.jsonl()], s)
        self.assertNotIn("damaged", err)


def series(*turns):
    """A session of prompts and replies, each reply copied with the next
    prompt, as Claude Code writes them."""
    s = Session()
    last = None
    for prompt, reply in turns:
        s.prompt(prompt)
        if last is not None:
            s.copy("assistant", [{"type": "text", "text": last}])
        s.reply(reply)
        last = reply
    return s


class Round102(Base):
    def records_with(self, lines, text):
        found = [i for i, x in enumerate(lines) if '"uuid"' in x and text in x]
        self.assertTrue(found, text)
        return found

    def test_repeated_prompt_lost(self):
        s = series(("PROMPT_A hello there", "REPLY_A hi"), ("continue", "REPLY_B part two"), ("continue", "REPLY_C part three"), ("PROMPT_D ok", "REPLY_D done"))
        lines = s.jsonl()
        for k in self.records_with(lines, '"content":"continue"'):
            out, _, _ = self.run_tool(s.write(self.dir / str(k), [x for i, x in enumerate(lines) if i != k]))
            body = out[out.find("## Turn 1 "):]
            self.assertEqual(body.count("continue"), 2, k)
            self.assertNotIn("hold nothing more", body, k)
            at = [body.find(w) for w in ("REPLY_A", "REPLY_B", "REPLY_C", "PROMPT_D")]
            self.assertEqual(at, sorted(at), k)

    def test_repeated_reply_lost(self):
        s = series(("PROMPT_A hello there", "Done."), ("PROMPT_B again", "Done."), ("PROMPT_C ok", "REPLY_C fin"))
        lines = s.jsonl()
        for k in self.records_with(lines, '"text":"Done."'):
            out, _, _ = self.run_tool(s.write(self.dir / str(k), [x for i, x in enumerate(lines) if i != k]))
            body = out[out.find("## Turn 1 "):]
            self.assertEqual(body.count("Done."), 2, k)
            self.assertNotIn("hold nothing more", body, k)

    def test_repeated_prompt_in_merged_copy(self):
        s = Session()
        s.prompt("PROMPT_A hello there")
        s.reply("REPLY_A hi")
        s.prompt("PROMPT_B deploy")
        s.copy("assistant", [{"type": "text", "text": "REPLY_A hi"}])
        call = s.call("t1", "Bash", {"command": "make deploy"}, "Deploying.")
        res = s.result("t1", "The user doesn't want to proceed with this tool use. The tool use was rejected.", err=True)
        s.interrupt()
        s._rec("user", {"role": "user", "content": "go on now"})
        s.interrupt()
        s._rec("user", {"role": "user", "content": "go on now"})
        s.copy("assistant", call)
        intr = {"type": "text", "text": "[Request interrupted by user]"}
        s.copy("user", [res, intr, {"type": "text", "text": "go on now"}, intr, {"type": "text", "text": "go on now"}])
        s.reply("REPLY_C going")
        s.prompt("PROMPT_D ok")
        s.copy("assistant", [{"type": "text", "text": "REPLY_C going"}])
        s.reply("REPLY_D done")
        lines = s.jsonl()
        idx = [i for i, x in enumerate(lines) if ("go on now" in x or "interrupted" in x) and '"uuid"' in x]
        for k in idx:
            out, _, _ = self.run_tool(s.write(self.dir / str(k), [x for i, x in enumerate(lines) if i != k]))
            body = out[out.find("## Turn 1 "):]
            part = body[body.find("rejected"):body.find("REPLY_C")]
            self.assertEqual((part.count("go on now"), part.count("[Request interrupted by user]")), (2, 2), k)

    def test_nested_text_in_damaged_prompt(self):
        doc = {"type": "document", "source": {"type": "content", "content": [{"type": "text", "text": "DOC_INNER_TEXT spec lines"}]}, "title": "spec.md"}
        search = {"type": "search_result", "source": "https://example.com/doc", "title": "SR_TITLE", "content": [{"type": "text", "text": "SR_INNER one"}]}
        for name, block in (("doc", doc), ("search", search)):
            s = series(("PROMPT_A hi", "REPLY_A hello"))
            s.prompt([block, {"type": "text", "text": "PROMPT_B read it please"}])
            s.copy("assistant", [{"type": "text", "text": "REPLY_A hello"}])
            s.reply("REPLY_B read")
            lines = s.jsonl()
            k = self.records_with(lines, "PROMPT_B read it")[0]
            line = lines[k]
            inner = "DOC_INNER_TEXT" if name == "doc" else "SR_INNER one"
            for cut in (line.index('"type":"user"'), line.index(inner) + 5, line.index("PROMPT_B") + 8):
                out, err, _ = self.run_tool(s.write(self.dir / f"{name}{cut}", lines[:k] + [line[:cut]] + lines[k + 1 :]))
                body = out[out.find("## Turn 1 "):]
                self.assertEqual(body.count("PROMPT_B read"), 1, (name, cut))
                self.assertLessEqual(body.count(inner[:8]), 1, (name, cut))
                self.assertNotIn("lost whole", err, (name, cut))

    WORDS = ("first prompt ALPHA", "reply BRAVO about the linker", "second prompt CHARLIE", "file DELTA", "done ECHO")

    def base(self):
        s = Session()
        s.prompt("first prompt ALPHA, please explain the build failure in detail")
        s.reply("reply BRAVO about the linker: the linker is missing a library path")
        s.prompt("second prompt CHARLIE")
        s.copy("assistant", [{"type": "text", "text": "reply BRAVO about the linker: the linker is missing a library path"}])
        s.call("t1", "Bash", {"command": "ls"})
        s.result("t1", "file DELTA")
        s.reply("done ECHO")
        return s

    def assert_all(self, name, lines, s, also=()):
        out, err, code = self.run_tool(s.write(self.dir / name, lines), "--tools", "full")
        self.assertEqual(code, 0, err[-1500:])
        body = out[out.find("## Turn 1 "):]
        at = [body.find(w) for w in (*self.WORDS, *also)]
        self.assertNotIn(-1, at, (name, at))
        self.assertEqual(at[: len(self.WORDS)], sorted(at[: len(self.WORDS)]), name)
        return body

    def test_cut_record_written_again_later(self):
        s = self.base()
        lines = s.jsonl()
        k = next(i for i, x in enumerate(lines) if '"uuid"' in x and "reply BRAVO" in x)
        cut = lines[k][: lines[k].index("the linker is ") + 14]
        for name, changed in (("end", lines[:k] + [cut] + lines[k + 1 :] + [lines[k]]),
                              ("after_next", lines[:k] + [cut] + lines[k + 1 : k + 2] + [lines[k]] + lines[k + 2 :])):
            body = self.assert_all(name, changed, s)
            self.assertEqual(body.count("reply BRAVO about the linker"), 1, name)

    def test_record_written_again_with_less(self):
        s = self.base()
        lines = s.jsonl()
        recs = [json.loads(x) for x in lines]
        a1 = next(i for i, x in enumerate(lines) if '"uuid"' in x and "reply BRAVO" in x)
        u2 = next(i for i, x in enumerate(lines) if '"uuid"' in x and "second prompt CHARLIE" in x)
        res = next(i for i, x in enumerate(lines) if '"uuid"' in x and "file DELTA" in x)
        dump = lambda r: json.dumps(r, separators=(",", ":"))
        empty = dict(recs[a1], message={})
        nomsg = {k: v for k, v in recs[a1].items() if k != "message"}
        nocontent = dict(recs[u2], message={"role": "user"})
        trunc = json.loads(lines[res])
        trunc["message"]["content"][0]["content"] = ""
        differ = json.loads(lines[a1])
        differ["message"]["content"][0]["text"] = "reply FOXTROT different"
        for name, extra, also in (("empty", empty, ()), ("nomsg", nomsg, ()), ("nocontent", nocontent, ()), ("trunc", trunc, ()), ("differ", differ, ("reply FOXTROT",))):
            self.assert_all(name, lines + [dump(extra)], s, also)

    def test_record_written_again_elsewhere(self):
        s = self.base()
        lines = s.jsonl()
        recs = [json.loads(x) for x in lines]
        a1 = next(i for i, x in enumerate(lines) if '"uuid"' in x and "reply BRAVO" in x)
        last = [r for r in recs if "uuid" in r][-1]["uuid"]
        reparent = json.loads(lines[a1])
        reparent.update(parentUuid=last)
        reparent["message"]["content"][0]["text"] = "reply GOLF"
        self.assert_all("reparent", lines + [json.dumps(reparent, separators=(",", ":"))], s, ("reply GOLF",))

        # (and the session goes on after it, from that copy)
        s.lines.append(dict(reparent))
        s.last = reparent["uuid"]
        s.copy("assistant", [{"type": "text", "text": "done ECHO"}])
        s.prompt("third prompt HOTEL")
        s.reply("reply INDIA")
        self.assert_all("goes_on", s.jsonl(), s, ("reply GOLF", "third prompt HOTEL", "reply INDIA"))

    def test_text_written_again_longer_or_shorter(self):
        for first, later in (("Hello", "Hello world, full streamed answer"), ("Hello there, the full answer", "Hel")):
            s = series(("PROMPT_A hi", first))
            lines = s.jsonl()
            again = json.loads(lines[-1])
            again["message"]["content"][0]["text"] = later
            out, _, _ = self.run_tool(s.write(self.dir / first[:5], lines + [json.dumps(again, separators=(",", ":"))]))
            body = out[out.find("## Turn 1 "):]
            longer = max(first, later, key=len)
            self.assertIn(longer, body)
            self.assertEqual(body.count(min(first, later, key=len)), 1, (first, later))

    def test_search_result_in_prompt(self):
        s = series(("PROMPT_A hi", "REPLY_A hello"))
        s.prompt([{"type": "search_result", "source": "https://example.com/doc", "title": "SR_TITLE", "content": [{"type": "text", "text": "SR_INNER one"}]}, {"type": "text", "text": "PROMPT_B with it"}])
        s.reply("REPLY_B read")
        out, _, _ = self.run_tool(s.write(self.dir / "a"))
        for w in ("SR_TITLE", "SR_INNER one", "PROMPT_B with it"):
            self.assertIn(w, out)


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


def ordered(body: str, words) -> bool:
    """Whether each word is found after the one before it."""
    at = 0
    for w in words:
        found = body.find(w, at)
        if found < 0:
            return False
        at = found + len(w)
    return True


def turns(pairs, reply_first: bool) -> Session:
    """A session of prompts and replies, each reply copied before the next
    prompt is (reply_first) or after it."""
    s = Session()
    last = None
    for prompt, reply in pairs:
        if reply_first and last is not None:
            s.copy("assistant", [{"type": "text", "text": last}])
        s.prompt(prompt)
        if not reply_first and last is not None:
            s.copy("assistant", [{"type": "text", "text": last}])
        s.reply(reply)
        last = reply
    return s


def nth_record(lines, text, n=0):
    return [i for i, x in enumerate(lines) if '"uuid"' in x and json.dumps(text)[1:-1] in x][n]


class Round103(Base):
    WORDS = ["first prompt ALPHA", "reply BRAVO about the linker", "second prompt CHARLIE", "file DELTA", "done ECHO", "third prompt FOXTROT", "final GOLF"]

    def base(self):
        s = Session()
        s.prompt("first prompt ALPHA, please explain the build failure in detail")
        s.reply("reply BRAVO about the linker: the linker is missing a library path")
        s.prompt("second prompt CHARLIE about the next step to take here")
        s.copy("assistant", [{"type": "text", "text": "reply BRAVO about the linker: the linker is missing a library path"}])
        s.call("t1", "Bash", {"command": "ls"})
        s.result("t1", "file DELTA")
        s.reply("done ECHO")
        s.prompt("third prompt FOXTROT")
        s.copy("assistant", [{"type": "text", "text": "done ECHO"}])
        s.reply("final GOLF")
        return s

    def body_of(self, s, name, lines, *args):
        out, _, code = self.run_tool(s.write(self.dir / name, lines), "--tools", "full", *args)
        self.assertEqual(code, 0, name)
        return out[out.find("## Turn 1 "):]

    def assert_whole(self, body, name, words=None):
        words = words or self.WORDS
        body = re.sub(r"> ⚠️\S* ⟦\w+⟧ _The transcript ends with a record cut off as it was written[^\n]*", "", body)  # (what it holds, kept)
        self.assertTrue(ordered(body, words), (name, [body.find(w) for w in words]))
        self.assertEqual([w for w in words if body.count(w) != 1], [], name)

    def test_cut_record_written_again_in_full_later(self):
        s = self.base()
        lines = s.jsonl()
        for k in [i for i, x in enumerate(lines) if '"uuid"' in x]:
            line = lines[k]
            for cut in ("timestamp", "message", "uuid"):
                at = line.index(f'"{cut}"') + (5 if cut != "uuid" else 0)
                for where in ("end", "after_next") if k + 1 < len(lines) else ("end",):
                    damaged = lines[:k] + [line[:at]] + lines[k + 1 :] + [line] if where == "end" else lines[:k] + [line[:at], lines[k + 1], line] + lines[k + 2 :]
                    self.assert_whole(self.body_of(s, f"again-{k}-{cut}-{where}", damaged), (k, cut, where))

    def test_cut_copy_of_whole_record_written_later(self):
        s = self.base()
        lines = s.jsonl()
        for k in [i for i, x in enumerate(lines) if '"uuid"' in x]:
            line = lines[k]
            middle = (line.index('"content"') + line.index('"uuid"')) // 2
            self.assert_whole(self.body_of(s, f"copy-{k}", lines + [line[:middle]]), k)

    def test_repeated_reply_with_a_lost_prompt(self):
        pairs = [("PROMPT_A hello there", "Done."), ("PROMPT_B again", "Done."), ("PROMPT_C more", "Done."), ("PROMPT_D ok", "REPLY_D fin"), ("PROMPT_E x", "REPLY_E y")]
        words = [w for p in pairs for w in p]
        for reply_first in (False, True):
            s = turns(pairs, reply_first)
            lines = s.jsonl()
            for drop in ((nth_record(lines, "PROMPT_B again"),), (nth_record(lines, "Done.", 0), nth_record(lines, "REPLY_D fin"))):
                body = self.body_of(s, f"done-{reply_first}-{drop}", [x for i, x in enumerate(lines) if i not in drop])
                self.assertTrue(ordered(body, words), (reply_first, drop))
                self.assertNotIn("hold nothing more", body, (reply_first, drop))

    def test_repeated_prompts_with_two_lost(self):
        for pairs in (
            [("PROMPT_A hello there", "REPLY_A hi"), ("continue", "REPLY_B part two"), ("continue", "REPLY_C part three"), ("continue", "REPLY_E four"), ("PROMPT_D ok", "REPLY_D done")],
            [("PROMPT_A hello there", "REPLY_A hi"), ("continue", "REPLY_B part two"), ("continue", "REPLY_C part three"), ("PROMPT_D ok", "REPLY_D done"), ("PROMPT_E ok", "REPLY_E end")],
        ):
            words = [w for p in pairs for w in p]
            for reply_first in (False, True):
                s = turns(pairs, reply_first)
                lines = s.jsonl()
                # (the repeated prompts, and the records around the last of them)
                records = [i for i, x in enumerate(lines) if '"uuid"' in x and ('"content":"continue"' in x or "PROMPT_D" in x or "PROMPT_E" in x or "REPLY_E" in x or "REPLY_C" in x)]
                records = [i for i in records if i != max(j for j, x in enumerate(lines) if '"uuid"' in x)]  # (the last reply is never copied)
                for drop in itertools.combinations(records, 2):
                    body = self.body_of(s, f"cont-{reply_first}-{drop}", [x for i, x in enumerate(lines) if i not in drop])
                    self.assertTrue(ordered(body, words), (pairs[-1], reply_first, drop))
                    self.assertNotIn("hold nothing more", body, (pairs[-1], reply_first, drop))

    def test_two_replies_lost_in_a_row(self):
        pairs = [("PA one", "RA one"), ("PB two", "RB two"), ("PC three", "RC three"), ("PD four", "RD four"), ("PE five", "RE five")]
        words = [w for p in pairs for w in p]
        for reply_first in (False, True):
            s = turns(pairs, reply_first)
            lines = s.jsonl()
            for a, b in (("RA one", "RB two"), ("RB two", "RC three"), ("RC three", "RD four")):
                drop = (nth_record(lines, a), nth_record(lines, b))
                body = self.body_of(s, f"two-{reply_first}-{a[:2]}", [x for i, x in enumerate(lines) if i not in drop])
                self.assertTrue(ordered(body, words), (reply_first, a, b))
                self.assertNotIn("hold nothing more", body, (reply_first, a, b))

    def test_merged_copy_with_two_lost(self):
        words = ["PROMPT_A", "REPLY_A", "PROMPT_B", "Deploying.", "make deploy", "REJECTED_X", "[Request interrupted by user]", "go on now", "[Request interrupted by user]", "go on now", "REPLY_C", "PROMPT_D"]
        for reply_first in (False, True):
            s = Session()
            s.prompt("PROMPT_A hello there")
            s.reply("REPLY_A hi")
            if reply_first:
                s.copy("assistant", [{"type": "text", "text": "REPLY_A hi"}])
            s.prompt("PROMPT_B deploy")
            if not reply_first:
                s.copy("assistant", [{"type": "text", "text": "REPLY_A hi"}])
            call = s.call("t1", "Bash", {"command": "make deploy"}, "Deploying.")
            res = s.result("t1", "REJECTED_X The user doesn't want to proceed with this tool use.", err=True)
            s.interrupt()
            s._rec("user", {"role": "user", "content": "go on now"})
            s.interrupt()
            s._rec("user", {"role": "user", "content": "go on now"})
            s.copy("assistant", call)
            intr = {"type": "text", "text": "[Request interrupted by user]"}
            s.copy("user", [res, intr, {"type": "text", "text": "go on now"}, intr, {"type": "text", "text": "go on now"}])
            s.reply("REPLY_C going")
            if reply_first:
                s.copy("assistant", [{"type": "text", "text": "REPLY_C going"}])
            s.prompt("PROMPT_D ok")
            if not reply_first:
                s.copy("assistant", [{"type": "text", "text": "REPLY_C going"}])
            s.reply("REPLY_D done")
            lines = s.jsonl()
            # (the call, its result, what was typed after it, and the reply)
            records = [i for i, x in enumerate(lines) if '"uuid"' in x and ("tool_" in x or "go on now" in x or "interrupted" in x or "REPLY_C" in x)]
            for drop in itertools.combinations(records, 2):
                body = self.body_of(s, f"merged-{reply_first}-{drop}", [x for i, x in enumerate(lines) if i not in drop])
                self.assertTrue(ordered(body, words), (reply_first, drop))
                self.assertEqual(body.count("go on now"), 2, (reply_first, drop))
                self.assertNotIn("hold nothing more", body, (reply_first, drop))

    def test_search_result_in_lost_or_cut_prompt(self):
        search = {"type": "search_result", "source": "https://example.com/doc", "title": "SR_TITLE", "content": [{"type": "text", "text": "SR_INNER one"}]}
        s = series(("PROMPT_A hi", "REPLY_A hello"))
        s.prompt([search, {"type": "text", "text": "PROMPT_B read it please"}])
        s.copy("assistant", [{"type": "text", "text": "REPLY_A hello"}])
        s.reply("REPLY_B read")
        s.prompt("PROMPT_C next")
        s.copy("assistant", [{"type": "text", "text": "REPLY_B read"}])
        s.reply("REPLY_C end")
        lines = s.jsonl()
        k = nth_record(lines, "PROMPT_B read it please")
        for name, damaged in (("lost", lines[:k] + lines[k + 1 :]), ("cut", lines[:k] + [lines[k][: lines[k].index('"uuid"')]] + lines[k + 1 :])):
            body = self.body_of(s, f"search-{name}", damaged)
            self.assertTrue(ordered(body, ["SR_TITLE", "SR_INNER one", "PROMPT_B read it please", "REPLY_B read"]), name)


def copied_turns(n, prompt_first, reply=lambda i: f"REPLY{i} ok"):
    """n turns, each prompt recorded then copied, the reply before it copied
    after the prompt's copy (prompt_first) or before it."""
    s = Session()
    prev = None
    for i in range(n):
        s._rec("user", {"role": "user", "content": f"PROMPT{i} go"}, promptId="p")
        if prev and not prompt_first:
            s.copy("assistant", prev)
        s.copy("user", [{"type": "text", "text": f"PROMPT{i} go"}])
        if prev and prompt_first:
            s.copy("assistant", prev)
        prev = s.reply(reply(i))
    return s


class Round104(Base):
    INTR = {"type": "text", "text": "[Request interrupted by user]"}

    def body_of(self, s, name, lines, *args):
        out, _, code = self.run_tool(s.write(self.dir / name, lines), "--tools", "full", *args)
        self.assertEqual(code, 0, name)
        return out[out.find("## Turn 1 "):]

    def test_cut_inside_parent_written_again_in_full(self):
        s = Session()
        s.prompt("PROMPT0 go")
        call = s.call("t0", "Bash", {"command": "ls"}, "RUN0 running.")
        res = s.result("t0", "OUT0 result")
        s.copy("assistant", call)
        s.copy("user", [res])
        r0 = s.reply("REPLY0 ok")
        s._rec("user", {"role": "user", "content": "PROMPT1 go"})
        s.copy("assistant", r0)
        s.copy("user", [{"type": "text", "text": "PROMPT1 go"}])
        s.reply("REPLY1 ok")
        lines = s.jsonl()
        k = nth_record(lines, '"tool_use"'[1:-1])
        for cut in (30, 40, 50):
            body = self.body_of(s, f"parent-{cut}", lines[:k] + [lines[k][:cut]] + lines[k + 1 :] + [lines[k]])
            self.assertTrue(ordered(body, ["PROMPT0", "RUN0", "REPLY0", "PROMPT1", "REPLY1"]), cut)

    def test_records_kept_when_a_reply_copy_is_lost(self):
        for reply, start in ((lambda i: f"REPLY{i} ok", 3), (lambda i: "Done." if 1 <= i <= 3 else f"REPLY{i} ok", 5)):
            s = copied_turns(start + 1, False, reply)
            lines = s.jsonl()
            k = nth_record(lines, f"PROMPT{start} go")
            body = self.body_of(s, f"kept-{start}", lines[:k] + lines[k + 2 :])
            words = [w for i in range(start + 1) for w in (f"PROMPT{i} go", reply(i))]
            self.assertTrue(ordered(body, words), start)

    def test_records_kept_when_a_compaction_is_lost(self):
        summary = "This session is being continued from a previous conversation that ran out of context. The summary below covers it.\n\nSummary: set up."
        s = Session()
        s.prompt("PROMPTA set up")
        ra = s.reply("REPLYA set up.")
        s.prompt("PROMPTB more")
        s.copy("assistant", ra)
        s.reply("REPLYB more done")
        s.lines.append({"parentUuid": s.last, "isSidechain": False, "type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
                        "uuid": "00000000-0000-4000-8000-000000000900", "timestamp": "2026-01-01T01:00:00.000Z", "sessionId": s.sid, "compactMetadata": {"trigger": "auto"}})
        s.last = "00000000-0000-4000-8000-000000000900"
        s._rec("user", {"role": "user", "content": summary}, isCompactSummary=True)
        s.copy("user", [{"type": "text", "text": summary}])
        s.prompt("PROMPTC after")
        s.reply("REPLYC done")
        lines = s.jsonl()
        k = next(i for i, x in enumerate(lines) if "compact_boundary" in x)
        body = self.body_of(s, "compacted", lines[:k] + lines[k + 2 :])
        self.assertTrue(ordered(body, ["PROMPTA", "REPLYA", "PROMPTB", "REPLYB", "PROMPTC", "REPLYC"]))

    def test_interrupted_twice_without_a_call(self):
        for x, y in (("wait, run the tests first", "actually just lint"), ("continue", "continue")):
            s = Session()
            s.prompt("PROMPT0 deploy")
            r0 = s.reply("REPLY0 starting")
            s.interrupt()
            s._rec("user", {"role": "user", "content": x})
            s.interrupt()
            s._rec("user", {"role": "user", "content": y})
            s.copy("assistant", r0)
            s.copy("user", [self.INTR, {"type": "text", "text": x}, self.INTR, {"type": "text", "text": y}])
            s.reply("REPLY1 lint clean.")
            s.prompt("PROMPT2 ok")
            s.copy("assistant", [{"type": "text", "text": "REPLY1 lint clean."}])
            s.reply("REPLY2 bye")
            lines = s.jsonl()
            for k in [i for i, l in enumerate(lines) if '"uuid"' in l and (f'"content":"{x}"' in l or f'"content":"{y}"' in l)]:
                body = self.body_of(s, f"twice-{x[:4]}-{k}", lines[:k] + lines[k + 1 :])
                self.assertTrue(ordered(body, ["PROMPT0", "REPLY0", "[Request interrupted", x, "[Request interrupted", y, "REPLY1"]), (x, k))
                self.assertNotIn("hold nothing more", body, (x, k))

    def test_reply_copy_and_record_lost_next_to_each_other(self):
        done = lambda i: "Done." if 1 <= i <= 3 else f"REPLY{i} ok"
        s = copied_turns(6, True, done)
        lines = s.jsonl()
        k = nth_record(lines, "PROMPT3 go")
        body = self.body_of(s, "done-pair", lines[: k + 2] + lines[k + 4 :])
        self.assertTrue(ordered(body, [w for i in range(6) for w in (f"PROMPT{i} go", done(i))]))
        s = copied_turns(3, True)
        lines = s.jsonl()
        a = next(i for i, x in enumerate(lines) if "api-request" in x and "PROMPT1 go" in x)
        b = nth_record(lines, "REPLY1 ok")
        body = self.body_of(s, "short", [x for i, x in enumerate(lines) if i not in (a, b)])
        self.assertTrue(ordered(body, [w for i in range(3) for w in (f"PROMPT{i} go", f"REPLY{i} ok")]))
        s = copied_turns(6, True)
        lines = s.jsonl()
        body = self.body_of(s, "first", [x for i, x in enumerate(lines) if i not in (0, 2, 4)])
        self.assertTrue(ordered(body, [w for i in range(6) for w in (f"PROMPT{i} go", f"REPLY{i} ok")]))

    def test_cut_prompt_edited_after_a_rewind(self):
        s = series(("start the work please", "ok started the work"))
        fork = s.last
        s.prompt("Please fix the failing tests in the foo module now")
        s.reply("fixed foo tests")
        s.last = fork
        s.prompt("Please fix the failing tests in the bar module now", copy=False)
        s.reply("fixed bar tests, all green")
        lines = s.jsonl()
        k = nth_record(lines, "Please fix the failing tests in the bar module now")
        cut = lines[k][: lines[k].index("Please fix the failing tests in the ") + len("Please fix the failing tests in the ")]
        body = self.body_of(s, "edited", lines[:k] + [cut] + lines[k + 1 :])
        self.assertIn("Please fix the failing tests in the", body)
        self.assertNotIn("fixed foo tests", body)
        self.assertTrue(ordered(body, ["start the work please", "Please fix the failing tests in the", "fixed bar tests"]))

    def interrupted_turns(self, n):
        s = series(("go", "ok"))
        for i in range(n):
            s.prompt(f"task number {i} please do it")
            s.copy("assistant", [{"type": "text", "text": f"done {i - 1}" if i else "ok"}])
            call = s.call(f"toolu_{i:06d}", "Bash", {"command": f"echo {i}"})
            s.copy("assistant", call)
            res = s.result(f"toolu_{i:06d}", f"{i}\n")
            s.interrupt()
            s.copy("user", [res, self.INTR, {"type": "text", "text": f"after interrupt {i}"}])
            s._rec("user", {"role": "user", "content": f"after interrupt {i}"})
            s.reply(f"done {i}")
        return s

    def check_turns(self, body, n, name):
        for i in range(n):
            for t in (f"task number {i} please do it", f"after interrupt {i}"):
                self.assertEqual(len(re.findall(re.escape(t) + r"(?!\d)", body)), 1, (name, t))
        self.assertTrue(ordered(body, [w for i in range(n) for w in (f"task number {i} please", f"echo {i}", f"after interrupt {i}", f"done {i}")]), name)

    def test_damage_on_both_sides_of_merged_copies(self):
        s = self.interrupted_turns(4)
        lines = s.jsonl()
        find = lambda text: next(i for i, x in enumerate(lines) if '"uuid"' in x and text in x)
        result1 = find('"tool_use_id":"toolu_000001"')
        call2 = find('"id":"toolu_000002"')
        interrupt2 = next(i for i in range(call2, len(lines)) if '"uuid"' in lines[i] and "Request interrupted" in lines[i])
        damaged = [lines[i][:42] if i == result1 else lines[i] for i in range(len(lines)) if i not in (call2, interrupt2)]
        self.check_turns(self.body_of(s, "both-sides", damaged), 4, "both-sides")
        result2 = find('"tool_use_id":"toolu_000002"')
        interrupt2 = next(i for i in range(result2, len(lines)) if '"uuid"' in lines[i] and "Request interrupted" in lines[i])
        damaged = [lines[i][: lines[i].index('"uuid"')] if i == result2 else lines[i] for i in range(len(lines)) if i != interrupt2]
        self.check_turns(self.body_of(s, "cut-and-lost", damaged), 4, "cut-and-lost")

    def test_many_records_before_one_merged_copy(self):
        s = series(("go", "ok"))
        for _ in range(1200):
            s.prompt("again", copy=False)
        s.copy("user", [{"type": "text", "text": "again"}, self.INTR, self.INTR])
        s.reply("answer")
        s.prompt("next one")
        s.reply("bye")
        lines = s.jsonl()
        k = nth_record(lines, "next one")
        lines[k] = lines[k][: lines[k].index("next one") + 4]
        out, err, code = self.run_tool(s.write(self.dir / "many", lines))
        self.assertEqual(code, 0, err[-500:])
        self.assertNotIn("Traceback", err)


class Round105(Base):
    INTR = {"type": "text", "text": "[Request interrupted by user]"}

    def body_of(self, s, name, lines, *args):
        out, _, code = self.run_tool(s.write(self.dir / name, lines), "--tools", "full", *args)
        self.assertEqual(code, 0, name)
        return out[out.find("## Turn 1 "):]

    @staticmethod
    def text(t):
        return {"type": "text", "text": t}

    def test_cut_record_after_a_repeated_reply(self):
        s = Session()
        s.prompt("first prompt here")
        s.reply("Done.")
        s._rec("user", {"role": "user", "content": "second prompt here"})
        s.copy("assistant", [self.text("Done.")])
        s.copy("user", [self.text("second prompt here")])
        s.reply("Done.")
        k = len(s.lines) - 1
        s._rec("user", {"role": "user", "content": "third prompt here"})
        s.copy("assistant", [self.text("Done.")])
        s.copy("user", [self.text("third prompt here")])
        s.reply("Third answer.")
        lines = s.jsonl()
        lines[k] = lines[k][: lines[k].index('"type":"assistant"') + 5]
        body = self.body_of(s, "cut-done", lines)
        self.assertEqual(body.split("\n").count("Done."), 2)

    def test_interruption_kept_when_the_session_ends_interrupted(self):
        s = Session()
        s.prompt("first prompt here")
        s.reply("Done.")
        s.copy("assistant", [self.text("Done.")])
        s.prompt("second prompt here")
        s.reply("Done.")
        s.interrupt()
        k = len(s.lines) - 1
        s._rec("user", {"role": "user", "content": "third prompt here"})
        s.copy("assistant", [self.text("Done.")])
        s.copy("user", [self.INTR, self.text("third prompt here")])
        s.reply("Third answer.")
        s.interrupt()
        lines = s.jsonl()
        lines[k] = lines[k][:28]
        body = self.body_of(s, "ends-interrupted", lines)
        self.assertTrue(ordered(body, ["second prompt here", "Done.", "[Request interrupted", "third prompt here", "Third answer.", "[Request interrupted"]))
        self.assertEqual(body.split("\n").count("Done."), 2)

    def test_unique_reply_after_a_lost_repeated_prompt(self):
        pairs = [("first prompt", "Alpha."), ("continue", "Beta."), ("continue", "UNIQUE reply text"), ("last prompt", "Last reply.")]
        for reply_first in (False, True):
            s = Session()
            prev = None
            for p, r in pairs:
                s._rec("user", {"role": "user", "content": p})
                if prev is not None and reply_first:
                    s.copy("assistant", [self.text(prev)])
                s.copy("user", [self.text(p)])
                if prev is not None and not reply_first:
                    s.copy("assistant", [self.text(prev)])
                s.reply(r)
                prev = r
            lines = s.jsonl()
            drop = {nth_record(lines, "continue", 0), nth_record(lines, "UNIQUE reply text")}
            body = self.body_of(s, f"unique-{reply_first}", [x for i, x in enumerate(lines) if i not in drop])
            self.assertTrue(ordered(body, [w for p in pairs for w in p]), reply_first)

    def test_cut_edited_prompt_at_the_end(self):
        s = Session()
        s.prompt("PROMPT_ONE set up the project")
        s.reply("REPLY_ONE set up done")
        r1 = s.last
        old = "please add the feature to the parser module, version X with care"
        s._rec("user", {"role": "user", "content": old})
        s.copy("assistant", [self.text("REPLY_ONE set up done")])
        s.copy("user", [self.text(old)])
        s.reply("REPLY_TWO_OLD feature X added")
        s.last = r1
        s._rec("user", {"role": "user", "content": "please add the feature to the parser module, version Y and tests"})
        lines = s.jsonl()
        lines[-1] = lines[-1][: lines[-1].index("version ") + 8]
        body = self.body_of(s, "edited-end", lines)
        self.assertIn("REPLY_TWO_OLD", body)
        self.assertIn("ends with a record cut off", body)
        self.assertIn("parser module, version", body.split("ends with a record cut off")[1])

    def compacted(self, prompt_first):
        s = Session()
        pending = None

        def copies(blocks):
            nonlocal pending
            if pending and not prompt_first:
                s.copy("assistant", pending)
            s.copy("user", blocks)
            if pending and prompt_first:
                s.copy("assistant", pending)
            pending = None

        def prompt(t):
            s._rec("user", {"role": "user", "content": t}, promptId="p")
            copies([self.text(t)])

        prompt("PA set up")
        pending = s.reply("RA set")
        prompt("continue please")
        s.reply("RSAME ok")
        pending = None
        s.lines.append({"parentUuid": None, "logicalParentUuid": s.last, "isSidechain": False, "type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
                        "uuid": "00000000-0000-4000-8000-000000000900", "timestamp": "2026-01-01T01:00:00.000Z", "sessionId": s.sid, "compactMetadata": {"trigger": "auto"}})
        s.last = "00000000-0000-4000-8000-000000000900"
        summary = "This session is being continued from a previous conversation that ran out of context. The summary below covers it.\n\nSummary: set up."
        s._rec("user", {"role": "user", "content": summary}, isCompactSummary=True)
        s.copy("user", [self.text(summary)])
        prompt("continue please")
        call = s.call("t1", "Bash", {"command": "pytest"})
        res = s.result("t1", "OUT_3passed")
        s.copy("assistant", call)
        s.copy("user", [res])
        pending = s.reply("RSAME ok")
        prompt("PZ final")
        s.reply("RZ end")
        return s

    def test_compaction_counts(self):
        for prompt_first in (False, True):
            s = self.compacted(prompt_first)
            lines = s.jsonl()
            result = nth_record(lines, "OUT_3passed")
            reply = nth_record(lines, "RSAME ok", 1)
            body = self.body_of(s, f"compact-reply-{prompt_first}", [x for i, x in enumerate(lines) if i not in (result, reply)])
            self.assertTrue(ordered(body, ["continue please", "RSAME ok", "continue please", "pytest", "OUT_3passed", "RSAME ok", "PZ final"]), prompt_first)
            again = nth_record(lines, "continue please", 1)
            body = self.body_of(s, f"compact-prompt-{prompt_first}", lines[:again] + lines[again + 1 :])
            self.assertTrue(ordered(body, ["continue please", "RSAME ok", "continue please", "pytest", "RSAME ok", "PZ final"]), prompt_first)
            summary = nth_record(lines, "This session is being continued")
            cut = lines[:summary] + [lines[summary][: lines[summary].index("ran out of")]] + lines[summary + 1 : again] + lines[again + 1 :]
            body = self.body_of(s, f"compact-cut-{prompt_first}", cut)
            self.assertTrue(ordered(body, ["continue please", "RSAME ok", "continue please", "pytest", "RSAME ok", "PZ final"]), prompt_first)

    def test_interrupted_reply_and_the_next_lost(self):
        s = Session()
        s.prompt("PA explain")
        ra = s.reply("RA partial explanation")
        s.interrupt()
        s._rec("user", {"role": "user", "content": "PB shorter please"})
        s.copy("user", [self.INTR, self.text("PB shorter please")])
        s.copy("assistant", ra)
        rb = s.reply("RB short")
        s._rec("user", {"role": "user", "content": "continue please"})
        s.copy("user", [self.text("continue please")])
        s.copy("assistant", rb)
        rc = s.reply("RSAME ok")
        s._rec("user", {"role": "user", "content": "PZ final"})
        s.copy("user", [self.text("PZ final")])
        s.copy("assistant", rc)
        s.reply("RZ end")
        lines = s.jsonl()
        drop = {nth_record(lines, "RA partial"), nth_record(lines, "RB short")}
        body = self.body_of(s, "interrupted-pf", [x for i, x in enumerate(lines) if i not in drop])
        self.assertTrue(ordered(body, ["PA explain", "RA partial explanation", "[Request interrupted", "PB shorter please", "RB short", "continue please", "RSAME ok", "PZ final"]))

    def test_cut_reply_not_rebuilt_from_another_records_copy(self):
        s = Session()
        s.prompt("PA start")
        calls = s.assistant(self.text("TXT_both"), {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls /w/a"}}, {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "ls /w/b"}})
        r1, r2 = s.result("t1", "OUT_a"), s.result("t2", "OUT_b")
        s.copy("assistant", calls)
        s.copy("user", [r1, r2])
        prev = s.reply("RSAME ok")
        s._rec("user", {"role": "user", "content": "continue please"})
        s.copy("user", [self.text("continue please")])
        s.copy("assistant", prev)
        call = s.call("t3", "Bash", {"command": "ls /w/c"}, "TXT_c")
        res = s.result("t3", "OUT_c")
        s.copy("assistant", call)
        s.copy("user", [res])
        prev = s.reply("RSAME ok")
        s._rec("user", {"role": "user", "content": "continue please"})
        s.copy("user", [self.text("continue please")])
        s.copy("assistant", prev)
        prev = s.reply("RSAME ok")
        s._rec("user", {"role": "user", "content": "PZ final"})
        s.copy("user", [self.text("PZ final")])
        s.copy("assistant", prev)
        s.reply("RZ end")
        lines = s.jsonl()
        k = nth_record(lines, "TXT_c")
        lost = nth_record(lines, "RSAME ok", 1)
        m = lines[k].index('"message"')
        lines[k] = lines[k][: m + (lines[k].index('"uuid"') - m) // 2]
        body = self.body_of(s, "cut-text", lines[:lost] + lines[lost + 1 :])
        self.assertTrue(ordered(body, ["PA start", "RSAME ok", "continue please", "TXT_c", "ls /w/c", "OUT_c", "RSAME ok", "continue please", "RSAME ok", "PZ final"]))
        self.assertEqual(body.split("\n").count("RSAME ok"), 3)

    def test_reply_copied_after_the_next_prompts_record(self):
        s = Session()
        s.prompt("PA go")
        ra = s.reply("Done.")
        s._rec("user", {"role": "user", "content": "PB more"})
        s.copy("assistant", ra)
        s.copy("user", [self.text("PB more")])
        rb = s.reply("Done.")
        s.interrupt()
        k = len(s.lines) - 1
        s._rec("user", {"role": "user", "content": "PC after"})
        s.copy("assistant", rb)
        s.copy("user", [self.INTR, self.text("PC after")])
        s.reply("RC fin")
        lines = s.jsonl()
        body = self.body_of(s, "rf-done", lines[:k] + lines[k + 1 :])
        self.assertEqual(body.split("\n").count("Done."), 2)
        self.assertTrue(ordered(body, ["PB more", "Done.", "[Request interrupted", "PC after", "RC fin"]))

    def test_prompt_cut_in_its_parent(self):
        s = Session()
        prev = None
        for i, (p, r) in enumerate((("PA go", "RA ok"), ("continue", "RB ok"), ("continue", "RC ok"), ("continue", "RD ok"), ("PZ end", "RZ ok"))):
            s._rec("user", {"role": "user", "content": p})
            if prev:
                s.copy("assistant", prev)
            s.copy("user", [self.text(p)])
            prev = s.reply(r)
        lines = s.jsonl()
        k = [i for i, x in enumerate(lines) if '"uuid"' in x and '"content":"continue"' in x][1]
        lost_copy = [i for i, x in enumerate(lines) if "api-request" in x and '"text":"continue"' in x][2]
        damaged = [x[:41] if i == k else x for i, x in enumerate(lines) if i != lost_copy]
        body = self.body_of(s, "cut-parent", damaged)
        self.assertTrue(ordered(body, ["PA go", "RA ok", "continue", "RB ok", "continue", "RC ok", "continue", "RD ok", "PZ end"]))

    def test_lost_record_from_a_cut_copy(self):
        s = Session()
        s.prompt("PA go")
        call = s.call("t1", "Bash", {"command": "ls"}, "TXT_one working")
        res = s.result("t1", "OUT_one")
        s.copy("assistant", call)
        s.copy("user", [res])
        s.reply("RA fin")
        lines = s.jsonl()
        rec = nth_record(lines, "TXT_one")
        copy = next(i for i, x in enumerate(lines) if "api-request" in x and "TXT_one" in x)
        cut = lines[copy][: lines[copy].index('"tool_use"') + 4]
        body = self.body_of(s, "cut-copy", [cut if i == copy else x for i, x in enumerate(lines) if i != rec])
        self.assertTrue(ordered(body, ["PA go", "TXT_one working", "ls", "OUT_one", "RA fin"]))

    def test_interruption_cut_before_its_kind(self):
        s = Session()
        s.prompt("PA go")
        s.reply("RA first")
        s.interrupt()  # (an earlier interruption, its copy lost)
        early = s.lines[-1]
        s._rec("user", {"role": "user", "content": "PB next"})
        ra = s.reply("RA working")
        s.interrupt()
        cut = s.lines[-1]
        s._rec("user", {"role": "user", "content": "continue"})
        s.copy("assistant", ra)
        s.copy("user", [self.INTR, self.text("continue")])
        s.reply("RB fin")
        lines = s.jsonl()
        k = next(i for i, x in enumerate(lines) if json.loads(x).get("uuid") == cut["uuid"])
        line = lines[k]
        for name, at in (("parent", line.index('"isSidechain"')), ("role", line.index('"content"') + 2), ("in-role", line.index('"role":"user') + 11)):
            body = self.body_of(s, f"cut-interrupt-{name}", lines[:k] + [line[:at]] + lines[k + 1 :])
            self.assertTrue(ordered(body, ["RA working", "[Request interrupted", "continue", "RB fin"]), name)

    def test_lost_result_and_reply_before_a_prompt(self):
        s = Session()
        s.prompt("PA go")
        call = s.call("t2", "Bash", {"command": "ls"}, "TXT_two")
        res = s.result("t2", "OUT_two")
        s.copy("assistant", call)
        s.copy("user", [res])
        s.reply("RSAME ok")
        s._rec("user", {"role": "user", "content": "PZ final"})
        s.copy("user", [self.text("PZ final")])
        s.reply("RZ end")
        lines = s.jsonl()
        drop = {nth_record(lines, "OUT_two"), nth_record(lines, "RSAME ok")}
        body = self.body_of(s, "result-and-reply", [x for i, x in enumerate(lines) if i not in drop])
        between = body[body.find("OUT_two") : body.find("PZ final")]
        self.assertIn("Records are missing", between)

    def test_first_prompt_cut_and_its_copy_lost(self):
        s = Session()
        s.prompt("PA start")
        ra = s.reply("RA one")
        s._rec("user", {"role": "user", "content": "PB again"})
        s.copy("user", [self.text("PB again")])
        s.copy("assistant", ra)
        rb = s.reply("RB two")
        s._rec("user", {"role": "user", "content": "PZ final"})
        s.copy("user", [self.text("PZ final")])
        s.copy("assistant", rb)
        s.reply("RZ end")
        lines = s.jsonl()
        half = lambda x: x[: x.index('"message"') + (x.index('"uuid"') - x.index('"message"')) // 2]
        first_copy = next(i for i, x in enumerate(lines) if "api-request" in x and "PA start" in x)
        pb = nth_record(lines, "PB again")
        damaged = [half(x) if i in (0, pb) else x for i, x in enumerate(lines) if i != first_copy]
        body = self.body_of(s, "first-cut", damaged)
        self.assertNotIn("PB again", body[: body.find("RA one")])
        self.assertTrue(ordered(body, ["RA one", "PB again", "RB two", "PZ final"]))

    def test_reply_copy_after_a_later_gap(self):
        s = Session()
        s.prompt("PA deploy")
        call = s.call("t1", "Bash", {"command": "make deploy"})
        res = s.result("t1", "The user doesn't want to proceed with this tool use. The tool use was rejected.", err=True)
        s.interrupt()
        s._rec("user", {"role": "user", "content": "PB run tests first"})
        k = len(s.lines) - 1
        s.copy("assistant", call)
        s.interrupt()
        s._rec("user", {"role": "user", "content": "PC just lint"})
        s.copy("user", [res, self.INTR, self.text("PB run tests first"), self.INTR, self.text("PC just lint")])
        merged = len(s.lines) - 1
        rc = s.reply("RC lint clean")
        lost = len(s.lines) - 1
        s._rec("user", {"role": "user", "content": "PZ final"})
        s.copy("assistant", rc)
        s.copy("user", [self.text("PZ final")])
        s.reply("RZ end")
        lines = s.jsonl()
        half = lambda x: x[: x.index('"message"') + (x.index('"uuid"') - x.index('"message"')) // 2]
        body = self.body_of(s, "later-gap", [half(x) if i == k else x for i, x in enumerate(lines) if i not in (merged, lost)])
        self.assertTrue(ordered(body, ["make deploy", "PC just lint", "RC lint clean", "PZ final"]))
        self.assertEqual(body.count("RC lint clean"), 1)

    def test_three_lost_in_a_reply_first_file(self):
        turns = [("PA one", "RA one"), ("PB two", "RB two"), ("PC three", "RC three"), ("PD four", "RD four"), ("PE five", "RE five")]
        s = Session()
        last = None
        for prompt, reply in turns:
            if last is not None:
                s.copy("assistant", [self.text(last)])
            s.prompt(prompt)
            s.reply(reply)
            last = reply
        lines = s.jsonl()
        records = [i for i, x in enumerate(lines) if '"uuid"' in x and "api-request" not in x]
        for drop in ((2, 6, 10), (6, 10, 14)):
            with self.subTest(drop=drop):
                self.assertTrue(all(i in records for i in drop))
                body = self.body_of(s, "three-lost", [x for i, x in enumerate(lines) if i not in drop])
                self.assertTrue(ordered(body, [w for t in turns for w in t]))
                self.assertNotIn("hold nothing more", body)


class Round106(Base):
    INTR = {"type": "text", "text": "[Request interrupted by user]"}
    REJECTED = "The user doesn't want to proceed with this tool use. The tool use was rejected."
    body_of = Round105.body_of
    text = staticmethod(Round105.text)

    @staticmethod
    def rec(lines, needle):
        return next(i for i, x in enumerate(lines) if '"uuid"' in x and "api-request" not in x and needle in x)

    def prompt_then_copies(self, s, text, previous, pf, before=()):
        s._rec("user", {"role": "user", "content": text})
        if previous is not None and not pf:
            s.copy("assistant", previous)
        s.copy("user", [*before, self.text(text)])
        if previous is not None and pf:
            s.copy("assistant", previous)

    def test_final_interruption_keeps_the_turns(self):
        # (every interruption says the same: the last one's text matches an
        # earlier copy, which is no sign of a rewind)
        s = Session()
        s.prompt("first prompt AAA")
        s.reply("first reply BBB")
        s._rec("user", {"role": "user", "content": "second prompt CCC"})
        s.copy("assistant", [self.text("first reply BBB")])
        s.copy("user", [self.text("second prompt CCC")])
        s.reply("second reply DDD, cut short")
        s.interrupt()
        s._rec("user", {"role": "user", "content": "third prompt EEE"})
        s.copy("assistant", [self.text("second reply DDD, cut short")])
        s.copy("user", [self.INTR, self.text("third prompt EEE")])
        s.assistant(self.text("third reply FFF part one"), self.text("third reply GGG part two"))
        s.interrupt()
        lines = s.jsonl()
        drop = {nth_record(lines, "first reply BBB"), nth_record(lines, "GGG")}
        body = self.body_of(s, "final-intr", [x for i, x in enumerate(lines) if i not in drop])
        self.assertTrue(ordered(body, ["AAA", "BBB", "CCC", "DDD", "[Request interrupted", "EEE", "FFF"]))

    def test_lost_reply_and_prompt_with_one_pair_of_copies(self):
        for intr in (False, True):
            for pf in (False, True):
                with self.subTest(intr=intr, pf=pf):
                    s = Session()
                    s.prompt("first prompt AAA")
                    bbb = s.reply("first reply BBB")
                    if intr:
                        s.interrupt()
                    self.prompt_then_copies(s, "second prompt CCC", bbb, pf, [self.INTR] if intr else [])
                    s.reply("second reply DDD")
                    lines = s.jsonl()
                    keep = [x for x in lines if not ('"uuid"' in x and "api-request" not in x and ("BBB" in x or "CCC" in x or "interrupted" in x))]
                    body = self.body_of(s, f"one-pair-{intr}{pf}", keep)
                    self.assertTrue(ordered(body, ["AAA", "BBB", "CCC", "DDD"]))

    def test_reply_with_thinking_rebuilt_from_a_late_copy(self):
        for first_copy in (True, False):
            with self.subTest(first_copy=first_copy):
                s = Session()
                s.prompt("PROMPT0q please do step 0 now")
                blocks = [{"type": "thinking", "thinking": "THINK0t pondering", "signature": "x"}, self.text("REPLY0a answer text")]
                s.assistant(*blocks)
                self.prompt_then_copies(s, "PROMPT1q please do step 1 now", blocks, True)
                s.reply("REPLY1a fine")
                lines = s.jsonl()
                drop = {nth_record(lines, "REPLY0a")} | (set() if first_copy else {next(i for i, x in enumerate(lines) if "api-request" in x)})
                body = self.body_of(s, f"thinking-{first_copy}", [x for i, x in enumerate(lines) if i not in drop])
                self.assertTrue(ordered(body, ["PROMPT0q", "REPLY0a", "PROMPT1q", "REPLY1a"]))

    def test_lost_prompt_when_the_first_copy_is_damaged(self):
        for how in ("cut", "lost"):
            with self.subTest(how=how):
                s = Session()
                s.prompt("PROMPT0q please do step 0 now")
                r = s.reply("REPLY0a answer text")
                self.prompt_then_copies(s, "PROMPT1q please do step 1 now", r, True)
                s.reply("REPLY1a answer text")
                lines = [x for x in s.jsonl() if "PROMPT1q" not in x or "api-request" in x]
                if how == "cut":
                    lines[1] = lines[1][:130]
                else:
                    del lines[1]
                body = self.body_of(s, f"first-copy-{how}", lines)
                self.assertTrue(ordered(body, ["REPLY0a", "PROMPT1q", "REPLY1a"]))

    def rejected(self, pf, first, second, text="Deploying.", interrupted_before=False, after_tool=False):
        s = Session()
        s.prompt("first prompt please")
        r = s.reply("partial first reply" if interrupted_before else "first reply")
        if interrupted_before:
            s.interrupt()
        self.prompt_then_copies(s, first, r, pf, [self.INTR] if interrupted_before else [])
        call = s.call("toolu_1", "Bash", {"command": "make deploy"}, text)
        res = s.result("toolu_1", self.REJECTED, err=True)
        s.interrupt()
        s._rec("user", {"role": "user", "content": second})
        if not pf:
            s.copy("assistant", call)
        s.copy("user", [res, self.INTR, self.text(second)])
        if pf:
            s.copy("assistant", call)
        if after_tool:
            lint = s.call("toolu_2", "Bash", {"command": "make lint"}, "Linting.")
            done = s.result("toolu_2", "lint ok")
            s.copy("assistant", lint)
            s.copy("user", [done])
        rr = s.reply("third reply")
        self.prompt_then_copies(s, "fourth prompt", rr, pf)
        s.reply("fourth reply")
        return s

    def test_cut_prompt_before_a_rejected_call(self):
        for pf in (False, True):
            for interrupted_before in (False, True):
                for cut in (64, 90):
                    with self.subTest(pf=pf, interrupted_before=interrupted_before, cut=cut):
                        s = self.rejected(pf, "second prompt ALPHA", "third prompt BRAVO", interrupted_before=interrupted_before)
                        lines = s.jsonl()
                        a, b = self.rec(lines, '"content":"second prompt ALPHA"'), self.rec(lines, '"content":"third prompt BRAVO"')
                        body = self.body_of(s, "alpha", [x[:cut] if i == a else x for i, x in enumerate(lines) if i != b])
                        self.assertTrue(ordered(body, ["ALPHA", "make deploy", "BRAVO", "third reply"]))
                        self.assertEqual(body.count("BRAVO"), 1)

    def test_cut_result_of_a_rejected_call(self):
        for pf in (False, True):
            with self.subTest(pf=pf):
                s = self.rejected(pf, "second prompt run it", "third prompt instead", after_tool=True)
                lines = s.jsonl()
                k = next(i for i, x in enumerate(lines) if '"tool_result"' in x and '"uuid"' in x)
                body = self.body_of(s, "rejected-cut", [x[:90] if i == k else x for i, x in enumerate(lines)])
                self.assertEqual(body.count("third prompt instead"), 1)
                self.assertTrue(ordered(body, ["make deploy", "[Request interrupted", "third prompt instead"]))

    def test_lost_text_before_a_rejected_call(self):
        for pf in (False, True):
            for also in ("", "lost", "cut"):
                with self.subTest(pf=pf, also=also):
                    s = self.rejected(pf, "second prompt run it", "third prompt instead", text="I will deploy now.")
                    lines = s.jsonl()
                    t, p = self.rec(lines, '"I will deploy now."'), self.rec(lines, '"content":"third prompt instead"')
                    keep = [x[:120] if (i == p and also == "cut") else x for i, x in enumerate(lines) if i != t and not (i == p and also == "lost")]
                    body = self.body_of(s, "deploy-text", keep)
                    self.assertTrue(ordered(body, ["second prompt run it", "I will deploy now.", "make deploy", "third prompt instead"]))

    def test_cut_reply_and_a_lost_prompt_before_a_call(self):
        for pf in (False, True):
            for parallel in (False, True):
                with self.subTest(pf=pf, parallel=parallel):
                    s = Session()
                    prev = None
                    for n in (0, 1):
                        self.prompt_then_copies(s, f"PROMPT{n} words", prev, pf)
                        prev = s.reply(f"REPLY{n} said")
                    self.prompt_then_copies(s, "PROMPT2 words", prev, pf)
                    if parallel:
                        b = [self.text("TXT2 run"), {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/f/a"}}, {"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "/f/b"}}]
                        s.assistant(*b)
                        r1, r2 = s.result("t1", "OUTA"), s.result("t2", "OUTB")
                        s.copy("assistant", b)
                        s.copy("user", [r1, r2])
                    else:
                        c = s.call("t1", "Bash", {"command": "ls"}, "TXT2 run")
                        r = s.result("t1", "OUTA")
                        s.copy("assistant", c)
                        s.copy("user", [r])
                    prev = s.reply("REPLY2 said")
                    self.prompt_then_copies(s, "FINAL words", prev, pf)
                    s.reply("FINAL said")
                    lines = s.jsonl()
                    a, b2 = self.rec(lines, '"REPLY0 said"'), self.rec(lines, '"content":"PROMPT2 words"')
                    cut = lines[a].index('"uuid"')
                    body = self.body_of(s, "cut-reply", [x[:cut] if i == a else x for i, x in enumerate(lines) if i != b2])
                    self.assertTrue(ordered(body, ["PROMPT0", "REPLY0", "PROMPT1", "REPLY1", "PROMPT2", "TXT2 run", "REPLY2", "FINAL words"]))

    def test_copied_result_in_batch_order(self):
        s = Session()
        s.prompt("read both files")
        b = [self.text("Reading both."), {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/f/alpha.txt"}}, {"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "/f/beta.txt"}}]
        s.assistant(*b)
        r1, r2 = s.result("t1", "ALPHA CONTENT"), s.result("t2", "BETA CONTENT")
        s.copy("assistant", b)
        s.copy("user", [r1, r2])
        r = s.reply("Both read.")
        self.prompt_then_copies(s, "thanks", r, False)
        s.reply("welcome")
        lines = s.jsonl()
        k = next(i for i, x in enumerate(lines) if '"tool_result"' in x and "BETA CONTENT" in x and "api-request" not in x)
        body = self.body_of(s, "batch-order", [x for i, x in enumerate(lines) if i != k])
        self.assertTrue(ordered(body, ["ALPHA CONTENT", "BETA CONTENT", "Both read."]))

    def test_lost_call_of_a_rejection_has_a_marked_note(self):
        for tools in ("full", "summary", "none"):
            with self.subTest(tools=tools):
                s = Session()
                s.prompt("PROMPT0 deploy it")
                s.call("toolu_9", "Bash", {"command": "make deploy CMD9x"}, "Deploying.")
                s.result("toolu_9", self.REJECTED, err=True)
                s.interrupt()
                s.prompt("PROMPT1 later")
                s.reply("REPLY1 done")
                lines = s.jsonl()
                k = self.rec(lines, "CMD9x")
                out, _, code = self.run_tool(s.write(self.dir / f"lost-rejected-{tools}", [x for i, x in enumerate(lines) if i != k]), "--tools", tools)
                self.assertEqual(code, 0)
                self.assertRegex(out, r"> ⚠️\S* ⟦\w+⟧ _A tool call is missing here: its record was lost\._")
                self.assertIn("rejected a tool call whose record was lost", out)

    def test_damaged_reply_before_an_interruption_and_a_lost_prompt(self):
        # (prompt first; the first prompt's copy and Claude's reply cut, the
        # next prompt and the last reply lost: the reply's copy, the file's
        # last line, comes back before the interruption)
        s = Session()
        s.prompt("PROMPT0q please do step 0 now")
        s.copy("user", [self.text("PROMPT0q please do step 0 now")])
        r = s.reply("REPLY0a partial")
        s.interrupt()
        s._rec("user", {"role": "user", "content": "PROMPT1q please do step 1 now"})
        s.copy("user", [self.INTR, self.text("PROMPT1q please do step 1 now")])
        s.copy("assistant", r)
        s.reply("REPLY1a answer text")
        lines = s.jsonl()
        first_copy = next(i for i, x in enumerate(lines) if "api-request" in x)
        reply = self.rec(lines, '"REPLY0a partial"')
        drop = {self.rec(lines, '"content":"PROMPT1q'), self.rec(lines, "REPLY1a")}
        damaged = [x[:119] if i == first_copy else x[:85] if i == reply else x for i, x in enumerate(lines) if i not in drop]
        body = self.body_of(s, "damaged-reply-intr", damaged)
        self.assertTrue(ordered(body, ["PROMPT0q", "REPLY0a partial", "[Request interrupted", "PROMPT1q"]), body)

    def test_lost_reply_after_a_rejection_with_a_cut_interruption(self):
        # (reply first; the result's copy cut, Claude's reply lost and the
        # interruption after it cut: the near edge is not the later copy of
        # an interruption, sent after the reply's)
        s = Session()
        s.prompt("PROMPT0q please do step 0 now")
        s.copy("user", [self.text("PROMPT0q please do step 0 now")])
        call = s.call("t0_r", "Bash", {"command": "echo CMD0r"}, "STEP0r deploying")
        res = s.result("t0_r", self.REJECTED, err=True)
        s.interrupt()
        s._rec("user", {"role": "user", "content": "PROMPT1q please do step 1 now"})
        s.copy("assistant", call)
        s.copy("user", [res, self.INTR, self.text("PROMPT1q please do step 1 now")])
        r = s.reply("REPLY1a partial")
        s.interrupt()
        self.prompt_then_copies(s, "PROMPT2q please do step 2 now", r, False, [self.INTR])
        r2 = s.reply("REPLY2a answer text")
        self.prompt_then_copies(s, "PROMPT3q please do step 3 now", r2, False)
        s.reply("REPLY3a answer text")
        lines = s.jsonl()
        res_copy = next(i for i, x in enumerate(lines) if "api-request" in x and "tool_result" in x)
        intr2 = [i for i, x in enumerate(lines) if '"uuid"' in x and "api-request" not in x and "[Request interrupted" in x][1]
        drop = self.rec(lines, '"REPLY1a partial"')
        damaged = [x[:192] if i == res_copy else x[:56] if i == intr2 else x for i, x in enumerate(lines) if i != drop]
        body = self.body_of(s, "cut-intr-lost-reply", damaged)
        self.assertTrue(ordered(body, ["PROMPT0q", "CMD0r", "PROMPT1q", "REPLY1a partial", "PROMPT2q", "REPLY2a", "PROMPT3q", "REPLY3a"]), body)


class Round107(Base):
    """Sessions of the turn kinds the round-107 review used, damaged by line."""

    INTR = {"type": "text", "text": "[Request interrupted by user]"}
    REJECTED = "The user doesn't want to proceed with this tool use. The tool use was rejected."
    body_of = Round105.body_of

    @staticmethod
    def T(t):
        return {"type": "text", "text": t}

    def build(self, kinds, pf):
        s, prev, before, want = Session(), None, [], []
        for n, k in enumerate([*kinds, "final"]):
            p = f"PRM{n}x ask about step {n}"
            s._rec("user", {"role": "user", "content": p}, promptId="p")
            if prev is not None and not pf:
                s.copy("assistant", prev)
            s.copy("user", [*before, self.T(p)])
            if prev is not None and pf:
                s.copy("assistant", prev)
            want.append(p)
            before = []
            if k == "final":
                s.reply(f"RPL{n}z the end")
                want.append(f"RPL{n}z the end")
                break
            if k == "plain":
                prev = s.reply(f"RPL{n}a plain answer")
                want.append(f"RPL{n}a plain answer")
            elif k == "tool":
                c = s.call(f"toolu_{n}", "Bash", {"command": f"echo CMD{n}c"}, f"TXT{n}c running")
                r = s.result(f"toolu_{n}", f"OUT{n}c result")
                s.copy("assistant", c)
                s.copy("user", [r])
                prev = s.reply(f"RPL{n}c done")
                want += [f"TXT{n}c running", f"CMD{n}c", f"RPL{n}c done"]
            elif k == "par":
                b = [self.T(f"TXT{n}p reading"), {"type": "tool_use", "id": f"toolu_{n}a", "name": "Read", "input": {"file_path": f"/f/A{n}p"}},
                     {"type": "tool_use", "id": f"toolu_{n}b", "name": "Read", "input": {"file_path": f"/f/B{n}p"}}]
                s.assistant(*b)
                r1, r2 = s.result(f"toolu_{n}a", f"OUTA{n}p first"), s.result(f"toolu_{n}b", f"OUTB{n}p second")
                s.copy("assistant", b)
                s.copy("user", [r1, r2])
                prev = s.reply(f"RPL{n}p both")
                want += [f"TXT{n}p reading", f"OUTA{n}p first", f"OUTB{n}p second", f"RPL{n}p both"]
            elif k == "intr":
                prev = s.reply(f"RPL{n}i partial cut")
                s.interrupt()
                before = [self.INTR]
                want.append(f"RPL{n}i partial cut")
            elif k == "thintr":
                prev = s.assistant({"type": "thinking", "thinking": f"THK{n}u musing", "signature": "sig"}, self.T(f"RPL{n}u half said"))
                s.interrupt()
                before = [self.INTR]
                want += [f"THK{n}u musing", f"RPL{n}u half said"]
        return s, want

    def check(self, kinds, pf, damage, gone=(), tools="summary"):
        s, want = self.build(kinds, pf)
        lines = s.jsonl()
        out = [x if damage.get(i) is None else x[: damage[i]] for i, x in enumerate(lines) if not (i in damage and damage[i] is None)]
        name = f"{'-'.join(kinds)}-{'pf' if pf else 'rf'}-{'-'.join(f'{i}{c or ""}' for i, c in sorted(damage.items()))}"
        body = self.body_of(s, name, out, "--tools", tools, "--thinking")
        expect = [w for w in want if w not in gone]
        self.assertTrue(ordered(body, expect), (name, [(w, body.find(w)) for w in expect]))

    def test_interrupted_reply_whose_next_copy_is_cut(self):
        self.check(["intr"], False, {2: None, 6: 100, 7: None}, gone={"RPL1z the end"})
        self.check(["plain", "intr"], True, {6: None, 9: 100, 11: None}, gone={"RPL2z the end"})
        self.check(["plain", "intr", "intr"], True, {6: None, 9: 222, 11: 137})

    def test_cut_reply_beside_another_cut_record(self):
        self.check(["plain", "intr"], True, {6: 146, 7: 233})
        self.check(["plain", "intr", "plain"], True, {6: 162, 9: 182})

    def test_thinking_of_an_interrupted_reply(self):
        for pf in (True, False):
            self.check(["plain", "thintr"], pf, {6: None, 8: None})

    def test_reply_after_a_cut_prompt(self):
        self.check(["intr", "thintr"], True, {4: 137, 5: None, 8: None})
        self.check(["intr", "thintr"], True, {4: 137, 5: None, 7: None, 8: None})

    def test_copied_parallel_result_before_a_damaged_reply(self):
        self.check(["par"], False, {6: 86, 9: 197}, tools="full")

    def test_lost_prompt_before_a_reply_whose_copy_is_cut(self):
        self.check(["plain", "tool", "intr"], True, {12: None, 17: None, 19: 26})

    def test_lost_prompt_whose_neighbours_copies_are_cut(self):
        self.check(["plain", "tool"], True, {1: 26, 3: None, 5: 55, 13: 39})

    def test_output_by_another_name_for_the_transcript(self):
        s = Session()
        s.prompt("hello there")
        s.reply("hi")
        path = s.write(self.dir / "hard")
        size = path.stat().st_size
        os.link(path, self.dir / "hard.md")
        for target in (str(self.dir / "hard.md"), f"/proc/self/root{self.dir / 'hard.md'}"):
            with self.subTest(target=target):
                _, err, code = self.run_tool(path, "-o", target)
                self.assertNotEqual(code, 0)
                self.assertIn("same file", err)
                self.assertEqual(path.stat().st_size, size)

    def test_output_by_a_proc_path(self):
        # (/proc/self/root/…: a folder by another name, the file in it
        # replaced like any other, never written in place)
        s = Session()
        s.prompt("hello there")
        s.reply("hi")
        path = s.write(self.dir / "proc")
        other = Session()
        other.prompt("another session")
        other.reply("left alone")
        theirs = other.write(self.dir / "proc-other")
        before = theirs.read_bytes()
        os.link(theirs, self.dir / "linked.md")
        (self.dir / "old.md").write_text("old text\n")
        for name in ("linked.md", "old.md", "new.md"):
            with self.subTest(name=name):
                _, err, code = self.run_tool(path, "-o", f"/proc/self/root{self.dir / name}")
                self.assertEqual(code, 0, err)
                text = (self.dir / name).read_text()
                self.assertTrue(text.startswith("---"), text[:40])
                self.assertIn("hello there", text)
                self.assertNotIn("old text", text)
        self.assertEqual(theirs.read_bytes(), before)

    def test_thinking_from_a_cut_copy(self):
        for pf in (True, False):
            s = Session()
            self.send(s, "PROMPT0x", None, pf)
            r = s.assistant({"type": "thinking", "thinking": "THINK0x musing", "signature": "sig"}, self.T("REPLY0x"))
            self.send(s, "PROMPT1x", r, pf)
            s.reply("FINALx")
            lines = s.jsonl()
            think = Round106.rec(lines, '"THINK0x musing"')
            copy = next(i for i, x in enumerate(lines) if "api-request-blob" in x and "THINK0x" in x)
            cut = lines[copy].index('"REPLY0x"') - 10
            body = self.body_of(s, f"cut-thinking-t-{pf}", [x[:cut] if i == copy else x for i, x in enumerate(lines) if i != think], "--thinking")
            self.assertTrue(ordered(body, ["PROMPT0x", "THINK0x musing", "REPLY0x", "PROMPT1x"]), body)
            self.assertNotIn("hold nothing more", body)

    # (the round-107 correctness review's cases)

    def send(self, s, text, prev, pf, before=()):
        s._rec("user", {"role": "user", "content": text}, promptId="p")
        if prev is not None and not pf:
            s.copy("assistant", prev)
        s.copy("user", [*before, self.T(text)])
        if prev is not None and pf:
            s.copy("assistant", prev)

    def compact(self, s, n):
        u = f"00000000-0000-4000-8000-{900 + n:012d}"
        s.lines.append({"parentUuid": s.last, "isSidechain": False, "type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
                        "uuid": u, "timestamp": "2026-01-01T01:00:00.000Z", "sessionId": s.sid, "compactMetadata": {"trigger": "auto"}})
        s.last = u
        txt = f"This session is being continued from a previous conversation that ran out of context. The summary below covers it.\n\nSUMMARY{n}x"
        s._rec("user", {"role": "user", "content": txt}, isCompactSummary=True)
        s.copy("user", [self.T(txt)])

    def queued(self, s, q):
        r = s._rec("attachment", None)
        att = {"type": "queued_command", "prompt": q, "origin": {"kind": "human"}}
        s.lines[-1] = {("attachment" if k == "message" else k): (att if k == "message" else v) for k, v in r.items()}  # (before its uuid, as written)

    def damaged(self, s, name, drop=(), cut=None, tools="full"):
        lines = s.jsonl()
        cut = cut or {}
        out = [x[: cut[i]] if i in cut else x for i, x in enumerate(lines) if i not in drop]
        return self.body_of(s, name, out, "--tools", tools)

    def test_lost_boundary_and_an_earlier_reply(self):
        for pf in (True, False):
            s = Session()
            self.send(s, "PROMPT0x", None, pf)
            r = s.reply("REPLY0x")
            self.send(s, "PROMPT1x", r, pf)
            call = s.call("t1", "Bash", {"command": "CMD1x"}, "TEXT1x")
            res = s.result("t1", "OUT1x")
            s.copy("assistant", call)
            s.copy("user", [res])
            s.reply("REPLY1x")
            self.compact(s, 2)
            self.send(s, "PROMPT3x", None, pf)
            s.reply("FINALREPLYx")
            lines = s.jsonl()
            drop = {Round106.rec(lines, '"REPLY0x"'), next(i for i, x in enumerate(lines) if "compact_boundary" in x)}
            body = self.damaged(s, f"lost-boundary-{pf}", drop)
            self.assertTrue(ordered(body, ["PROMPT0x", "REPLY0x", "PROMPT1x", "TEXT1x", "OUT1x", "REPLY1x", "PROMPT3x", "FINALREPLYx"]), body)

    def test_lost_prompt_after_a_lost_summary_copy(self):
        for pf in (True, False):
            s = Session()
            self.compact(s, 0)
            self.send(s, "PROMPT1x", None, pf)
            r = s.reply("REPLY1x")
            self.send(s, "PROMPT2x", r, pf)
            s.reply("FINALREPLYx")
            lines = s.jsonl()
            body = self.damaged(s, f"summary-copy-{pf}", {2, 3})
            self.assertTrue(ordered(body, ["SUMMARY0x", "PROMPT1x", "REPLY1x", "PROMPT2x"]), body)

    def test_first_prompt_said_again_its_copy_and_reply_lost(self):
        for pf in (True, False):
            s = Session()
            self.send(s, "continue", None, pf)
            r = s.reply("REPLY0x")
            self.send(s, "continue", r, pf)
            r = s.reply("REPLY1x")
            self.send(s, "PROMPT2x", r, pf)
            s.reply("FINALREPLYx")
            body = self.damaged(s, f"continue-first-{pf}", {1, 2})
            self.assertTrue(ordered(body, ["continue", "REPLY0x", "continue", "REPLY1x", "PROMPT2x"]), body)

    def test_rewind_after_an_interruption_new_prompt_cut(self):
        for pf in (True, False):
            s = Session()
            self.send(s, "PROMPTAx", None, pf)
            ra = s.reply("REPLYAx")
            branch = s.last
            self.send(s, "PROMPTXx", ra, pf)
            s.reply("REPLYXx")
            s.interrupt()
            s.last = branch
            self.send(s, "PROMPTBx", None, pf)
            rb = s.reply("REPLYBx")
            self.send(s, "PROMPTCx", rb, pf)
            s.reply("FINALx")
            lines = s.jsonl()
            body = self.damaged(s, f"rewind-cut-{pf}", {Round106.rec(lines, '"REPLYXx"')}, {Round106.rec(lines, '"PROMPTBx"'): 100})
            self.assertTrue(ordered(body, ["PROMPTAx", "REPLYAx", "PROMPTBx", "REPLYBx", "PROMPTCx", "FINALx"]), body)

    def queued_session(self):
        s = Session()
        self.send(s, "PROMPT0x", None, False)
        call = s.call("t0", "Bash", {"command": "CMD0x"})
        res = s.result("t0", "OUT0x")
        self.queued(s, "QUEUED0x")
        s.copy("assistant", call)
        s.copy("user", [res, self.T("<system-reminder>\nThe user sent a new message while you were working:\nQUEUED0x\n\nThis is how Claude Code surfaces a message sent mid-turn.\n</system-reminder>")])
        r = s.reply("REPLY0x")
        self.send(s, "PROMPT1x", r, False)
        s.reply("FINALREPLYx")
        return s

    def test_queued_prompt_cut_in_its_first_characters(self):
        s = self.queued_session()
        lines = s.jsonl()
        k = next(i for i, x in enumerate(lines) if "queued_command" in x)
        body = self.damaged(s, "queued-cut", cut={k: lines[k].index('"prompt":"') + 11})
        self.assertTrue(ordered(body, ["OUT0x", "QUEUED0x", "REPLY0x", "PROMPT1x"]), body)

    def test_lost_result_before_a_queued_prompt(self):
        s = self.queued_session()
        lines = s.jsonl()
        k = next(i for i, x in enumerate(lines) if '"tool_result"' in x and "api-request" not in x)
        body = self.damaged(s, "queued-result", {k})
        self.assertTrue(ordered(body, ["CMD0x", "OUT0x", "QUEUED0x", "REPLY0x"]), body)

    def test_reply_of_two_texts_in_a_prompt_first_file(self):
        for which in ('"REPLY0x"', '"content":"PROMPT1x"'):
            s = Session()
            self.send(s, "PROMPT0x", None, True)
            a, b = s.reply("REPLYA0x"), s.reply("REPLY0x")
            s.lines[-1]["message"]["id"] = s.lines[-2]["message"]["id"] = "msg_two"
            self.send(s, "PROMPT1x", a + b, True)
            r = s.reply("REPLY1x")
            self.send(s, "PROMPT2x", r, True)
            s.reply("FINALx")
            lines = s.jsonl()
            body = self.damaged(s, f"two-texts-{len(which)}", {Round106.rec(lines, which)})
            self.assertTrue(ordered(body, ["PROMPT0x", "REPLYA0x", "REPLY0x", "PROMPT1x", "REPLY1x", "PROMPT2x"]), body)

    def test_lost_reply_whose_interruption_survives(self):
        self.check(["intr", "plain", "thintr", "intr"], True, {13: None, 17: None, 18: 284})

    def test_repeated_reply_cut_beside_its_copy(self):
        # (a rejected call, its interruption merged with a prompt said twice,
        # the same reply after each: both replies and the last prompt cut)
        s = Session()
        s._rec("user", {"role": "user", "content": "PA deploy"}, promptId="p")
        s.copy("user", [self.T("PA deploy")])
        call = s.call("t1", "Bash", {"command": "make deploy"})
        res = s.result("t1", "The user doesn't want to proceed with this tool use. The tool use was rejected.", err=True)
        s.interrupt()
        s._rec("user", {"role": "user", "content": "continue please"})
        s.copy("assistant", call)
        s.copy("user", [res, self.INTR, self.T("continue please")])
        r = s.reply("RSAME ok")
        s._rec("user", {"role": "user", "content": "continue please"}, promptId="p")
        s.copy("assistant", r)
        s.copy("user", [layouts.T("continue please")])
        s.reply("RSAME ok")
        s._rec("user", {"role": "user", "content": "PZ final"}, promptId="p")
        s.copy("assistant", r)
        s.copy("user", [layouts.T("PZ final")])
        s.reply("RZ end")
        lines = s.jsonl()
        cut = {i: (lines[i].index('"message"') + lines[i].index('"uuid"')) // 2 for i in (8, 12, 13)}
        body = self.damaged(s, "repeat-cut", cut=cut)
        self.assertTrue(ordered(body, ["make deploy", "continue please", "RSAME ok", "continue please", "RSAME ok", "PZ final", "RZ end"]), body)

    def test_same_export_on_every_run(self):
        # (a reply of two texts, one record lost: read the same whatever
        # order Python's sets take on that run)
        s = Session()
        self.send(s, "PROMPT0x", None, True)
        a, b = s.reply("REPLYA0x"), s.reply("REPLY0x")
        s.lines[-1]["message"]["id"] = s.lines[-2]["message"]["id"] = "msg_two"
        self.send(s, "PROMPT1x", a + b, True)
        r = s.reply("REPLY1x")
        self.send(s, "PROMPT2x", r, True)
        s.reply("FINALx")
        lines = s.jsonl()
        path = s.write(self.dir / "every-run", [x for i, x in enumerate(lines) if i != Round106.rec(lines, '"REPLY0x"')])
        outs = set()
        for seed in range(8):
            env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(self.home), "PYTHONHASHSEED": str(seed)}
            run = subprocess.run([sys.executable, "-B", str(session.TOOL), str(path), "-o", "-", "--tools", "full"], capture_output=True, text=True, env=env, timeout=300)
            outs.add(re.sub(r"⟦\w+⟧|^exported: .*$", "", run.stdout, flags=re.M))  # (the time of export can turn a minute between runs)
        self.assertEqual(len(outs), 1)
        self.assertTrue(ordered(outs.pop(), ["REPLYA0x", "REPLY0x", "PROMPT1x"]))


class Round108(Base):
    """Layouts of turn kinds (layouts.py) the round-108 review damaged by line:
    None loses a line, a number cuts it there (from its end if negative)."""

    body_of = Round105.body_of

    def export_of(self, kinds, pf, damage, *args):
        s, want = layouts.build(kinds, pf)
        lines = s.jsonl()
        out = [x if damage.get(i) is None else x[: damage[i]] for i, x in enumerate(lines) if not (i in damage and damage[i] is None)]
        name = f"{'-'.join(kinds) or 'one'}-{'pf' if pf else 'rf'}-{'-'.join(f'{i}{c or ''}' for i, c in sorted(damage.items()))}"
        out_text, err, code = self.run_tool(s.write(self.dir / name, out), "--tools", "full", "--thinking", *args)
        self.assertEqual(code, 0, (name, err))
        return out_text[out_text.find("## Turn 1 "):], want, name

    def check(self, kinds, pf, damage, extra=()):
        body, want, name = self.export_of(kinds, pf, damage)
        want = [*want, *extra]
        self.assertTrue(ordered(body, want), (name, [(w, body.find(w)) for w in want]))
        self.assertNotIn("hold nothing more", body, name)
        return body

    def test_thinking_from_a_cut_copy_or_record(self):
        self.check(["plain", "thintr"], True, {6: None, 11: -3})
        self.check(["think"], True, {2: 230, 6: None})

    def test_call_from_a_cut_record(self):
        self.check(["queued"], False, {2: 248, 5: None})

    def test_text_cut_before_its_closing_brace(self):
        self.check(["plain", "plain"], True, {3: None, 4: 171})
        self.check(["plain", "plain"], True, {6: None, 9: -4})

    def test_reply_of_two_texts_its_copy_cut_after_the_first(self):
        self.check(["plain", "multi"], True, {6: None, 10: -30})
        self.check(["multi", "multi"], False, {7: None, 10: 171})
        for cut in (171, 200):
            self.check(["multi", "multi"], True, {7: None, 11: cut})

    def test_last_prompt_from_its_only_copy(self):
        self.check(["plain"], True, {1: None, 3: None, 5: None})
        self.check(["plain"], False, {1: None, 3: None, 4: None})
        self.check(["plain"], False, {1: 154, 3: 65, 4: 36})

    def test_repeated_prompt_its_first_copy_lost(self):
        for pf in (True, False):
            body = self.check(["again", "again"], pf, {1: None, 3: None})
            self.assertEqual(body.count("go on please"), 2, body)
        self.check(["again", "again"], True, {1: 24, 3: None})

    def test_compaction_at_the_start(self):
        body = self.check(["compact"], True, {0: None})
        self.assertTrue(ordered(body, ["SUMMARY0x", "PRM1x"]), body)
        self.check(["compact"], True, {2: 197, 3: None})
        self.check(["reject", "compact"], True, {1: None, 8: 42, 9: None})

    def test_cut_first_prompt_its_copy_whole(self):
        body, _, name = self.export_of([], True, {0: 171, 2: None})
        self.assertIn("PRM0x ask about step 0", body, name)

    def test_result_before_a_queued_prompt(self):
        for pf in (True, False):
            for damage in ({3: None, 4: 40}, {3: 45, 4: 40}, {3: 133, 4: None}):
                self.check(["queued", "reject"], pf, damage)

    def test_later_prompt_not_put_at_an_earlier_gap(self):
        for pf in (True, False):
            self.check(["reject", "plain", "intr"], pf, {4: None, 10: None, 14: 146})
        self.check(["toolintr", "plain", "intr"], True, {4: None, 10: None, 14: 146})
        self.check(["intr", "thintr"], True, {4: 99, 10: 1, 12: 118})

    def test_turn_of_only_notes(self):
        body, _, name = self.export_of(["plain"], True, {3: None, 5: None})
        self.assertIn("· Note from this export ⟦", body, name)
        self.assertNotIn("System notification ⟦", body, name)

    def test_rewind_branch_point_casts_no_vote(self):
        self.check(["par", "plain", "rewind", "thintr"], True, {17: None, 11: None, 0: None})

    def test_file_of_cut_records_only(self):
        body, _, name = self.export_of([], True, {0: 32, 1: 65, 2: 102})
        self.assertIn("could not be read", body, name)
        body, _, name = self.export_of([], True, {0: 142, 2: None})
        self.assertIn("PRM0x ask about step 0", body, name)

    def test_readable_part_of_cut_thinking(self):
        s, _ = layouts.build(["think"], True)
        lines = s.jsonl()
        cut = lines[2].index("THK0t pondering") + len("THK0t pond")
        body = self.body_of(s, "cut-thinking-part", [x[:cut] if i == 2 else x for i, x in enumerate(lines) if i != 6], "--thinking")
        self.assertIn("THK0t pond…", body)
        self.assertIn("The rest of Claude's thinking here", body)

    def test_reply_said_again_both_records_lost(self):
        # (prompt first; `continue please` said twice, the same reply after
        # each: the first one's copy, the reply's record and the prompt said
        # again lost; the reply's copy comes back before that prompt)
        s = Session()
        s.prompt("PA start the work")
        call = s.call("t1", "Bash", {"command": "ls /w/one"})
        res = s.result("t1", "OUT_one")
        s.copy("assistant", call)
        s.copy("user", [res])
        r = s.reply("RA done one")
        s.prompt("continue please")
        s.copy("assistant", r)
        call = s.call("t2", "Bash", {"command": "ls /w/two"}, "TXT_two")
        res = s.result("t2", "OUT_two")
        s.copy("assistant", call)
        s.copy("user", [res])
        r = s.reply("RSAME ok")
        s.prompt("continue please")
        s.copy("assistant", r)
        r = s.reply("RSAME ok")
        s.prompt("PZ final")
        s.copy("assistant", r)
        s.reply("RZ end")
        lines = s.jsonl()
        same = next(i for i, x in enumerate(lines) if '"text":"RSAME ok"' in x and "api-request" not in x)
        typed = [i for i, x in enumerate(lines) if '"content":"continue please"' in x]
        first_copy = next(i for i, x in enumerate(lines) if "api-request" in x and "continue please" in x)
        body = self.body_of(s, "said-again", [x for i, x in enumerate(lines) if i not in {first_copy, same, typed[1]}])
        self.assertTrue(ordered(body, ["RA done one", "continue please", "OUT_two", "RSAME ok", "continue please", "RSAME ok", "PZ final"]), body)

    def test_interruption_after_a_cut_reply_bounds_its_gap(self):
        # (the turn's own interruption, right after the gap: the far edge)
        body = self.check(["thintr", "think", "think"], False, {2: 58, 5: None, 6: 178})
        self.assertTrue(ordered(body, ["RPL0u half said", "PRM1x"]), body)

    def cut_in(self, line, text, keep):
        """The line cut off `keep` characters into `text`."""
        return line[: line.index(text) + keep]

    def test_reply_read_only_from_its_cut_copy(self):
        s, _ = layouts.build(["plain", "plain"], True)
        lines = s.jsonl()
        out = [self.cut_in(x, "RPL1a plain", 9) if i == 9 else x for i, x in enumerate(lines) if i != 6]
        body = self.body_of(s, "cut-copy-reply", out)
        self.assertTrue(ordered(body, ["PRM1x ask about step 1", "RPL1a pla…", "only the start of what was said", "PRM2x"]), body)

    def test_prompt_read_only_from_its_cut_copy(self):
        s, _ = layouts.build(["plain", "plain"], True)
        lines = s.jsonl()
        out = [self.cut_in(x, "PRM1x ask", 12) if i == 4 else x for i, x in enumerate(lines) if i != 3]
        body = self.body_of(s, "cut-copy-prompt", out)
        self.assertTrue(ordered(body, ["RPL0a plain answer", "PRM1x ask ab…", "only the start of what was said", "RPL1a plain answer"]), body)

    def test_result_read_only_from_its_cut_copy(self):
        s, _ = layouts.build(["tool", "plain"], True)
        lines = s.jsonl()
        out = [x[:28] if i == 4 else self.cut_in(x, "OUT0c result", 8) if i == 6 else x for i, x in enumerate(lines)]
        body = self.body_of(s, "cut-copy-result", out, "--tools", "full")
        self.assertTrue(ordered(body, ["CMD0c", "was cut off too: what can be read of it follows", "OUT0c re…", "RPL0c done"]), body)

    def test_cut_copy_of_a_text_the_file_holds_is_not_shown(self):
        s, _ = layouts.build(["plain", "plain"], True)
        lines = s.jsonl()
        body = self.body_of(s, "cut-copy-held", [self.cut_in(x, "RPL0a plain", 8) if i == 5 else x for i, x in enumerate(lines)])
        self.assertNotIn("RPL0a pl…", body)
        self.assertNotIn("only the start of what was said", body)


class Round109(Base):
    """Round 109's findings."""

    body_of = Round105.body_of

    def plain_body(self, name, lines, s):
        out, err, code = self.run_tool(s.write(self.dir / name, lines))
        self.assertEqual(code, 0, (name, err))
        return out[out.find("## Turn 1 "):]

    def test_standard_output_onto_the_transcript(self):
        s, _ = layouts.build(["plain"], True)
        path = s.write(self.dir / "t")
        before = path.read_bytes()
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(self.home)}
        os.makedirs(self.home, exist_ok=True)
        for mode in ("r+b", "ab"):
            with open(path, mode) as fh:
                r = subprocess.run([sys.executable, "-B", str(session.TOOL), str(path), "-o", "-"], stdout=fh, stderr=subprocess.PIPE, text=True, env=env, timeout=300)
            self.assertNotEqual(r.returncode, 0, mode)
            self.assertIn("Refusing to overwrite the transcript", r.stderr, mode)
            self.assertEqual(path.read_bytes(), before, mode)

    def test_cut_copy_ending_after_an_escaped_backslash(self):
        for text, keep, shown in (("path C:\\dir\\ more text here", "path C:\\\\dir\\\\", "path C:\\dir\\…"),
                                  ("literal \\u1234 text more", "literal \\\\u12", "literal \\u12…")):
            s, _ = layouts.build(["plain", "plain"], True)
            lines = [x.replace("RPL1a plain answer", json.dumps(text)[1:-1]) for x in s.jsonl()]
            out = [x[: x.index(keep) + len(keep)] if i == 9 else x for i, x in enumerate(lines) if i != 6]
            body = self.plain_body("bs", out, s)
            self.assertIn(shown, body, body)
            self.assertNotIn("hold nothing more here", body)

    def test_file_whose_records_are_all_cut_before_their_message(self):
        s, _ = layouts.build([], True)
        lines = s.jsonl()
        body = self.plain_body("one", [lines[0][:50], lines[1]], s)
        self.assertIn("PRM0x ask about step 0", body)
        for pf in (True, False):
            s, _ = layouts.build(["plain", "plain"], pf)
            body = self.plain_body(f"all-{pf}", [x if "api-request" in x else x[:50] for x in s.jsonl()], s)
            self.assertTrue(ordered(body, ["PRM0x", "RPL0a", "PRM1x", "RPL1a", "PRM2x"]), (pf, body))

    def test_compaction_boundary_and_copies_only(self):
        s, _ = layouts.build(["compact", "plain"], True)
        lines = s.jsonl()
        keep = [x for x in lines if "compact_boundary" in x or "api-request" in x]
        out, err, code = self.run_tool(s.write(self.dir / "cmp", keep))
        self.assertEqual(code, 0, err)

    def test_cut_list_result_copy(self):
        s, _ = layouts.build(["tool", "plain"], True)
        lines = s.jsonl()
        lines[6] = lines[6].replace('"content":"OUT0c result"', '"content":[{"type":"text","text":"OUT0c result"}]')
        out = [x[:28] if i == 4 else x[: x.index("OUT0c result") + 8] if i == 6 else x for i, x in enumerate(lines)]
        body = self.body_of(s, "cut-list-result", out)
        self.assertTrue(ordered(body, ["CMD0c", "was cut off too", "OUT0c re…"]), body)

    def test_cut_text_note_follows_its_message(self):
        s, _ = layouts.build(["plain", "plain"], True)
        lines = s.jsonl()
        out = [x[: x.index("RPL1a plain") + 9] if i == 9 else x for i, x in enumerate(lines) if i != 6]
        body = self.plain_body("note", out, s)
        at = body.index("RPL1a pla…")
        note = body.index("is only the start of what was said")
        self.assertLess(at, note)
        self.assertNotIn("## Turn", body[at:note])

    def test_cut_secret_in_a_copy_masked(self):
        s, _ = layouts.build(["plain", "plain"], True)
        lines = [x.replace("RPL1a plain answer", "export AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY") for x in s.jsonl()]
        out = [x[: x.index("wJalrXUtnF") + 10] if i == 9 else x for i, x in enumerate(lines) if i != 6]
        body = self.plain_body("cut-secret", out, s)
        self.assertNotIn("wJalrXUtnF", body)
        self.assertIn("AWS_SECRET_ACCESS_KEY=[REDACTED", body)

    def damaged_body(self, kinds, pf, damage, name):
        """kinds' layout damaged: None loses a line, a number cuts it there,
        (text, n) cuts it n characters into text."""
        s, _ = layouts.build(kinds, pf)
        out = []
        for i, x in enumerate(s.jsonl()):
            d = damage.get(i, "keep")
            if d is None:
                continue
            if isinstance(d, tuple):
                x = x[: x.index(d[0]) + d[1]]
            elif d != "keep":
                x = x[:d]
            out.append(x)
        out_, err, code = self.run_tool(s.write(self.dir / name, out), "--tools", "full", "--thinking")
        self.assertEqual(code, 0, (name, err))
        return out_[out_.find("## Turn 1 "):]

    def assert_in_order(self, body, words):
        self.assertTrue(ordered(body, words), body)
        self.assertEqual([w for w in words if body.count(w) != 1], [], body)

    def test_cut_last_record_and_lost_reply(self):
        body = self.damaged_body(["plain"], True, {2: None, 3: None, 6: 10}, "f1")
        self.assert_in_order(body, ["PRM0x", "RPL0a", "PRM1x"])

    def test_reply_kept_after_its_prompt_beside_a_gap(self):
        for pf in (True, False):
            body = self.damaged_body(["intr", "plain"], pf, {3: None, 7: None, 8: None}, f"f2-{pf}")
            self.assert_in_order(body, ["PRM0x", "RPL0i", "PRM1x", "RPL1a", "PRM2x"])
        body = self.damaged_body(["plain", "plain"], True, {2: 170, 6: None, 7: None}, "f8")
        self.assert_in_order(body, ["PRM0x", "RPL0a", "PRM1x", "RPL1a", "PRM2x"])

    def test_summary_after_a_later_compaction_kept_there(self):
        body = self.damaged_body(["think", "rewind", "intr", "compact"], True, {3: None, 4: 111, 10: None}, "f3")
        self.assert_in_order(body, ["PRM2x", "RPL2i", "SUMMARY3x", "PRM4x", "RPL4z"])

    def test_cut_copy_of_a_turns_first_block(self):
        body = self.damaged_body(["thintr"], True, {2: None, 7: ("THK0u musing", 40)}, "f4a")
        self.assert_in_order(body, ["PRM0x", "THK0u musing", "RPL0u", "PRM1x"])
        body = self.damaged_body(["reject"], True, {2: None, 8: ("TXT0r deleting", 30)}, "f4b")
        self.assert_in_order(body, ["PRM0x", "TXT0r deleting", "CMD0r", "PRM1x"])
        body = self.damaged_body(["toolintr"], True, {2: None, 8: ("TXT0k waiting", 11)}, "f4c")
        self.assert_in_order(body, ["PRM0x", "TXT0k waiti…", "CMD0k", "PRM1x"])

    def test_cut_copy_whose_start_another_message_shares(self):
        s = Session()
        s.prompt("PRM0x first question")
        r = s.reply("Let me check the code paths first.")
        s.prompt("PRM1x second question")
        s.copy("assistant", r)
        r = s.reply("Let me check the config instead.")
        s.prompt("PRM2x third question")
        s.copy("assistant", r)
        s.reply("RPL2z the end")
        lines = s.jsonl()
        lost = next(i for i, x in enumerate(lines) if "config instead" in x and "api-request" not in x)
        cut = next(i for i, x in enumerate(lines) if "config instead" in x and "api-request" in x)
        out = [x[: x.index("Let me check the c") + 18] if i == cut else x for i, x in enumerate(lines) if i != lost]
        body = self.plain_body("f5", out, s)
        self.assert_in_order(body, ["PRM1x", "Let me check the c…", "PRM2x"])

    def test_cut_thinking_record_shown_whole_from_its_copy_once(self):
        body = self.damaged_body(["thintr"], False, {0: None, 2: 211}, "f7")
        self.assertEqual(body.count("THK0u mu"), 1, body)

    def test_reply_after_a_rewind_whose_abandoned_prompt_is_lost(self):
        body = self.damaged_body(["plain", "multi", "rewind", "plain"], True, {3: None, 10: None}, "f9")
        self.assert_in_order(body, ["PRM0x", "RPL0a", "PRM3x", "RPL3a", "PRM4x"])


class Round110(Base):
    """Round 110's findings."""

    body_of = Round105.body_of
    plain_body = Round109.plain_body

    def family(self):
        s, _ = layouts.build(["plain"], True)
        path = s.write(self.dir / "fam")
        sub = path.with_suffix("") / "subagents" / "agent-a1.jsonl"
        sub.parent.mkdir(parents=True)
        sub.write_text("".join(x.replace('"isSidechain":false', '"isSidechain":true') + "\n" for x in s.jsonl()))
        link = self.dir / "link.jsonl"
        link.symlink_to(path)
        return path, sub, link

    def export_into(self, target, stdout=None, stderr=None, *args):
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(self.home)}
        os.makedirs(self.home, exist_ok=True)
        with open(stdout or os.devnull, "ab") as out, open(stderr or os.devnull, "ab") as err:
            return subprocess.run([sys.executable, "-B", str(session.TOOL), str(target), *args], stdout=out, stderr=err, stdin=subprocess.DEVNULL, env=env, timeout=300).returncode

    def test_standard_output_onto_any_file_of_the_session(self):
        path, sub, link = self.family()
        before = {p: p.read_bytes() for p in (path, sub)}
        self.assertNotEqual(self.export_into(link, sub, None, "-o", "-"), 0)  # (a link to the transcript)
        self.assertNotEqual(self.export_into(sub, path, None, "-o", "-"), 0)  # (a subagent's parent)
        other = self.dir / "other.jsonl"
        other.write_text("")
        self.assertNotEqual(self.export_into(path, other, None, "-o", "-"), 0)  # (any .jsonl)
        self.assertEqual(other.read_text(), "")
        self.assertNotEqual(self.export_into(path, None, sub, "-o", "/dev/stderr"), 0)  # (errors onto it)
        for p, b in before.items():
            self.assertEqual(p.read_bytes(), b, p)

    def test_subagents_found_through_a_link(self):
        path, sub, link = self.family()
        out, err, code = self.run_tool(link, "--subagents")
        self.assertEqual(code, 0, err)
        mine, _, _ = self.run_tool(path, "--subagents")
        self.assertEqual(out.count("RPL0a"), mine.count("RPL0a"))
        self.assertGreater(mine.count("RPL0a"), 1)

    def cut_result(self, content, keep, drop_record=True, cut_record=False):
        s, _ = layouts.build(["tool", "plain"], True)
        lines = s.jsonl()
        for i in (4, 6):
            d = json.loads(lines[i])
            blocks = d["message"]["content"] if i == 4 else d["message"]["content"]
            blocks[0] = content(blocks[0])
            lines[i] = json.dumps(d, separators=(",", ":"))
        cut = lambda x: x[: x.index(keep) + len(keep)]
        out = [cut(x) if i == 6 or (cut_record and i == 4) else x for i, x in enumerate(lines) if not (drop_record and i == 4)]
        return self.body_of(s, "cut-result", out)

    def test_cut_result_copy_of_several_blocks(self):
        two = lambda b: {**b, "content": [{"type": "text", "text": "OUT0c FIRSTBLOCK complete"}, {"type": "text", "text": "SECONDBLOCK lots of data ZZTAIL"}]}
        for record in ("lost", "cut"):
            body = self.cut_result(two, "ZZTA", record == "lost", record == "cut")
            self.assertTrue(ordered(body, ["CMD0c", "OUT0c FIRSTBLOCK complete\n", "SECONDBLOCK lots of data ZZTA…"]), (record, body))
            self.assertEqual(body.count("SECONDBLOCK"), 1, (record, body))

    def test_cut_result_copy_with_keys_in_another_order(self):
        forms = {
            "id-first": lambda b: {"tool_use_id": b["tool_use_id"], "type": "tool_result", "content": "OUT0c result ZZTAIL"},
            "error-first": lambda b: {"type": "tool_result", "tool_use_id": b["tool_use_id"], "is_error": True, "content": "OUT0c result ZZTAIL"},
            "text-key-first": lambda b: {**b, "content": [{"text": "OUT0c result ZZTAIL", "type": "text"}]},
            "image-first": lambda b: {**b, "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}, {"type": "text", "text": "OUT0c result ZZTAIL"}]},
        }
        for name, form in forms.items():
            body = self.cut_result(form, "ZZTA")
            self.assertIn("OUT0c result ZZTA…", body, (name, body))



    damaged_body = Round109.damaged_body

    def assert_rebuilt(self, kinds, pf, damage, name, gone=()):
        """Every text the layout expects in its place, but those no line holds."""
        _, want = layouts.build(kinds, pf)
        body = self.damaged_body(kinds, pf, damage, name)
        self.assertTrue(ordered(body, [w for w in want if w not in gone]), (name, body))

    def test_reply_not_moved_before_a_result_copied_with_the_next_prompt(self):
        for kinds in (["toolintr", "plain"], ["toolintr", "again", "plain"]):
            self.assert_rebuilt(kinds, True, {4: None, 9: None, 10: None}, "a1")

    def test_cut_reply_before_a_compaction_not_taken_as_a_later_ones(self):
        self.assert_rebuilt(["plain", "compact", "plain", "plain"], True, {2: 111, 8: 14, 10: None}, "a2", gone=("RPL0a plain answer",))

    def test_file_of_prompt_copies_only(self):
        self.assert_rebuilt([], True, {0: None, 2: None}, "a3", gone=("RPL0z the end",))

    def test_cut_text_record_of_a_call_filled_from_the_calls_copy(self):
        self.assert_rebuilt(["multi", "rewind", "rewind", "reject"], False, {0: 56, 5: 67, 6: 96, 7: 46}, "a4")

    def test_first_prompt_lost_its_reply_cut_then_a_compaction(self):
        self.assert_rebuilt(["plain", "compact", "plain"], False, {0: None, 2: 32}, "a5", gone=("RPL0a plain answer",))

    def test_interrupted_thinking_reply_and_a_prompt_copy_cut_in_its_prompt(self):
        self.assert_rebuilt(["thintr", "image", "image", "intr"], True, {3: 46, 6: 213}, "a6")

    def test_result_cut_inside_its_call_id_kept_in_place(self):
        self.assert_rebuilt(["queued", "intr"], False, {3: 148, 13: None, 16: None}, "a7", gone=("RPL2z the end",))

    def test_cut_result_and_a_queued_prompt_cut_in_its_prompt(self):
        self.assert_rebuilt(["queued"], True, {3: 151, 4: 126}, "a8")

    def test_first_turn_lost_before_a_compaction_and_the_prompt_after_it_cut(self):
        self.assert_rebuilt(["plain", "compact"], False, {0: None, 2: None, 6: 125}, "a9", gone=("RPL0a plain answer",))


class Round111(Base):
    """Round 111's findings."""

    body_of = Round105.body_of
    export_into = Round110.export_into
    damaged_body = Round110.damaged_body
    assert_rebuilt = Round110.assert_rebuilt

    @staticmethod
    def cut(lines, damage):
        out = []
        for i, x in enumerate(lines):
            d = damage.get(i, "keep")
            if d is None:
                continue
            if isinstance(d, tuple):
                x = x[: x.index(d[0]) + d[1]]
            elif d != "keep":
                x = x[:d]
            out.append(x)
        return out

    def subagent_body(self, kinds, pf, damage, name):
        """kinds' layout as a subagent's transcript, damaged, under a whole session."""
        s, want = layouts.build(kinds, pf)
        for r in s.lines:
            if r.get("type") != "api-request-blob":
                r["isSidechain"], r["agentId"] = True, "a1"
        m = Session(sid="22222222-2222-4222-8222-222222222222")
        m.prompt("MAINPROMPT research X")
        call = m.call("tk", "Task", {"description": "look up X", "prompt": "Find X", "subagent_type": "general-purpose"})
        res = m.result("tk", "X is 42", toolUseResult={"agentId": "a1", "status": "completed"})
        m.copy("assistant", call)
        m.copy("user", [res])
        m.reply("MAINREPLY found")
        path = m.write(self.dir / name)
        sub = path.with_suffix("") / "subagents" / "agent-a1.jsonl"
        sub.parent.mkdir(parents=True)
        sub.write_text("".join(x + "\n" for x in self.cut(s.jsonl(), damage)))
        out, err, code = self.run_tool(path, "--tools", "full", "--thinking", "--subagents")
        self.assertEqual(code, 0, (name, err))
        body = out[out.find("MAINREPLY found"):]
        return body[body.find("Subagent turn 1"):], want

    def test_rewound_branch_keeps_its_intact_turns(self):
        self.assert_rebuilt(["intr", "plain", "plain", "plain", "rewind"], True, {2: None, 7: (',"type":"assistant"', 0), 8: None}, "b1")

    def test_prompt_lost_with_its_reply_after_an_interruption(self):
        self.assert_rebuilt(["intr", "again", "again"], False, {3: None, 7: None, 8: None}, "b2")
        self.assert_rebuilt(["intr", "plain"], True, {2: None, 7: None, 8: None}, "b3")
        self.assert_rebuilt(["compact", "plain", "plain"], True, {1: None, 5: None, 6: None}, "b3b")

    def test_rewind_with_its_first_prompt_cut(self):
        self.assert_rebuilt(["rewind"], True, {0: ("ask about", 0), 2: None}, "b4", gone=("RPL1z the end",))

    def test_reply_of_two_parts_one_recorded_before_the_prompts_copy(self):
        self.assert_rebuilt(["multi", "toolintr"], True, {2: None, 4: None, 7: None, 8: None}, "b5")

    def test_calls_made_at_once_one_cut_at_its_uuid(self):
        s, _ = layouts.build(["par"], True)
        lines = self.cut(s.jsonl(), {3: ('"uuid":"', 8), 4: 93, 6: 113})
        out, err, code = self.run_tool(s.write(self.dir / "b6", lines), "--tools", "full")
        self.assertEqual(code, 0, err)
        self.assertIn("/f/B0p", out)
        self.assertIn("OUTB0p second", out)
        self.assertTrue(ordered(out, ["OUTA0p first", "OUTB0p second", "RPL0p both"]), out)

    def test_cut_result_of_calls_made_at_once_before_a_compaction(self):
        self.assert_rebuilt(["par", "compact"], True, {5: 24, 11: None, 13: 38, 15: None}, "b7", gone=("RPL2z the end",))

    def test_subagent_reply_cut_after_an_interruption(self):
        body, want = self.subagent_body(["plain", "intr", "plain"], True, {6: None, 7: 250}, "b8")
        self.assertTrue(ordered(body, want), body)

    def test_subagent_interruption_headed_as_the_human(self):
        body, _ = self.subagent_body(["plain", "intr", "plain"], True, {}, "b8h")
        at = body.find("[Request interrupted by user]")
        self.assertGreater(at, 0, body)
        self.assertIn("User (the human)", body[body.rfind("### Subagent turn", 0, at):at])

    def test_queued_prompt_whose_record_was_cut(self):
        self.assert_rebuilt(["queued"], True, {3: None, 4: 125}, "b9")

    def test_subagent_first_prompt_cut_before_a_compaction(self):
        body, want = self.subagent_body(["image", "compact"], False, {0: 60, 2: None}, "b10")
        self.assertTrue(ordered(body, [w for w in want if w != "RPL0a plain answer"]), body)

    def test_end_lost_after_every_record_but_the_first(self):
        self.assert_rebuilt(["plain"], False, {1: None, 3: None, 4: None, 6: None}, "b11", gone=("RPL1z the end",))

    def test_prompts_cut_in_their_copies(self):
        self.assert_rebuilt(["image"], True, {0: 25, 1: 129, 2: 36, 3: None}, "b12", gone=("PRM0x ask about step 0",))
        self.assert_rebuilt(["plain"], True, {0: 270, 1: 37, 2: 122, 3: None, 4: 166}, "b12b", gone=("PRM1x ask about step 1",))
        self.assertIn("PRM1x ask about st…", self.damaged_body(["plain"], True, {0: 270, 1: 37, 2: 122, 3: None, 4: 166}, "b12b2"))
        self.assert_rebuilt(["again"], False, {0: 51, 2: None, 3: None, 5: 70}, "b12c", gone=("PRM1x ask about step 1",))

    def test_compaction_then_a_tool_turn_lost(self):
        self.assert_rebuilt(["compact", "tool"], True, {1: None, 4: None, 5: None}, "b13")

    def test_result_whose_call_could_not_be_read(self):
        body = self.damaged_body(["tool"], True, {3: 46, 4: 138, 5: 178}, "b14")
        self.assertIn("OUT0c result", body)
        self.assertIn("the tool call this result answers could not be read", body)
        self.assert_rebuilt(["tool"], True, {3: 46, 4: 138, 5: 178}, "b14b", gone=("CMD0c",))

    def test_reply_copied_late_after_a_summary_and_a_prompt_of_no_copy(self):
        self.assert_rebuilt(["compact", "plain", "plain"], True, {4: None, 5: None}, "b15")

    def test_first_prompts_own_cut_record_is_no_message_before_it(self):
        self.assert_rebuilt(["plain", "plain", "plain"], True, {0: ('"content":"PRM0x', 13), 2: ('"content":[', 6), 4: None}, "b16")

    def test_summary_rebuilt_at_the_start_said_not_to_be_the_users(self):
        sid = "33333333-3333-4333-8333-333333333333"
        lines = [
            json.dumps({"parentUuid": None, "logicalParentUuid": "x", "isSidechain": False, "type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
                        "uuid": "00000000-0000-4000-8000-000000000901", "timestamp": "2026-01-01T00:00:01.000Z", "sessionId": sid, "cwd": "/w/p"}),
            json.dumps({"type": "api-request-blob", "sessionId": sid, "hash": "h", "message": {"role": "user", "content": [
                {"type": "text", "text": "This session is being continued from a previous conversation that ran out of context. SUMTEXT body."}]}}),
        ]
        path = self.dir / "sum" / f"{sid}.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("\n".join(lines) + "\n")
        out, err, code = self.run_tool(path)
        self.assertEqual(code, 0, err)
        self.assertIn("SUMTEXT body.", out)
        self.assertIn("not the user's words", out)

    def nested(self):
        s, _ = layouts.build(["plain"], True)
        path = s.write(self.dir / "nest")
        folder = path.with_suffix("")
        sub = folder / "subagents" / "wf1" / "agent-b2.jsonl"
        sub.parent.mkdir(parents=True)
        sub.write_text("".join(x.replace('"isSidechain":false', '"isSidechain":true') + "\n" for x in s.jsonl()))
        saved = folder / "tool-results" / "toolu_1.txt"
        saved.parent.mkdir()
        saved.write_text("saved output\n")
        return path, sub, saved

    def test_output_onto_a_file_of_the_session_refused(self):
        path, sub, saved = self.nested()
        link = self.dir / "hard.md"
        os.link(path, link)
        before = {p: p.read_bytes() for p in (path, sub, saved)}
        self.assertNotEqual(self.export_into(sub, link, None, "-o", "-"), 0)  # (a nested subagent's session, hard-linked)
        self.assertNotEqual(self.export_into(sub, None, link, "-o", str(self.dir / "n.md")), 0)
        self.assertNotEqual(self.export_into(path, saved, None, "-o", "-"), 0)  # (a saved tool output)
        self.assertNotEqual(self.export_into(path, None, saved, "-o", str(self.dir / "n2.md")), 0)
        for p, b in before.items():
            self.assertEqual(p.read_bytes(), b, p)
        plain = self.dir / "plain.md"
        self.assertEqual(self.export_into(path, plain, self.dir / "err.txt", "-o", "-"), 0)  # (an ordinary file still works)
        self.assertIn("PRM0x", plain.read_text())

    def test_nested_subagent_reads_its_sessions_saved_outputs(self):
        s = Session()
        s.prompt("PRM1 run it")
        s.call("toolu_P", "Bash", {"command": "big"}, "TXT1 running")
        path = s.write(self.dir / "saved")
        folder = path.with_suffix("")
        (folder / "tool-results").mkdir(parents=True)
        (folder / "tool-results" / "toolu_P.txt").write_text("FULLSAVED_OUTPUT_LINE\n")
        s.result("toolu_P", f"<persisted-output>\nOutput too large. Full output saved to: {folder / 'tool-results' / 'toolu_P.txt'}\n\nPreview (first 2KB):\nPREVIEWONLY\n</persisted-output>")
        s.reply("RPL1 done")
        sub = folder / "subagents" / "wf1" / "agent-b2.jsonl"
        sub.parent.mkdir(parents=True)
        sub.write_text("".join(x + "\n" for x in s.jsonl()))
        out, err, code = self.run_tool(sub, "--tools", "full")
        self.assertEqual(code, 0, err)
        self.assertIn("FULLSAVED_OUTPUT_LINE", out)

    def test_cut_result_copy_with_its_type_after_its_content(self):
        text = "RESULTSTART " + " ".join(f"w{i}" for i in range(300))
        for order in (("content", "type", "tool_use_id"), ("tool_use_id", "content", "type"), ("content", "tool_use_id", "type"), ("type", "content", "tool_use_id")):
            for listy in (False, True):
                s = Session()
                s.prompt("PRM1 run it")
                s.call("toolu_A", "Bash", {"command": "echo hi"}, "TXT1 running")
                blk = {"type": "tool_result", "tool_use_id": "toolu_A", "content": [{"type": "text", "text": text}] if listy else text}
                s._rec("user", {"role": "user", "content": [blk]})
                rec = len(s.lines) - 1
                s.copy("assistant", [{"type": "text", "text": "TXT1 running"}, {"type": "tool_use", "id": "toolu_A", "name": "Bash", "input": {"command": "echo hi"}}])
                s.copy("user", [{k: blk[k] for k in order}])
                cut = len(s.lines) - 1
                s.reply("RPL1 done")
                s.prompt("PRM2 next")
                s.reply("RPL2 end")
                lines = s.jsonl()
                lines[cut] = lines[cut][: lines[cut].index("w150 ") + 4]
                del lines[rec]
                out, err, code = self.run_tool(s.write(self.dir / "ko", lines), "--tools", "full")
                self.assertEqual(code, 0, err)
                self.assertIn("w149 w150…", out, (order, listy))


class Round112(Base):
    """Round 112's findings."""

    def tool(self, *args, timeout=30):
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(self.home)}
        os.makedirs(self.home, exist_ok=True)
        r = subprocess.run([sys.executable, "-B", str(session.TOOL), *map(str, args)], capture_output=True, text=True, env=env, timeout=timeout)
        return r.stdout, r.stderr, r.returncode

    def test_blocks_of_kinds_unknown_to_the_tool_not_dropped(self):
        s = Session()
        s.prompt("PRM1 weather in paris")
        s.assistant(
            {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "QUERY_paris_weather"}},
            {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": [{"type": "web_search_result", "title": "TITLE_paris_forecast", "url": "https://weather.example/paris"}]},
            {"type": "text", "text": "RPL1 light rain", "citations": [{"type": "web_search_result_location", "title": "TITLE_cited", "url": "https://weather.example/c", "cited_text": "CITED_light_rain"}]},
            {"type": "future_block_kind", "data": "x"},
        )
        path = s.write(self.dir / "srv")
        out, err, code = self.run_tool(path, "--tools", "full")
        self.assertEqual(code, 0, err)
        for t in ("QUERY_paris_weather", "TITLE_paris_forecast", "RPL1 light rain", "CITED_light_rain", "future_block_kind"):
            self.assertIn(t, out)
        out, err, code = self.run_tool(path, "--tools", "none")
        self.assertNotIn("QUERY_paris_weather", out)
        self.assertIn("future_block_kind", out)  # (no tool: shown whatever --tools says)

    def test_links_of_the_wrong_type(self):
        for bad in (["x"], {"a": 1}, 3):
            s = Session()
            s.prompt("PRM1 hello")
            s.reply("RPL1 hi")
            lines = [json.loads(x) for x in s.jsonl()]
            lines[0]["parentUuid"] = bad
            lines[1]["logicalParentUuid"] = bad
            out, err, code = self.run_tool(s.write(self.dir / "bad", [json.dumps(x) for x in lines]))
            self.assertEqual(code, 0, err)
            self.assertIn("RPL1 hi", out)

    def test_pipes_named_as_transcripts_skipped(self):
        s = Session()
        s.prompt("PRM1 hello")
        s.reply("RPL1 hi")
        path = s.write(self.dir / "root")
        os.mkfifo(path.parent / "pipe.jsonl")
        (path.with_suffix("") / "subagents").mkdir(parents=True)
        os.mkfifo(path.with_suffix("") / "subagents" / "agent-x.jsonl")
        os.mkfifo(path.with_suffix("") / "subagents" / "agent-x.meta.json")
        root = self.dir / "root"
        out, err, code = self.tool("list", "--root", root)
        self.assertEqual(code, 0, err)
        self.assertIn("PRM1 hello", out)
        for args in (("latest", "--root", root, "-o", "-"), (path, "--root", root, "-o", "-"), (path, "--root", root, "--subagents", "-o", "-")):
            out, err, code = self.tool(*args)
            self.assertEqual(code, 0, err)
            self.assertIn("RPL1 hi", out)
        out, err, code = self.tool("pipe", "--root", root, "-o", "-")
        self.assertNotEqual(code, 0)

    def test_latest_passes_over_an_empty_file(self):
        s = Session()
        s.prompt("PRM1 hello")
        s.reply("RPL1 hi")
        path = s.write(self.dir / "root")
        empty = path.parent / "22222222-2222-4222-8222-222222222222.jsonl"
        empty.write_text("")
        os.utime(empty, (path.stat().st_mtime + 60, path.stat().st_mtime + 60))
        out, err, code = self.tool("latest", "--root", self.dir / "root", "-o", "-")
        self.assertEqual(code, 0, err)
        self.assertIn("RPL1 hi", out)

    def test_the_tools_own_marks_in_a_transcript_are_no_masks(self):
        s = Session()
        s.prompt("look at A\U000f4d53B and [REDACTED\U000f4d53\U000f4b21] and \U000f4e01 here")
        s.reply("RPL1 hi")
        out, err, code = self.run_tool(s.write(self.dir / "marks"))
        self.assertEqual(code, 0, err)
        self.assertNotIn("masked", err)
        self.assertIn("RPL1 hi", out)

    def built(self, kinds, pf, final_reply, damage, name, glue=(), extra=()):
        """kinds' layout damaged (None loses a line, a number cuts it there;
        a line in glue is written onto the next), exported alone in its folder."""
        s, want = layouts.build(kinds, pf, final_reply=final_reply)
        kept = []
        for i, x in enumerate(s.jsonl()):
            d = damage.get(i, "keep")
            if d is not None:
                kept.append((i, x if d == "keep" else x[:d]))
        lines = []
        for n, (i, x) in enumerate(kept):
            if i in glue:
                kept[n + 1] = (kept[n + 1][0], x + kept[n + 1][1])
            else:
                lines.append(x)
        out, err, code = self.run_tool(s.write(self.dir / name, lines), "--tools", "full", *extra)
        self.assertEqual(code, 0, err)
        return out[out.find("## Turn 1 "):], err, want

    def test_result_lost_with_the_end_lost_too(self):
        for kinds, damage, words in (
            (["tool", "intr"], {4: None, 13: None}, ["TXT0c running", "lost; its copy", "OUT0c result", "RPL0c done", "PRM1x", "[Request interrupted", "PRM2x"]),
            (["par", "intr"], {5: None, 15: None}, ["TXT0p reading", "lost; its copy", "OUTA0p first", "OUTB0p second", "RPL0p both", "PRM1x", "PRM2x"]),
        ):
            body, err, _ = self.built(kinds, True, False, damage, "c1" + kinds[0])
            self.assertTrue(ordered(body, words), body)
            self.assertIn("in 2 place(s)", err)

    def test_record_written_onto_a_cut_copy(self):
        s = Session()
        s.prompt("PRM1x ask")
        copy = len(s.lines) - 1
        s.reply("RPL1z the end")
        lines = s.jsonl()
        rec = lines[copy + 1]
        lines[copy] = lines[copy][:100] + rec[: rec.index('"uuid"') - 2]
        del lines[copy + 1]
        out, err, code = self.run_tool(s.write(self.dir / "glued", lines))
        self.assertEqual(code, 0, err)
        self.assertIn("RPL1z the end", out)

    def test_cut_first_prompt_after_losses_at_the_start(self):
        body, _, _ = self.built(["plain"], True, True, {0: None, 1: None, 2: None, 3: 200}, "c3")
        self.assertTrue(ordered(body, ["Records are missing", "RPL0a plain answer", "PRM1x ask about step 1", "RPL1z the end"]), body)

    def test_cut_copy_of_a_rejected_call_and_the_last_prompt_lost(self):
        body, _, _ = self.built(["reject"], True, False, {6: None, 8: 186}, "c4")
        self.assertTrue(ordered(body, ["TXT0r", "[Request interrupted", "Records are missing", "PRM1x ask about step 1"]), body)

    def test_prompt_typed_after_a_reply_whose_copy_was_lost(self):
        body, _, _ = self.built(["queued", "again"], True, True, {3: 28, 6: 306, 8: None, 10: None}, "c5", glue=(3,))
        self.assertTrue(ordered(body, ["QUEUED0q extra", "RPL0q done", "go on please", "RPL1a plain answer", "PRM2x"]), body)
        body, _, _ = self.built(["multi", "again"], False, True, {0: None, 3: None, 6: None, 7: None, 10: None, 11: None}, "c5b")
        self.assertTrue(ordered(body, ["PRM0x", "RPLA0m first part", "RPLB0m second part", "go on please", "RPL1a plain answer", "PRM2x"]), body)

    def test_cut_record_whose_whole_uuid_was_read_is_no_parent_of_another(self):
        body, _, _ = self.built(["intr", "plain"], True, True, {3: 224, 4: None, 5: None}, "c6")
        at, end = body.find("[Request interrupted"), body.find("RPL1a plain answer")
        self.assertIn("Records are missing", body[at:end])

    def test_first_copies_cut_and_lost_the_first_prompts_record_cut(self):
        body, _, _ = self.built(["image", "reject", "toolintr"], True, True, {0: None, 1: 126, 2: None, 3: 113}, "c7")
        self.assertTrue(ordered(body, ["RPL0a plain answer", "PRM1x ask about step 1", "TXT1r deleting"]), body)

    def test_copy_written_onto_a_copy_cut_before_anything_could_be_read(self):
        body, _, _ = self.built(["toolintr", "image"], False, False, {10: None, 11: 28}, "c8", glue=(11,))
        self.assertTrue(ordered(body, ["PRM1x ask about step 1", "RPL1a plain answer", "PRM2x ask about step 2"]), body)


class Round113(Base):
    """Round 113's findings."""

    def tools_session(self):
        s = Session()
        s.prompt("PROMPT0 please")
        s.call("toolu_1", "Bash", {"command": "ls"}, text="RUN0 now")
        s.result("toolu_1", "file-a")
        s.reply("DONE0 ok")
        s.prompt("PROMPT1 please")
        s.reply("DONE1 ok")
        s.prompt("FINAL prompt")
        s.reply("FINAL ok")
        return s

    def test_another_file_quoting_a_lost_records_uuid_is_no_earlier_session(self):
        s = self.tools_session()
        lines = s.jsonl()[1:]  # (the first prompt's record lost; its copy kept)
        path = s.write(self.dir / "q", lines)
        other = Session(sid="22222222-2222-4222-8222-222222222222")
        other.prompt("grep the transcript")
        other.call("toolu_9", "Bash", {"command": "grep uuid"})
        other.result("toolu_9", '{"uuid":"00000000-0000-4000-8000-000000000001","type":"user"}')
        other.reply("found it")
        for r in other.lines:  # (uuids of its own)
            for k in ("uuid", "parentUuid"):
                if isinstance(r.get(k), str):
                    r[k] = "9" + r[k][1:]
        other.write(self.dir / "q")
        out, err, code = self.run_tool(path)
        self.assertEqual(code, 0, err)
        self.assertTrue(ordered(out, ["PROMPT0 please", "RUN0 now"]), out)
        self.assertIn("lost whole", err)

    def test_a_fork_holding_the_lost_first_record_is_named(self):
        s = self.tools_session()
        path = s.write(self.dir / "f", s.jsonl()[1:])
        fork = Session(sid="22222222-2222-4222-8222-222222222222")
        fork.lines = [dict(r, sessionId=fork.sid) for r in s.lines]
        fork.write(self.dir / "f")
        out, err, code = self.run_tool(path)
        self.assertEqual(code, 0, err)
        self.assertIn("another session's file, 22222222-2222-4222-8222-222222222222", out)

    def test_records_written_before_their_parents(self):
        s = self.tools_session()
        lines = s.jsonl()
        def at(text):
            return next(i for i, x in enumerate(lines) if text in x and '"api-request-blob"' not in x)
        for a, b, words in (
            (at("FINAL ok"), at("FINAL prompt"), ["DONE1 ok", "FINAL prompt", "FINAL ok"]),
            (at("DONE0 ok"), at("PROMPT1 please"), ["RUN0 now", "DONE0 ok", "PROMPT1 please", "DONE1 ok"]),
        ):
            swapped = list(lines)
            swapped[a], swapped[b] = swapped[b], swapped[a]
            out, err, code = self.run_tool(s.write(self.dir / f"sw{a}", swapped))
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out[out.find("## Turn 1 "):], words), out)

    def test_server_tool_results_shown_in_full(self):
        s = Session()
        s.prompt("U1 hello", copy=False)
        s.lines[-1]["message"]["content"] = [{"type": "text", "text": "U1 hello"}, {"type": "mystery", "text": "U4 mystery"}]
        s.assistant(
            {"type": "server_tool_use", "id": "srvtoolu_1", "name": "code_execution", "input": {"code": "print(1)"}},
            {"type": "code_execution_tool_result", "tool_use_id": "srvtoolu_1", "content": {"type": "code_execution_result", "stdout": "A2 stdout", "stderr": "A2b stderr", "return_code": 0}},
            {"type": "web_fetch_tool_result", "tool_use_id": "srvtoolu_2", "content": {"type": "web_fetch_result", "url": "https://x.example", "content": {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "A3 fetched body"}}}},
            {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_3", "content": {"type": "web_search_tool_result_error", "error_code": "max_uses_exceeded"}},
            {"type": "weird_new_block", "text": "A7 weird"},
            {"type": "text", "text": "A8 done"},
        )
        out, err, code = self.run_tool(s.write(self.dir / "srv"), "--tools", "full")
        self.assertEqual(code, 0, err)
        for t in ("U4 mystery", "A2 stdout", "A2b stderr", "A3 fetched body", "max_uses_exceeded", "A7 weird", "A8 done"):
            self.assertIn(t, out)

    def test_value_after_a_yaml_tag_masked(self):
        r = session.load_tool().Redactor(True)
        for line in ("SECRET: !!str Yt5kM9pRw3Qx", "password: !vault Ab3dEf9hJk2"):
            self.assertNotIn(line.split()[-1], r.text(line))
        self.assertEqual(r.text("note: !!str hello world"), "note: !!str hello world")

    def test_refusing_a_subagent_file_does_not_call_it_the_exported_one(self):
        s = self.tools_session()
        path = s.write(self.dir / "sa")
        sub = path.parent / path.stem / "subagents"
        sub.mkdir(parents=True)
        agent = Session(side=True)
        agent.prompt("AGT task")
        agent.reply("AGT done")
        target = sub / "agent-x.jsonl"
        target.write_text("".join(x + "\n" for x in agent.jsonl()))
        before = target.read_bytes()
        out, err, code = self.run_tool(path, "-o", target)
        self.assertNotEqual(code, 0)
        self.assertIn("a transcript of the session being exported", err)
        self.assertNotIn("the transcript being exported", err)
        self.assertEqual(target.read_bytes(), before)

    built = Round112.built

    def test_copies_of_a_later_gap_kept_out_of_an_earlier_one(self):
        for kinds, pf, final, damage, words in (
            (["par"], False, True, {0: None, 4: None, 5: None, 6: None, 7: None}, ["PRM0x", "TXT0p reading", "OUTA0p first", "OUTB0p second", "RPL0p both"]),
            (["plain"], True, False, {0: 100, 3: None, 5: None}, ["PRM0x", "RPL0a plain answer", "Records are missing", "PRM1x ask about step 1"]),
            (["think", "queued"], False, True, {0: None, 5: None, 6: None, 7: None}, ["PRM0x", "THK0t", "RPL0t", "PRM1x", "CMD1q", "OUT1q"]),
        ):
            body, _, _ = self.built(kinds, pf, final, damage, "g" + kinds[0] + str(pf))
            if kinds == ["think", "queued"]:
                body, _, code = self.run_tool(next((self.dir / ("g" + kinds[0] + str(pf))).rglob("*.jsonl")), "--tools", "full", "--thinking")
            self.assertTrue(ordered(body, words), body)

    def test_two_whole_lines_written_as_one(self):
        for kinds, pf, damage, glue, words in (
            (["plain", "plain"], False, {3: None}, (4,), ["RPL0a plain answer", "PRM1x ask about step 1", "RPL1a plain answer"]),
            (["plain"], True, {3: None}, (2,), ["RPL0a plain answer", "PRM1x ask about step 1", "RPL1z the end"]),
            (["plain"], True, {6: 232}, (5,), ["PRM1x ask about step 1", "RPL1z the end"]),
        ):
            body, err, _ = self.built(kinds, pf, True, damage, f"w{len(kinds)}{pf}{glue[0]}", glue=glue)
            self.assertTrue(ordered(body, words), body)
            self.assertNotIn("hold nothing more", body)

    def test_whole_copy_and_a_cut_record_as_the_only_line(self):
        body, err, _ = self.built([], True, True, {0: None, 2: 84}, "one", glue=(1,))
        self.assertTrue(ordered(body, ["PRM0x ask about step 0", "End of the part rebuilt", "could not be read"]), body)

    def test_a_rejected_call_not_placed_in_an_earlier_prompts_gap(self):
        body, _, _ = self.built(["toolintr", "toolintr", "reject"], False, True, {6: None, 14: None, 15: None, 16: None, 17: None}, "rej")
        self.assertTrue(ordered(body, ["PRM1x ask about step 1", "TXT1k waiting", "PRM2x ask about step 2", "TXT2r deleting", "PRM3x"]), body)

    def test_loss_before_copies_that_cannot_be_read_noted(self):
        body, _, _ = self.built(["again", "again", "think"], True, True, {0: None, 1: 66, 2: None, 4: None, 5: 125}, "unread")
        self.assertTrue(ordered(body, ["Records are missing", "go on please", "RPL1a plain answer"]), body)


class Round114(Base):
    """Round 114's findings."""

    built = Round112.built

    def test_thinking_cut_before_its_text_record_stays_before_it(self):
        for pf, damage in ((True, {2: 95, 4: None, 7: 231}), (False, {2: 95, 4: None, 6: 231})):
            body, _, _ = self.built(["thintr"], pf, True, damage, f"th{pf}", extra=("--thinking",))
            self.assertTrue(ordered(body, ["PRM0x", "THK0u musing", "RPL0u half said", "PRM1x"]), body)

    def test_prompt_from_its_copy_after_a_reply_copied_after_it(self):
        body, _, _ = self.built(["think"], True, True, {0: 57, 4: None, 6: 227}, "pc", extra=("--thinking",))
        self.assertTrue(ordered(body, ["PRM0x", "THK0t", "RPL0t", "PRM1x ask about step 1", "RPL1z"]), body)

    def test_reply_from_its_copy_its_record_cut(self):
        for kinds, pf, damage, words in (
            (["tool"], False, {6: None, 7: 92, 10: None}, ["OUT0c result", "RPL0c done", "PRM1x"]),
            (["tool"], False, {6: None, 7: 92, 10: 17}, ["OUT0c result", "RPL0c done", "PRM1x"]),
            (["tool"], True, {6: None, 7: 92, 9: 17}, ["OUT0c result", "RPL0c done", "PRM1x"]),
            (["par"], True, {8: 154, 9: None, 11: 65}, ["OUTB0p second", "RPL0p both", "PRM1x"]),
        ):
            body, _, _ = self.built(kinds, pf, True, damage, f"rc{kinds[0]}{pf}{sorted(damage.items())[-1][1]}")
            self.assertTrue(ordered(body, words), body)

    def test_prompt_after_a_compaction_its_record_cut(self):
        body, _, _ = self.built(["compact"], False, True, {2: None, 3: 63, 5: 18}, "cp")
        self.assertTrue(ordered(body, ["SUMMARY0x", "PRM1x ask about step 1"]), body)

    def test_whole_records_kept_when_a_replys_copy_is_lost(self):
        for pf, damage in ((False, {2: None, 7: None, 9: None}), (True, {2: None, 7: None, 10: None})):
            body, _, _ = self.built(["plain", "multi"], pf, True, damage, f"wr{pf}")
            self.assertTrue(ordered(body, ["PRM0x", "RPL0a plain answer", "PRM1x ask about step 1", "RPLA1m first part", "PRM2x"]), body)

    def test_result_rebuilt_when_its_call_record_and_copy_are_cut(self):
        for cut in (170, 200, 240):
            body, _, _ = self.built(["tool"], True, True, {3: 49, 4: None, 5: cut}, f"cr{cut}")
            self.assertTrue(ordered(body, ["TXT0c running", "OUT0c result", "RPL0c done"]), body)
            self.assertIn("⚠️", body)

    def test_cut_result_after_a_batch_result_is_the_batchs_last(self):
        body, _, _ = self.built(["par", "par"], False, True, {3: None, 6: 69, 7: 99}, "pp")
        self.assertTrue(ordered(body, ["OUTA0p first", "OUTB0p second", "RPL0p both"]), body)
        self.assertNotIn("could not be read", body)

    def test_secret_forms_of_round_114(self):
        r = session.load_tool().Redactor(True)
        for line, secret in (
            ("Server=x;Database=db;Uid=admin;Pwd={Zq8!mN#4vL};", "Zq8!mN#4vL"),
            ("PWD={Br4ce;dPw};", "Br4ce;dPw"),
            ("password = 'it''s-Secret9'", "Secret9"),
            ("PASSWORD='Rt5''vB8nQ'", "vB8nQ"),
            ('"password": "jsonPw\\"with\\\\quote12"', "quote12"),
        ):
            self.assertNotIn(secret, r.text(line), line)
        for line in ("note: {braces} here", "say 'it''s fine'"):
            self.assertEqual(r.text(line), line)

    def test_flag_after_a_password_flag_keeps_its_name(self):
        r = session.load_tool().Redactor(True)
        shown = r.text("--password=CliPw1234 --token=CliTok5678abcd")
        self.assertIn("--token=", shown)
        self.assertNotIn("CliTok5678abcd", shown)
        self.assertNotIn("CliPw1234", shown)

    def test_failed_write_says_only_why(self):
        s = Session()
        for n in range(300):
            s.prompt(f"PRM{n} " + "x" * 200)
            s.reply(f"RPL{n} " + "y" * 200)
        path = s.write(self.dir / "big")
        out = self.dir / "out.md"
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(self.home)}
        r = subprocess.run(["sh", "-c", 'ulimit -f 20; exec "$0" -B "$1" "$2" -o "$3"', sys.executable, str(session.TOOL), str(path), str(out)], capture_output=True, text=True, env=env, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Cannot write", r.stderr)
        self.assertNotIn("Exception ignored", r.stderr)

    def test_cut_reply_before_a_lost_prompt_is_no_prompt(self):
        for pf in (True, False):
            body, _, _ = self.built(["plain", "plain"], pf, True, {2: 82, 3: None}, f"cr{pf}")
            self.assertTrue(ordered(body, ["PRM0x", "RPL0a plain answer", "PRM1x", "RPL1a"]), body)
        body, _, _ = self.built(["thintr", "think", "intr"], True, True, {9: 64, 10: None}, "ct", extra=("--thinking",))
        self.assertTrue(ordered(body, ["THK1t", "RPL1t thought answer", "PRM2x"]), body)


class Round115(Base):
    """Round 115's findings."""

    built = Round112.built

    def test_reminder_tags_the_human_wrote_kept(self):
        s = Session()
        s.prompt("Claude Code put this in my file, why?\n\n<system-reminder>\nThe TodoWrite tool hasn't been used recently. KEEP_A\n</system-reminder>\n\nShould I delete it?")
        s.reply("That block is injected by Claude Code.")
        s.prompt([{"type": "text", "text": "Here is my template: <system-reminder>KEEP_B rules</system-reminder> — does it work?"}])
        s.reply("Yes.")
        s.prompt("<system-reminder>EDGE_HEAD said by Claude Code</system-reminder>\nPRM3 real words\n<system-reminder>EDGE_TAIL too</system-reminder>")
        s.reply("ok")
        out, err, code = self.run_tool(s.write(self.dir / "rem"))
        self.assertEqual(code, 0, err)
        for t in ("KEEP_A", "KEEP_B rules", "Should I delete it?", "PRM3 real words"):
            self.assertIn(t, out)
        self.assertNotIn("EDGE_HEAD", out)
        self.assertNotIn("EDGE_TAIL", out)

    def test_whole_copies_glued_after_a_cut_one_read(self):
        s, _ = layouts.build(["thintr", "plain", "multi", "par"], True)
        L = s.jsonl()
        a = list(L)
        a[22] = a[22][:250] + a[23]
        del a[23]
        del a[21]
        b = list(L)
        b[21] = b[21][:44] + b[22] + b[23]
        del b[22:24]
        for name, lines in (("g1", a), ("g2", b)):
            out, err, code = self.run_tool(s.write(self.dir / name, lines), "--tools", "full")
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, ["OUTA3p first", "OUTB3p second", "RPL3p both"]), out)

    def test_values_under_a_yaml_secrets_key_masked(self):
        r = session.load_tool().Redactor(True)
        shown = r.text("config:\n  secrets:\n    db: Yaml5ecret\n    other: Zq8mWx3rT9\n    host: db01.local\n    name: postgres\n")
        for secret in ("Yaml5ecret", "Zq8mWx3rT9"):
            self.assertNotIn(secret, shown)
        for kept in ("db01.local", "postgres"):
            self.assertIn(kept, shown)

    def test_repeated_prompt_rebuilt_from_its_own_copy(self):
        for kinds, damage in (
            (["again", "againtool", "again"], {1: None, 3: None}),
            (["again", "again"], {0: None, 5: None}),
        ):
            body, _, _ = self.built(kinds, False, True, damage, "rp" + "".join(map(str, damage)))
            self.assertEqual(body.count("go on please"), kinds.count("again") + kinds.count("againtool"), body)
            self.assertNotIn("hold nothing more", body)

    def test_whole_copy_after_a_cut_copy_on_its_line_read(self):
        body, _, _ = self.built(["par"], True, True, {6: None, 7: 308}, "gp", glue=(7,))
        self.assertTrue(ordered(body, ["OUTA0p first", "was lost", "OUTB0p second", "RPL0p both"]), body)
        body, _, _ = self.built(["tool"], True, True, {4: None, 7: 20, 9: 163}, "gt", glue=(9,))
        self.assertTrue(ordered(body, ["OUT0c result", "RPL0c done", "RPL1z"]), body)
        self.assertIn("result was lost or is damaged", body)  # (a record cut short only stands where it might have been)

    def test_empty_orphan_record_last_does_not_hide_the_conversation(self):
        s, _ = layouts.build(["plain"], True)
        for name, extra in (("e1", '{"parentUuid":null,"isSidechain":false,"message":{"role":"user","content":[]},"type":"user","uuid":"zz"}'),
                            ("e2", '{"isSidechain":false,"message":{"role":"assistant","content":[null]},"type":"assistant","uuid":"zy"}')):
            out, err, code = self.run_tool(s.write(self.dir / name, [*s.jsonl(), extra]))
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, ["PRM0x", "RPL0a", "RPL1z"]), out)

    def test_missing_call_note_allows_the_unread_record_above(self):
        body, _, _ = self.built(["par"], False, True, {3: 112, 6: None, 7: 118}, "uc")
        self.assertTrue(ordered(body, ["could not be read", "OUTB0p second", "or is the one above that could not be read", "OUTA0p first", "RPL0p both"]), body)


class Round116(Base):
    """Round 116's findings."""

    built = Round112.built

    def long_replies(self, pf):
        log = "".join(f"12:00:{i % 60:02d} ERROR worker-{i} timed out at step {i}\n" for i in range(140))
        s = Session()
        prev = None
        for n, p in enumerate([f"Here is the log:\n{log}\nWhat is wrong?", f"Here is the log:\n{log}\nHow do I fix it?", "thanks, final question"]):
            s.prompt(p, copy=False)
            if prev and not pf:
                s.copy("assistant", prev)
            s.copy("user", [{"type": "text", "text": p}])
            if prev and pf:
                s.copy("assistant", prev)
            prev = s.reply(f"Looking at the log:\n{log}\nREPLY{n} answer number {n}")
        return s

    def test_replies_alike_for_4000_characters_told_apart(self):
        for pf in (True, False):
            s = self.long_replies(pf)
            lines = s.jsonl()
            for name, damaged in (("cut", [x[:1000] if i == 2 else x for i, x in enumerate(lines)]), ("lost", [x for i, x in enumerate(lines) if i != 2]),
                                  ("cut5k", [x[:5200] if i == 5 else x for i, x in enumerate(lines)])):
                out, err, code = self.run_tool(s.write(self.dir / f"{name}{pf}", damaged), "--tools", "full")
                self.assertEqual(code, 0, err)
                body = out[out.find("## Turn 1 "):]
                self.assertTrue(ordered(body, ["REPLY0 answer", "REPLY1 answer", "thanks, final question", "REPLY2 answer"]), (name, pf, body[-3000:]))
                for n in range(3):
                    self.assertEqual(body.count(f"REPLY{n} answer"), 1, (name, pf))

    def test_attachment_note_only_on_its_own_prompt(self):
        for kinds in (["reject", "doc"], ["intr", "image"]):
            s, _ = layouts.build(kinds, True)
            lines = s.jsonl()
            i = next(n for n, x in enumerate(lines) if '"uuid"' in x and "[Request interrupted" in x)
            cut = lines[i].index("[Request") - 12
            out, err, code = self.run_tool(s.write(self.dir / "_".join(kinds), [x[:cut] if n == i else x for n, x in enumerate(lines)]), "--tools", "full")
            self.assertEqual(code, 0, err)
            self.assertEqual(len(re.findall(r"_\[(?:document|image)[^\]]*attached", out)), 1, out)
            self.assertTrue(ordered(out, ["Request interrupted", "PRM1x", "attached"]), out)

    def test_made_up_secret_after_the_secret_is_masked(self):
        r = session.load_tool().Redactor(True)
        for secret in ("correct-horse-battery-staple", "Zq8mWx3rT9pL"):
            self.assertNotIn(secret, r.text(f"the secret is: {secret}"))
        for prose in ("the secret is: to keep trying", "The secret is persistence.", "the secret is: well-known-trick"):
            self.assertEqual(r.text(prose), prose)

    def test_record_nested_too_deeply_is_not_called_cut(self):
        s = Session()
        s.prompt("PRM0 go")
        s.call("tu1", "X", {"a": 1})
        s.result("tu1", "OUT0")
        s.reply("RPL0 done")
        lines = s.jsonl()
        i = next(n for n, x in enumerate(lines) if '"tool_use"' in x and '"uuid"' in x)
        lines[i] = lines[i].replace('{"a":1}', '{"a":' + "[" * 200000 + "]" * 200000 + "}")
        out, err, code = self.run_tool(s.write(self.dir / "deep", lines), "--tools", "full")
        self.assertEqual(code, 0, err)
        self.assertIn("nested too deeply to read", out)
        self.assertNotIn("cut off mid-write", err)
        self.assertTrue(ordered(out, ["PRM0 go", "OUT0", "RPL0 done"]), out)


class Round117(Base):
    """Round 117's findings."""

    def test_last_prompt_starting_with_a_tag_or_bracket_rebuilt(self):
        for n, last in enumerate(("<div>PRM1x pasted html</div> why?", "[PRM1x] a bracketed start", "[link](http://example.invalid) PRM1x see this")):
            s = Session()
            s.prompt("PRM0x first question")
            s.reply("RPL0a plain answer")
            s.prompt(last)
            lines = s.jsonl()
            lost = next(i for i, x in enumerate(lines) if '"uuid"' in x and "PRM1x" in x)
            out, err, code = self.run_tool(s.write(self.dir / f"t{n}", [x for i, x in enumerate(lines) if i != lost]))
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, ["PRM0x", "RPL0a", "PRM1x"]), out)

    def test_interrupted_reply_rebuilt_when_prompts_start_with_a_tag(self):
        s, _ = layouts.build(["intr"], True)
        lines = [x.replace("PRM", "<p>PRM") for x in s.jsonl()]
        reply = next(i for i, x in enumerate(lines) if '"uuid"' in x and "RPL0i" in x)
        out, err, code = self.run_tool(s.write(self.dir / "intr", [x for i, x in enumerate(lines) if i != reply]), "--tools", "full")
        self.assertEqual(code, 0, err)
        self.assertTrue(ordered(out, ["PRM0x", "RPL0i", "PRM1x"]), out)

    def test_tags_a_person_typed_kept(self):
        s = Session()
        s.prompt("Sample: <command-message>KEEP1 running</command-message> and <local-command-caveat>KEEP2</local-command-caveat> end.")
        s.reply("ok")
        s.prompt("<bash-input>KEEP3 pasted</bash-input>\nThis is what I got. Please explain KEEP4.")
        s.reply("ok")
        s.prompt("<command-message>review is running</command-message>\n<command-name>/review</command-name>")
        s.reply("ok")
        out, err, code = self.run_tool(s.write(self.dir / "tags"))
        self.assertEqual(code, 0, err)
        for t in ("KEEP1", "KEEP2", "KEEP3", "KEEP4", "/review"):
            self.assertIn(t, out)
        self.assertNotIn("review is running", out)

    def test_last_line_cut_to_a_brace_noted(self):
        s = Session()
        s.prompt("PRM0 hi")
        s.reply("RPL0 a")
        s.prompt("PRM1 next")
        s.reply("RPL1 final")
        lines = s.jsonl()
        for cut in (1, 2):
            out, err, code = self.run_tool(s.write(self.dir / f"b{cut}", [*lines[:-1], lines[-1][:cut]]))
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, ["PRM1 next", "could not be read"]), out)

    def test_stray_unlinked_record_last_does_not_hide_the_conversation(self):
        s = Session()
        s.prompt("PROMPT-ONE please")
        s.reply("REPLY-ONE here")
        s.prompt("PROMPT-TWO please")
        s.reply("REPLY-TWO here")
        for name, extra in (("nokey", '{"type":"user","message":{"role":"user","content":"x"},"uuid":"q"}'),
                            ("null", '{"parentUuid":null,"type":"user","message":{"role":"user","content":"x"},"uuid":"q"}'),
                            ("meta", '{"type":"user","isMeta":true,"message":{"role":"user","content":"x"},"uuid":"q"}'),
                            ("asst", '{"parentUuid":null,"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"x"}]},"uuid":"q"}')):
            out, err, code = self.run_tool(s.write(self.dir / name, [*s.jsonl(), extra]))
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, ["PROMPT-ONE", "REPLY-ONE", "PROMPT-TWO", "REPLY-TWO"]), (name, out))
            if name in ("nokey", "null"):
                self.assertIn("left out", err)  # (a prompt linked to nothing, with no copy after it)
            # (Claude's message or a reminder starts nothing: its link was
            # lost, and it is shown after the record written before it)

    def test_identical_reply_after_a_lost_interruption_shown_once(self):
        intr = {"type": "text", "text": "[Request interrupted by user]"}
        s = Session()
        prev, before = None, []
        for k in ("plain", "intr", "final"):
            s._rec("user", {"role": "user", "content": "continue"}, promptId="p")
            s.copy("user", [*before, {"type": "text", "text": "continue"}])
            if prev is not None:
                s.copy("assistant", prev)
            before = []
            prev = s.reply("Done.")
            if k == "intr":
                s.interrupt()
                before = [intr]
        lines = s.jsonl()
        lost = next(i for i, x in enumerate(lines) if '"uuid"' in x and "[Request interrupted" in x)
        out, err, code = self.run_tool(s.write(self.dir / "same", [x for i, x in enumerate(lines) if i != lost]), "--tools", "full")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("Done."), 3, out)


class Round118(Base):
    """Round 118's findings."""

    def test_bare_carriage_returns_keep_every_line(self):
        s = Session()
        s.prompt("PD line1\r\nline2\rline3")
        call = s.call("tu1", "Bash", {"command": "cat old.csv"})
        s.result("tu1", "id,name\r1,alpha\r2,beta\r3,gamma")
        s.reply("RPL ok")
        out, err, code = self.run_tool(s.write(self.dir / "cr"), "--tools", "full")
        self.assertEqual(code, 0, err)
        for t in ("line1", "line2", "line3", "id,name", "1,alpha", "2,beta", "3,gamma"):
            self.assertIn(t, out)

    def test_progress_redraws_still_collapse(self):
        tool = session.load_tool()
        self.assertEqual(tool.strip_controls(" 10%|##  |\r 50%|#####|\r100%|##########|"), "100%|##########|")
        self.assertEqual(tool.strip_controls("12/40 files\r40/40 files"), "40/40 files")

    def test_passwords_said_around_the_word_masked(self):
        r = session.load_tool().Redactor(True)
        for text, secret in (("use hunter2pass! as the password", "hunter2pass"), ("It asks for a password, I typed Rabbit-Hole-93 and it worked", "Rabbit-Hole-93")):
            self.assertNotIn(secret, r.text(text))
        for prose in ("use KeePassXC2 as the password manager", "I reset the password, then I typed npm install and it worked"):
            self.assertEqual(r.text(prose), prose)

    def test_stray_line_with_a_null_parent_does_not_hide_the_conversation(self):
        s, _ = layouts.build(["plain"], False)
        for name, extra in (("cut", '{"parentUuid":null,"isSidechain":false,"message":{"role":"user","content":"x'),
                            ("queued", '{"parentUuid":null,"isSidechain":false,"type":"attachment","attachment":{"type":"queued_command","prompt":"QQ"},"uuid":"q1"}'),
                            ("cmd", '{"parentUuid":null,"isSidechain":false,"type":"system","subtype":"local_command","content":"<command-name>/zz</command-name>","uuid":"q2"}')):
            out, err, code = self.run_tool(s.write(self.dir / name, [*s.jsonl(), extra]), "--tools", "full")
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, ["PRM0x", "RPL0a", "PRM1x", "RPL1z"]), (name, out))

    def test_typed_prompts_with_placeholders_or_custom_elements_rebuilt(self):
        image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}
        for n, second in enumerate(("[Image #1] PRB look at this", "[Pasted text #1 +12 lines] PRB explain", "<my-button> PRB does not render", [image])):
            for drop in ("RPLA", "PRB"):
                if drop == "PRB" and not isinstance(second, str):
                    drop = "image"
                s = Session()
                prev = None
                for p, r in (("PRA first question", "RPLA first answer"), (second, "RPLB second answer")):
                    s.prompt(p, copy=False)
                    s.copy("user", [{"type": "text", "text": p}] if isinstance(p, str) else p)
                    if prev is not None:
                        s.copy("assistant", prev)
                    prev = s.reply(r)
                lines = s.jsonl()
                lost = next(i for i, x in enumerate(lines) if '"uuid"' in x and (drop in x if drop != "image" else '"type":"image"' in x))
                out, err, code = self.run_tool(s.write(self.dir / f"p{n}{drop}", [x for i, x in enumerate(lines) if i != lost]), "--tools", "full")
                self.assertEqual(code, 0, err)
                self.assertNotIn("hold nothing more", out, (n, drop))
                self.assertTrue(ordered(out, ["PRA", "RPLA", "PRB" if isinstance(second, str) else "image attached", "RPLB"]), (n, drop, out))

    def test_prompt_that_is_only_a_pasted_reminder_kept(self):
        s = Session()
        s.prompt("<system-reminder>\nPASTEDREM my note\n</system-reminder>")
        s.reply("RPLREM ok")
        out, err, code = self.run_tool(s.write(self.dir / "rem"))
        self.assertEqual(code, 0, err)
        self.assertTrue(ordered(out, ["PASTEDREM my note", "RPLREM ok"]), out)


class Round119(Base):
    """Round 119's findings."""

    def three_turns(self):
        s = Session()
        s.prompt("FIRST prompt here")
        r = s.reply("REPLY one text")
        s.prompt("SECOND prompt here")
        s.copy("assistant", r)
        r = s.reply("REPLY two text")
        s.prompt("THIRD prompt here")
        s.copy("assistant", r)
        s.reply("REPLY three text")
        return s

    def test_unlinked_or_garbled_copy_of_a_record_keeps_what_came_before(self):
        s = self.three_turns()
        lines = s.jsonl()
        i = next(n for n, x in enumerate(lines) if '"uuid"' in x and "SECOND" in x)
        null = json.loads(lines[i])
        null["parentUuid"] = None
        nokey = json.loads(lines[i])
        del nokey["parentUuid"]
        for name, damaged in (
            ("dupnull", [*lines[: i + 1], json.dumps(null), *lines[i + 1 :]]),
            ("dupnokey", [*lines[: i + 1], json.dumps(nokey), *lines[i + 1 :]]),
            ("keygarble", [x.replace('"parentUuid"', '"parentUuidx"', 1) if n == i else x for n, x in enumerate(lines)]),
            ("typegarble", [x.replace('"type":"user"', '"typex":"user"', 1) if n == i else x for n, x in enumerate(lines)]),
        ):
            out, err, code = self.run_tool(s.write(self.dir / name, damaged))
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, ["FIRST prompt", "REPLY one", "SECOND prompt", "REPLY two", "THIRD prompt", "REPLY three"]), (name, out))

    def test_restart_at_an_unlinked_message_says_what_it_left_out(self):
        s = self.three_turns()
        lines = s.jsonl()
        i = next(n for n, x in enumerate(lines) if '"uuid"' in x and "SECOND" in x)
        lines[i] = re.sub(r'"parentUuid":"[^"]*"', '"parentUuid":null', lines[i], count=1)
        out, err, code = self.run_tool(s.write(self.dir / "restart", lines))
        self.assertEqual(code, 0, err)
        # (reply one was first sent to the model with the second prompt: the
        # conversation went on there, so its link was damaged, not rewound)
        self.assertNotIn("were left out", err)
        self.assertTrue(ordered(out, ["FIRST prompt", "REPLY one", "SECOND prompt", "REPLY two", "THIRD prompt", "REPLY three"]), out)
        # (a rewind to the start: the second prompt sent on its own, what came
        # before it never sent again, is left out, and the export says so)
        s = Session()
        s.prompt("FIRST prompt here")
        s.reply("REPLY one text")
        s.prompt("SECOND prompt here")
        s.reply("REPLY two text")
        next(r for r in s.lines if r.get("type") == "user" and "SECOND" in json.dumps(r))["parentUuid"] = None
        out, err, code = self.run_tool(s.write(self.dir / "rewound"))
        self.assertEqual(code, 0, err)
        self.assertIn("were left out", err)
        self.assertIn("linked to nothing", out[: out.find("## Turn 1 ")])


class Round120(Base):
    """Round 120's findings."""

    CAVEAT = "Caveat: The messages below were generated by the user while running local commands. DO NOT respond to these messages or otherwise consider them in your response unless the user explicitly asks you to."

    def test_lost_reply_before_a_local_command_is_rebuilt(self):
        # (the file copies a reply after the next prompt's copy; a local
        # command run between the reply and that prompt)
        for name, local in (
            ("model", [(self.CAVEAT, True), ("<command-name>/model</command-name>\n<command-message>model</command-message>\n<command-args></command-args>", False), ("<local-command-stdout>Set model</local-command-stdout>", False)]),
            ("bash", [("<bash-input>ls BI</bash-input>", False), ("<bash-stdout>x BO</bash-stdout><bash-stderr></bash-stderr>", False)]),
            ("caveat", [(self.CAVEAT, True)]),
        ):
            s = Session()
            s.prompt("P01 please look")
            fin = s.reply("F01 done looking at everything here")
            for text, meta in local:
                s._rec("user", {"role": "user", "content": text}, **({"isMeta": True} if meta else {}))
            s._rec("user", {"role": "user", "content": "P02 next"}, promptId="p2")
            s.copy("user", [{"type": "text", "text": "P02 next"}])
            s.copy("assistant", fin)
            s.reply("F02 ok")
            lines = s.jsonl()
            lost = next(i for i, x in enumerate(lines) if "F01" in x and '"uuid"' in x)
            out, err, code = self.run_tool(s.write(self.dir / name, lines[:lost] + lines[lost + 1 :]))
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, ["P01 please", "F01 done", "P02 next", "F02 ok"]), (name, out))

    def test_lost_interrupted_reply_before_a_local_command_is_rebuilt(self):
        s = Session()
        s.prompt("P01 please look")
        fin = s.reply("F01 plain answer")
        s.prompt("P02 next", copy=False)
        s.copy("user", [{"type": "text", "text": "P02 next"}])
        s.copy("assistant", fin)
        cut = s.reply("F02 partial cut")
        s.interrupt()
        s._rec("user", {"role": "user", "content": self.CAVEAT}, isMeta=True)
        s._rec("user", {"role": "user", "content": "<command-name>/cost</command-name>\n<command-message>cost</command-message>\n<command-args></command-args>"})
        s._rec("user", {"role": "user", "content": "<local-command-stdout>Total cost: $0.01</local-command-stdout>"})
        s._rec("user", {"role": "user", "content": "P03 after"}, promptId="p3")
        s.copy("user", [{"type": "text", "text": "[Request interrupted by user]"}, {"type": "text", "text": "P03 after"}])
        s.copy("assistant", cut)
        s.reply("F03 done")
        lines = s.jsonl()
        lost = next(i for i, x in enumerate(lines) if "F02" in x and '"uuid"' in x)
        out, err, code = self.run_tool(s.write(self.dir / "intr", lines[:lost] + lines[lost + 1 :]))
        self.assertEqual(code, 0, err)
        self.assertTrue(ordered(out, ["P01 please", "F01 plain", "P02 next", "F02 partial", "P03 after", "F03 done"]), out)

    def test_lost_reply_copied_late_in_a_file_that_mostly_copies_replies_first(self):
        s = Session()
        s.prompt("P01 please look")
        fin = s.reply("F01 done looking at everything here")
        s._rec("user", {"role": "user", "content": "P02 next thing"}, promptId="p2")
        s.copy("assistant", fin)
        s.copy("user", [{"type": "text", "text": "P02 next thing"}])
        c = s.call("toolu_02", "Bash", {"command": "ls CMD02"})
        r = s.result("toolu_02", "R02 file2")
        s.copy("assistant", c)
        s.copy("user", [r])
        f2 = s.reply("F02 ok then")
        s.prompt("P03 bye")
        s.copy("assistant", f2)
        s.reply("F03 bye")
        lines = s.jsonl()
        lost = next(i for i, x in enumerate(lines) if "F02" in x and '"uuid"' in x)
        out, err, code = self.run_tool(s.write(self.dir / "mixed", lines[:lost] + lines[lost + 1 :]), "--tools", "full")
        self.assertEqual(code, 0, err)
        self.assertTrue(ordered(out, ["P01 please", "F01 done", "P02 next", "R02 file2", "F02 ok", "P03 bye", "F03 bye"]), out)

    def test_command_output_cut_is_shown_as_far_as_it_goes(self):
        s = Session()
        s.prompt("P01 please look")
        s.reply("F01 done")
        s._rec("user", {"role": "user", "content": self.CAVEAT}, isMeta=True)
        s._rec("user", {"role": "user", "content": "<command-name>/model</command-name>\n<command-message>model</command-message>\n<command-args>opus</command-args>"})
        s._rec("user", {"role": "user", "content": "<local-command-stdout>Set model to MDL01 opus</local-command-stdout>"})
        s._rec("user", {"role": "user", "content": "<bash-input>git status</bash-input>"})
        s._rec("user", {"role": "user", "content": "<bash-stdout>BO02 clean</bash-stdout><bash-stderr></bash-stderr>"})
        s.prompt("P02 next")
        s.reply("F02 ok")
        lines = s.jsonl()
        stdout = next(i for i, x in enumerate(lines) if "MDL01" in x)
        bash = next(i for i, x in enumerate(lines) if "BO02" in x)
        for name, cut in (
            ("in-text", {stdout: lines[stdout][: lines[stdout].index("</local-command-stdout>") + 6]}),
            ("after-message", {bash: lines[bash][: lines[bash].index('"cwd"') + 4]}),
        ):
            damaged = [cut.get(i, x) for i, x in enumerate(lines)]
            out, err, code = self.run_tool(s.write(self.dir / name, damaged))
            self.assertEqual(code, 0, err)
            self.assertIn("BO02 clean" if name == "after-message" else "Set model to MDL01 opus", out, name)
            self.assertNotIn("</loca", out)


class Round121(Base):
    """Round 121's findings."""

    def _two_turns(self, thinking=False):
        s = Session()
        s.prompt("P01 please look")
        first = s.assistant({"type": "thinking", "thinking": "THK01 pondering the question", "signature": "sig"}) if thinking else []
        fin = s.reply("F01 done looking at everything here")
        s.prompt("P02 next thing", copy=False)
        s.copy("user", [{"type": "text", "text": "P02 next thing"}])
        s.copy("assistant", [*first, *fin])
        s.reply("F02 the end")
        return s

    def test_raw_control_character_in_a_message_is_read(self):
        # (a raw TAB, NUL or other control character inside a string: the
        # record is whole otherwise, and is shown, not called damaged)
        for name, ch in (("tab", "\t"), ("nul", "\x00"), ("soh", "\x01")):
            s = self._two_turns()
            lines = s.jsonl()
            at = next(i for i, x in enumerate(lines) if "P02 next" in x and '"uuid"' in x)
            lines[at] = lines[at].replace("P02 next", "P02" + ch + "next")
            out, err, code = self.run_tool(s.write(self.dir / name, lines))
            self.assertEqual(code, 0, err)
            self.assertNotIn("could not be read", out, name)
            self.assertNotIn("damaged", err, name)
            self.assertTrue(ordered(out, ["P01 please", "F01 done", "next thing", "F02 the end"]), (name, out))

    def test_record_cut_then_written_again_whole_is_shown_once(self):
        for name, marker, thinking in (("think", "THK01 pondering", True), ("reply", "F01 done looking", False), ("prompt", "P02 next thing", False)):
            s = self._two_turns(thinking)
            lines = s.jsonl()
            at = next(i for i, x in enumerate(lines) if marker in x and '"uuid"' in x)
            cut = lines[at][: lines[at].index(marker) + len(marker) - 3]
            out, err, code = self.run_tool(s.write(self.dir / name, lines[:at] + [cut] + lines[at:]), "--thinking")
            self.assertEqual(code, 0, err)
            self.assertEqual(out.count(marker), 1, (name, out))
            self.assertNotIn("could not be read", out, name)
            self.assertTrue(ordered(out, ["P01 please", "F01 done", "P02 next", "F02 the end"]), (name, out))

    def test_record_with_a_key_changed_in_place_is_rebuilt(self):
        # (one line still valid JSON, but a key or kind garbled, or its
        # uuid or content gone: what it held comes from the copies)
        def plain():
            s = Session()
            s.prompt("P01 please look")
            fin = s.reply("F01 done looking at everything here")
            s.prompt("P02 next thing", copy=False)
            s.copy("user", [{"type": "text", "text": "P02 next thing"}])
            s.copy("assistant", fin)
            s.reply("F02 the end")
            return s

        cases = (
            ("type", "P02 next", lambda x: x.replace('"type":"user"', '"type":"usXr"')),
            ("msgkey", "P02 next", lambda x: x.replace('"message"', '"mXssage"')),
            ("contentkey", "F01 done", lambda x: x.replace('"content"', '"cXntent"')),
            ("textkey", "F01 done", lambda x: x.replace('"text":"F01', '"tXxt":"F01')),
            ("nullcontent", "F01 done", lambda x: json.dumps({**json.loads(x), "message": {**json.loads(x)["message"], "content": None}}, separators=(",", ":"))),
            ("midline", "F01 done", lambda x: x.replace('"text":"F01', '"text":XF01')),
            ("parentkey", "F02 the end", lambda x: x.replace('"parentUuid"', '"parenXUuid"')),
            ("nouuid", "F02 the end", lambda x: json.dumps({k: v for k, v in json.loads(x).items() if k != "uuid"}, separators=(",", ":"))),
            ("finalcolon", "F02 the end", lambda x: x.replace('"text":"F02', '"text"X"F02')),
            ("finalblocktype", "F02 the end", lambda x: x.replace('"type":"text","text":"F02', '"type":"tXxt","text":"F02')),
        )
        for name, marker, change in cases:
            s = plain()
            lines = s.jsonl()
            at = next(i for i, x in enumerate(lines) if marker in x and '"uuid"' in x)
            lines[at] = change(lines[at])
            out, err, code = self.run_tool(s.write(self.dir / name, lines))
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, ["P01 please", "F01 done", "P02 next", "F02 the end"]), (name, out))
            self.assertEqual(out.count("F01 done"), 1, (name, out))


class Round122(Base):
    """Round 122's findings."""

    def _tool_turn(self, tool, content, copies=True):
        s = Session()
        s.prompt("PRMA please read")
        inp = {"command": "cat notes.txt"} if tool == "Bash" else {"description": "look into notes", "prompt": "read notes.txt", "subagent_type": "general-purpose"}
        call = s.call("toolu_1", tool, inp)
        result = s.result("toolu_1", content)
        if copies:
            s.copy("assistant", call)
            s.copy("user", [result])
        answer = s.reply("RPLA it says hello")
        s.prompt("PRMB thanks", copy=False)
        s.copy("assistant", answer)
        s.copy("user", [{"type": "text", "text": "PRMB thanks"}])
        s.reply("RPLB welcome")
        return s

    def test_tool_result_with_a_key_inside_it_changed_in_place_is_kept(self):
        # (an Agent's or an MCP tool's result is a list of blocks: one of
        # their keys garbled, or the result's own content key, lost it all)
        listed = [{"type": "text", "text": "OUTMARK the file says hello"}]
        cases = (
            ("agentkey", "Agent", listed, '"text":"OUTMARK', '"tXxt":"OUTMARK', "summary"),
            ("bashkey", "Bash", listed, '"text":"OUTMARK', '"tXxt":"OUTMARK', "full"),
            ("blocktype", "Bash", listed, '"type":"text","text":"OUTMARK', '"type":"tXxt","text":"OUTMARK', "full"),
            ("shorter", "Bash", "OUTMARK the file says hello", '"content":"OUTMARK', '"contnt":"OUTMARK', "full"),
            ("longer", "Bash", "OUTMARK the file says hello", '"content":"OUTMARK', '"conttent":"OUTMARK', "full"),
            ("escape", "Bash", "OUTMARK the file says hello", '"content":"OUTMARK', '"c\\ntent":"OUTMARK', "full"),
        )
        for name, tool, content, old, new, mode in cases:
            for copies in (True, False):
                s = self._tool_turn(tool, content, copies)
                lines = s.jsonl()
                at = next(i for i, x in enumerate(lines) if '"tool_result"' in x and '"uuid"' in x)
                self.assertIn(old, lines[at], name)
                lines[at] = lines[at].replace(old, new, 1)
                out, err, code = self.run_tool(s.write(self.dir / f"{name}{copies}", lines), "--tools", mode)
                self.assertEqual(code, 0, err)
                self.assertEqual(out.count("OUTMARK"), 1, (name, copies, out))
                self.assertTrue(ordered(out, ["PRMA please", "OUTMARK", "RPLA it says", "PRMB thanks", "RPLB welcome"]), (name, copies, out))

    def test_reply_with_a_character_changed_in_place_is_shown_once(self):
        # (its copy, intact, read as the same reply: not again as one the
        # transcript lost, with notes and a warning that records were lost)
        s, _ = layouts.build(["again", "multi", "intr", "par", "doc", "doc"], True, False)
        lines = s.jsonl()
        at = next(i for i, x in enumerate(lines) if '"text":"RPL5a plain answer"' in x and '"uuid"' in x)
        lines[at] = lines[at].replace("RPL5a plain answer", "RPL5: plain answer")
        out, err, code = self.run_tool(s.write(self.dir / "one", lines))
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("plain answer") - out.count("RPL0a plain") - out.count("RPL4a plain"), 1, out)
        self.assertNotIn("Records are missing", out)
        self.assertNotIn("lost", err)
        # (two replies a character apart, each with its copy: both kept)
        s = Session()
        s.prompt("P01 run the tests")
        s.reply("Tests pass: 12 of 12 now")
        s.prompt("P02 and again")
        s.reply("Tests pass: 13 of 13 now")
        s.prompt("P03 thanks")
        s.reply("F03 welcome")
        out, err, code = self.run_tool(s.write(self.dir / "two", s.jsonl()))
        self.assertEqual(code, 0, err)
        self.assertTrue(ordered(out, ["P01 run", "12 of 12", "P02 and", "13 of 13", "P03 thanks", "F03 welcome"]), out)

    def _three_turns(self):
        s = Session()
        s.prompt("first question")
        a = s.reply("Answer one.")
        s.prompt("second question")
        s.copy("assistant", a)
        b = s.reply("Answer two.")
        s.prompt("third question")
        s.copy("assistant", b)
        s.reply("Answer three.")
        return s

    def test_link_changed_in_place_keeps_the_turns_before_it(self):
        # (a link to itself, to a later record, past the turns before it,
        # or to nothing on Claude's message: it follows the record before)
        want = ["first question", "Answer one.", "second question", "Answer two.", "third question", "Answer three."]
        replies = lambda s: [r for r in s.lines if r.get("type") == "assistant"]
        cases = (
            ("self", lambda s: replies(s)[1].update(parentUuid=replies(s)[1]["uuid"])),
            ("forward", lambda s: replies(s)[1].update(parentUuid=replies(s)[2]["uuid"])),
            ("back", lambda s: replies(s)[2].update(parentUuid=replies(s)[0]["uuid"])),
            ("null", lambda s: replies(s)[1].update(parentUuid=None)),
            ("number", lambda s: replies(s)[1].update(parentUuid=7)),
            ("finalnull", lambda s: replies(s)[2].update(parentUuid=None)),
            ("finalself", lambda s: replies(s)[2].update(parentUuid=replies(s)[2]["uuid"])),
            ("finalmissing", lambda s: replies(s)[2].pop("parentUuid")),
            ("sidechainstring", lambda s: replies(s)[2].update(isSidechain="false")),
            ("sidechainzero", lambda s: replies(s)[2].update(isSidechain=0)),
        )
        for name, change in cases:
            s = self._three_turns()
            change(s)
            out, err, code = self.run_tool(s.write(self.dir / name))
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, want), (name, out))
            body = out[out.find("## Turn 1 "):]
            for w in want:
                self.assertEqual(body.count(w), 1, (name, w, out))

    def test_uuid_written_again_by_a_later_record_beside_a_compaction(self):
        s, want = layouts.build(["thintr", "par", "compact"], True)
        lines = s.jsonl()
        r = json.loads(lines[5])
        r["uuid"] = s.lines[15]["uuid"]
        lines[5] = json.dumps(r, separators=(",", ":"))
        out, err, code = self.run_tool(s.write(self.dir / "dup", lines), "--tools", "full", "--thinking")
        self.assertEqual(code, 0, err)
        self.assertTrue(ordered(out, want), out)

    def test_reply_opening_like_an_earlier_one_not_shown_twice_in_a_gap(self):
        s = Session()
        s.prompt("first question")
        a = s.reply("Sure.")
        b = s.reply("Here it is.")
        s.lines[-1]["message"]["id"] = s.lines[-2]["message"]["id"] = "msg_A"
        s._rec("user", {"role": "user", "content": "second question"}, promptId="p")
        s.copy("user", [{"type": "text", "text": "second question"}])
        s.copy("assistant", a + b)
        a2 = s.reply("Sure.")
        b2 = s.reply("Done, the second answer.")
        s.lines[-1]["message"]["id"] = s.lines[-2]["message"]["id"] = "msg_B"
        s._rec("user", {"role": "user", "content": "third question"}, promptId="p")
        s.copy("user", [{"type": "text", "text": "third question"}])
        s.copy("assistant", a2 + b2)
        s.reply("Bye.")
        lines = s.jsonl()
        k = next(i for i, x in enumerate(lines) if "Done, the second answer." in x and '"uuid"' in x)
        out, err, code = self.run_tool(s.write(self.dir / "sure", [x for i, x in enumerate(lines) if i != k]))
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("Sure."), 2, out)
        self.assertTrue(ordered(out, ["first question", "Sure.", "Here it is.", "second question", "Sure.", "Done, the second answer.", "third question", "Bye."]), out)

    def test_prompt_or_interruption_with_its_link_changed_keeps_what_came_before(self):
        # (a number never names a rewind; null on a prompt is one only if
        # what came before it was not then sent to the model with it)
        for name, kinds, pick, value in (
            ("promptnumber", ["plain", "plain"], lambda r: r.get("type") == "user" and "PRM1x" in json.dumps(r), 7),
            ("promptnull", ["plain", "plain"], lambda r: r.get("type") == "user" and "PRM1x" in json.dumps(r), None),
            ("interruptnull", ["intr", "toolintr", "plain"], lambda r: r.get("type") == "user" and "[Request interrupted" in json.dumps(r), None),
        ):
            for pf in (False, True):
                s, want = layouts.build(kinds, pf)
                target = [r for r in s.lines if "uuid" in r and pick(r)][-1]
                target["parentUuid"] = value
                out, err, code = self.run_tool(s.write(self.dir / f"{name}{pf}"), "--tools", "full", "--thinking")
                self.assertEqual(code, 0, err)
                self.assertTrue(ordered(out, want), (name, pf, out))

    def test_link_to_a_later_record_across_a_compaction(self):
        for kinds, at, to in ((["intr", "compact"], 4, 9), (["multi", "compact"], 3, 9), (["againtool", "compact"], 7, 11)):
            s, want = layouts.build(kinds, False)
            lines = s.jsonl()
            r = json.loads(lines[at])
            r["parentUuid"] = s.lines[to]["uuid"]
            lines[at] = json.dumps(r, separators=(",", ":"))
            out, err, code = self.run_tool(s.write(self.dir / f"fwd{at}{to}", lines), "--tools", "full", "--thinking")
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, want), (kinds, out))

    def test_what_a_rewind_like_link_leaves_out_is_noted_in_the_export(self):
        s, _ = layouts.build(["twocall", "queued", "rewind", "multi"], True)
        lines = s.jsonl()
        r = json.loads(lines[21])
        self.assertIn("PRM3x", lines[21])
        r["parentUuid"] = None
        lines[21] = json.dumps(r, separators=(",", ":"))
        out, err, code = self.run_tool(s.write(self.dir / "rw", lines))
        self.assertEqual(code, 0, err)
        head = out[: out.find("## Turn 1 ")]
        self.assertRegex(head, r"> ⚠️ ⟦\w+⟧ _The first message here is linked to nothing, so the \d+ message\(s\) written before it")


class Round123(Base):
    """Round 123's findings."""

    def test_compaction_with_its_type_or_subtype_changed_keeps_what_came_before(self):
        # (only a fully wrong string, not a near miss, hid the compaction:
        # everything before it was dropped without a note)
        for name, old, new in (
            ("typeempty", '"type":"system"', '"type":""'),
            ("typebogus", '"type":"system"', '"type":"bogus"'),
            ("typesummary", '"type":"system"', '"type":"summary"'),
            ("subempty", '"subtype":"compact_boundary"', '"subtype":""'),
            ("subother", '"subtype":"compact_boundary"', '"subtype":"informational"'),
        ):
            s, want = layouts.build(["plain", "tool", "compact", "plain"], False)
            lines = s.jsonl()
            at = next(i for i, x in enumerate(lines) if '"compact_boundary"' in x)
            self.assertIn(old, lines[at], name)
            lines[at] = lines[at].replace(old, new, 1)
            out, err, code = self.run_tool(s.write(self.dir / name, lines))
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out, ["PRM0x", "RPL0a", "PRM1x", "RPL1c", "PRM3x", "RPL3a", "PRM4x", "RPL4z"]), (name, out))

    def test_rewind_to_start_before_a_compaction_is_noted(self):
        # (a compaction later on hid the note that messages were left out)
        s, _ = layouts.build(["plain", "tool", "rewind", "again", "compact", "plain"], False)
        lines = s.jsonl()
        at = next(i for i, x in enumerate(lines) if '"go on please"' in x and '"uuid"' in x)
        r = json.loads(lines[at])
        r["parentUuid"] = None
        lines[at] = json.dumps(r, separators=(",", ":"))
        out, err, code = self.run_tool(s.write(self.dir / "rw", lines))
        self.assertEqual(code, 0, err)
        self.assertIn("were left out", err)
        head = out[: out.find("## Turn 1 ")]
        self.assertRegex(head, r"> ⚠️ ⟦\w+⟧ _The first message here is linked to nothing, so the \d+ message\(s\) written before it")

    def test_last_reply_flagged_as_a_side_thread_is_kept(self):
        s, _ = layouts.build(["plain", "tool", "plain"], False)
        lines = s.jsonl()
        at = max(i for i, x in enumerate(lines) if '"type":"assistant"' in x)
        r = json.loads(lines[at])
        r["isSidechain"] = True
        lines[at] = json.dumps(r, separators=(",", ":"))
        out, err, code = self.run_tool(s.write(self.dir / "side", lines))
        self.assertEqual(code, 0, err)
        self.assertTrue(ordered(out, ["RPL0a", "RPL1c", "RPL2a", "RPL3z"]), out)

    def test_huge_result_of_one_line_repeated_is_quick(self):
        s = Session()
        s.prompt("PRMA show the log")
        s.call("toolu_1", "Bash", {"command": "cat big.log"})
        s.result("toolu_1", "line abcdefghij 0123456789 password=Zq8vLm2xRt9pWn4K\n" * 150000)
        s.reply("RPLA done")
        started = time.monotonic()
        out, err, code = self.run_tool(s.write(self.dir / "big"), "--tools", "full")
        self.assertEqual(code, 0, err)
        self.assertLess(time.monotonic() - started, 15)
        self.assertNotIn("Zq8vLm2xRt9pWn4K", out)
        self.assertIn("RPLA done", out)

    def test_text_whose_closing_quote_changed_in_place_is_shown_once(self):
        # (the string ran on into the next block: `see image#},{`; read as
        # different from its copy, it was shown twice and called lost)
        for kinds in (["image", "plain"], ["plain", "tool", "plain"]):
            s, _ = layouts.build(kinds, True)
            lines = s.jsonl()
            for n, x in enumerate(lines[:-1]):
                if not x.startswith('{"parentUuid"'):
                    continue
                for m in re.finditer(r'"text":"((?:PRM|RPL)[^"]*)"', x):
                    word = m.group(1).split()[0]
                    changed = lines[:]
                    changed[n] = x[: m.end() - 1] + "#" + x[m.end() :]
                    out, err, code = self.run_tool(s.write(self.dir / f"q{n}{word}", changed))
                    self.assertEqual(code, 0, err)
                    body = out[out.find("## Turn 1 ") :]
                    self.assertEqual(body.count(word), 1, (kinds, n, word, body))
                    self.assertNotIn("lost whole", err)


class Round124(Base):
    """Round 124's findings."""

    def test_message_relinked_to_another_that_exists_hides_nothing(self):
        # (a result, a reply or an interruption linked back to the first
        # prompt, or ahead to the last message, hid what lay between; a
        # prompt linked to another prompt likewise: a rewind never does that)
        for kinds in (["tool", "par", "intr", "plain"], ["par", "toolintr", "think", "plain"]):
            for pf in (True, False):
                s, want = layouts.build(kinds, pf)
                lines = s.jsonl()
                recs = [(i, json.loads(x)) for i, x in enumerate(lines) if x.startswith('{"parentUuid"')]
                first, last = recs[0][1]["uuid"], recs[-1][1]["uuid"]
                for n, (i, r) in enumerate(recs[1:], 1):
                    prompt = r["type"] == "user" and isinstance(r["message"]["content"], str)
                    after = recs[n + 1][1]["uuid"] if n + 1 < len(recs) else last
                    for k, target in enumerate((first, last, after)):
                        # (the one written next too: a parallel result linked
                        # to its sibling's result)
                        if (prompt and target != first) or r["uuid"] == target or (k == 2 and target == last):
                            continue
                        changed = lines[:]
                        changed[i] = json.dumps({**r, "parentUuid": target}, separators=(",", ":"))
                        where = f"{kinds[0]}{kinds[1]}{pf}{i}t{k}"
                        out, err, code = self.run_tool(s.write(self.dir / where, changed), "--tools", "full", "--thinking")
                        self.assertEqual(code, 0, err)
                        self.assertTrue(ordered(out[out.find("## Turn 1 ") :], want), (where, out))

    def test_parallel_result_relinked_to_its_siblings_result_keeps_its_place(self):
        # (each call in its own record, each result linked to its call: the
        # first result's link changed to the second result, written after it)
        s = Session()
        s.prompt("PA check both files")
        c1 = {"type": "text", "text": "PB reading both"}
        u1 = {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/w/a.py"}}
        u2 = {"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "/w/b.py"}}
        s.assistant(c1, u1, u2)
        s.last = s.lines[-2]["uuid"]
        r1 = s.result("t1", "PC first file")
        s.last = s.lines[-2]["uuid"]
        r2 = s.result("t2", "PD second file")
        s.copy("assistant", [c1, u1, u2])
        s.copy("user", [r1, r2])
        s.reply("PE both read")
        lines = s.jsonl()
        recs = [json.loads(x) for x in lines]
        first = next(i for i, r in enumerate(recs) if "PC first file" in json.dumps(r) and r["type"] == "user")
        second = next(i for i, r in enumerate(recs) if "PD second file" in json.dumps(r) and r["type"] == "user")
        self.assertEqual(second, first + 1)
        changed = lines[:]
        changed[first] = json.dumps({**recs[first], "parentUuid": recs[second]["uuid"]}, separators=(",", ":"))
        out, err, code = self.run_tool(s.write(self.dir / "sib", changed), "--tools", "full")
        self.assertEqual(code, 0, err)
        self.assertTrue(ordered(out[out.find("## Turn 1 ") :], ["PA check", "PB reading", "PC first", "PD second", "PE both"]), out)

    def test_writable_file_in_a_read_only_folder_is_written_in_place(self):
        s, _ = layouts.build(["plain", "plain"], True)
        path = s.write(self.dir / "src")
        folder = self.dir / "ro"
        folder.mkdir()
        target = folder / "out.md"
        target.write_text("old\n")
        folder.chmod(0o555)
        try:
            out, err, code = self.run_tool(path, "-o", str(target))
            self.assertEqual(code, 0, err)
            self.assertIn("RPL1a plain answer", target.read_text())
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["out.md"])
            out, err, code = self.run_tool(path, "-o", str(folder / "new.md"))
            self.assertEqual(code, 1)
        finally:
            folder.chmod(0o755)

    def test_rewound_turns_are_noted_when_the_new_branch_prompt_is_damaged(self):
        # (the first prompt after a rewind cut before its link ends, or lost
        # after a turn cut short: the turns the rewind left behind were shown
        # as live, with no note)
        for kinds in (["plain", "plain", "intr", "rewind", "plain"], ["plain", "plain", "toolintr", "rewind", "plain"], ["think", "plain", "rewind", "again"], ["plain", "tool", "rewind", "par", "plain"]):
            for pf in (True, False):
                s, want = layouts.build(kinds, pf)
                lines = s.jsonl()
                at = next(i for i, x in enumerate(lines) if x.startswith('{"parentUuid"') and '"role":"user","content":"' in x and json.loads(x)["parentUuid"] != json.loads(lines[i - 1 if not lines[i - 1].startswith('{"type":"api') else i - 2]).get("uuid") and i > 2)
                for name, changed in (("lost", lines[:at] + lines[at + 1 :]), ("cut", lines[:at] + [lines[at][:40]] + lines[at + 1 :])):
                    where = f"{kinds[2]}{kinds[3]}{pf}{name}"
                    out, err, code = self.run_tool(s.write(self.dir / where, changed), "--thinking")
                    self.assertEqual(code, 0, err)
                    body = out[out.find("## Turn 1 ") :]
                    if "PRM1x" in body:
                        self.assertIn("rewound before the next prompt", body, where)
        for kinds in (["plain", "intr", "plain"], ["plain", "toolintr", "plain"]):
            for pf in (True, False):
                s, _ = layouts.build(kinds, pf)
                lines = s.jsonl()
                at = max(i for i, x in enumerate(lines[:-1]) if '"PRM2x' in x and x.startswith('{"parentUuid"'))
                for name, changed in (("lost", lines[:at] + lines[at + 1 :]), ("cut", lines[:at] + [lines[at][:40]] + lines[at + 1 :])):
                    out, err, code = self.run_tool(s.write(self.dir / f"no{kinds[1]}{pf}{name}", changed))
                    self.assertEqual(code, 0, err)
                    self.assertNotIn("rewound before the next prompt", out, (kinds, pf, name))


class Round125(Base):
    """Round 125's findings."""

    def test_fragment_written_before_its_parent_does_not_move_the_record(self):
        # (a cut copy of a record, written above the message it follows: the
        # record stays where the whole one is, not above its own parent)
        for kinds in (["plain", "plain"], ["tool", "plain"], ["par", "plain"], ["tool", "rewind"]):
            for pf in (True, False):
                s, want = layouts.build(kinds, pf)
                lines = s.jsonl()
                recs = [j for j, x in enumerate(lines) if x.startswith('{"parentUuid"') and '"parentUuid":null' not in x]
                for j in recs:
                    for cut in (',"type":', ',"timestamp":'):
                        c = lines[j].index(cut)
                        for i in sorted({0, max(0, j - 3), max(0, j - 2)}):
                            changed = lines[:i] + [lines[j][:c]] + lines[i:]
                            where = f"{kinds[0]}{pf}{j}{i}{cut[2]}"
                            out, err, code = self.run_tool(s.write(self.dir / where, changed), "--tools", "full", "--thinking")
                            self.assertEqual(code, 0, err)
                            self.assertTrue(ordered(out[out.find("## Turn 1 ") :], want), (where, out))


    def test_fragment_of_a_rewinds_prompt_above_the_branch_it_left(self):
        # (a fragment of the prompt typed after a rewind, written just above
        # the abandoned branch's last message: the prompt is not moved up
        # past it, so the reply to the prompt stays the prompt's)
        for kinds in (["multi", "image", "againqueued", "rewind"], ["plain", "tool", "rewind"]):
            for pf in (True, False):
                s, want = layouts.build(kinds, pf)
                lines = s.jsonl()
                j = max(i for i, x in enumerate(lines) if x.startswith('{"parentUuid"') and '"PRM' in x and '"promptId"' in x)
                cut = lines[j][: lines[j].index(',"cwd"')]
                changed = lines[: j - 1] + [cut] + lines[j - 1 :]
                out, err, code = self.run_tool(s.write(self.dir / f"rw{len(kinds)}{pf}", changed), "--tools", "full", "--thinking")
                self.assertEqual(code, 0, err)
                self.assertTrue(ordered(out[out.find("## Turn 1 ") :], want), (kinds, pf, out))

    def test_notice_linked_to_nothing_between_turns_keeps_what_came_before(self):
        # (a turn's duration or a hook's run, its link nulled in place: the
        # turns before it stay; another notice linked to nothing is noted)
        for kind, extra in (
            ("system", {"subtype": "turn_duration", "durationMs": 1200}),
            ("attachment", {"attachment": {"type": "hook_success", "hookName": "Stop", "hookEvent": "Stop", "content": "", "exitCode": 0}}),
            ("system", {"subtype": "informational", "content": "note"}),
        ):
            s = Session()
            s.prompt("QA1 first prompt")
            s.reply("QA2 first reply")
            u = "00000000-0000-4000-8000-000000000700"
            s.lines.append({"parentUuid": None, "isSidechain": False, "type": kind, **extra, "timestamp": "2026-01-01T00:05:00.000Z", "uuid": u, "sessionId": s.sid})
            s.last = u
            s.prompt("QA3 second prompt")
            s.reply("QA4 second reply")
            out, err, code = self.run_tool(s.write(self.dir / f"null{kind}{extra.get('subtype', '')}"), "--tools", "full")
            self.assertEqual(code, 0, err)
            body = out[out.find("## Turn 1 ") :]
            if extra.get("subtype") == "informational":
                self.assertIn("left out", out, out)
                self.assertIn("left out", err)
            else:
                self.assertTrue(ordered(body, ["QA1", "QA2", "QA3", "QA4"]), body)

    def test_interrupted_reply_rebuilt_past_a_hook_and_a_slash_command(self):
        intr = {"type": "text", "text": "[Request interrupted by user]"}
        for hook in ("system", "attachment"):
            s = Session()
            s.prompt("QB1 explain the parser")
            a = s.reply("QB2 the parser works by")
            s.interrupt()
            u = "00000000-0000-4000-8000-000000000800"
            extra = {"subtype": "turn_duration", "durationMs": 9} if hook == "system" else {"attachment": {"type": "hook_success", "hookName": "Stop", "hookEvent": "Stop", "content": "", "exitCode": 0}}
            s.lines.append({"parentUuid": s.last, "isSidechain": False, "type": hook, **extra, "timestamp": "2026-01-01T00:05:00.000Z", "uuid": u, "sessionId": s.sid})
            s.last = u
            s._rec("user", {"role": "user", "content": "<command-name>/model</command-name>\n            <command-message>model</command-message>\n            <command-args>opus</command-args>"})
            s._rec("user", {"role": "user", "content": "<local-command-stdout>Set model to opus</local-command-stdout>"})
            s._rec("user", {"role": "user", "content": "QB3 go on but shorter"}, promptId="p")
            s.copy("user", [intr, {"type": "text", "text": "QB3 go on but shorter"}])
            s.copy("assistant", a)
            s.reply("QB4 short version")
            lines = [x for x in s.jsonl() if not ("QB2" in x and '"uuid"' in x)]
            out, err, code = self.run_tool(s.write(self.dir / f"hook{hook}", lines))
            self.assertEqual(code, 0, err)
            self.assertTrue(ordered(out[out.find("## Turn 1 ") :], ["QB1", "QB2", "QB3", "QB4"]), out)

    def test_long_session_is_exported_in_linear_time(self):
        # (four times the turns, about four times as long: a walk to the
        # session's start for each result took sixteen)
        took = {}
        for n in (2000, 8000):
            s = Session()
            s.prompt("QC1 start")
            for k in range(n):
                call = s.call(f"t{k}", "Bash", {"command": f"echo {k}"}, f"step {k}")
                r = s.result(f"t{k}", f"out {k}")
                s.copy("assistant", call)
                s.copy("user", [r])
            s.reply("QC2 end")
            path = s.write(self.dir / f"long{n}")
            began = time.monotonic()
            out, err, code = self.run_tool(path, "--tools", "none")
            took[n] = time.monotonic() - began
            self.assertEqual(code, 0, err)
            self.assertIn("QC2 end", out)
        self.assertLess(took[8000], 9 * took[2000], took)

    def test_cut_prompt_copy_at_the_end_is_noted(self):
        # (the last prompt lost, its copy, the file's last line, cut before
        # its text: what was sent after the interruption is noted as lost)
        s, _ = layouts.build(["par", "intr"], False, final_reply=False)
        lines = s.jsonl()
        prompt = max(i for i, x in enumerate(lines) if '"PRM2x' in x and x.startswith('{"parentUuid"'))
        self.assertEqual(lines[-1][:26], '{"type":"api-request-blob"')
        changed = lines[:prompt] + lines[prompt + 1 : -1] + [lines[-1][: lines[-1].index("[Request interrupted") + 40]]
        out, err, code = self.run_tool(s.write(self.dir / "cutend", changed))
        self.assertEqual(code, 0, err)
        self.assertIn("cut off as it was written", out)
        self.assertIn("is cut off", err)
        out, err, code = self.run_tool(s.write(self.dir / "whole", lines))
        self.assertNotIn("cut off", out + err)


class Round126(Base):
    """Round 126's findings."""

    def test_unwritable_output_folder_is_reported_before_the_transcript_is_read(self):
        s, _ = layouts.build(["plain", "plain"], True)
        path = s.write(self.dir / "src")
        folder = self.dir / "ro"
        folder.mkdir()
        folder.chmod(0o555)
        path.chmod(0o000)
        try:
            for target in (folder / "new.md", folder, folder / "sub" / "new.md"):
                out, err, code = self.run_tool(path, "-o", str(target))
                self.assertEqual(code, 1)
                self.assertIn("Permission denied", err)
                self.assertIn("Cannot write", err)
        finally:
            path.chmod(0o600)
            folder.chmod(0o755)


class Version(unittest.TestCase):
    def test_version_flag_prints_the_release(self):
        for flag in ("--version", "-V"):
            r = subprocess.run([sys.executable, "-B", str(session.TOOL), flag], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertRegex(r.stdout.strip(), r"^claude-export \d+\.\d+\.\d+$")
