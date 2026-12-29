"""Sessions built from a list of turn kinds, each kind a way Claude Code
writes a turn and its copies; and the words the export should show, in order."""

from session import Session

INTR = {"type": "text", "text": "[Request interrupted by user]"}
INTR_TOOL = "[Request interrupted by user for tool use]"
KINDS = ["plain", "tool", "par", "intr", "thintr", "toolintr", "queued", "compact", "rewind", "again", "multi", "image", "think", "reject", "twocall", "againqueued", "doc", "againtool", "againpar"]


def T(t):
    return {"type": "text", "text": t}


def build(kinds, pf, final_reply=True):
    """kinds: the turns, then a final prompt and reply; pf: each reply's copy
    written after the next prompt's (else before it)."""
    s, prev, before, want = Session(), None, [], []
    branch_points = []
    for n, k in enumerate([*kinds, "final"]):
        if k == "compact":
            u = f"00000000-0000-4000-8000-{900 + n:012d}"
            s.lines.append({"parentUuid": None, "logicalParentUuid": s.last, "isSidechain": False, "type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
                            "uuid": u, "timestamp": "2026-01-01T01:00:00.000Z", "sessionId": s.sid, "compactMetadata": {"trigger": "auto"}})
            s.last = u
            txt = f"This session is being continued from a previous conversation that ran out of context. The summary below covers it.\n\nSUMMARY{n}x"
            s._rec("user", {"role": "user", "content": txt}, isCompactSummary=True)
            s.copy("user", [T(txt)])
            prev, before = None, []
            continue
        if k == "rewind":
            if len(branch_points) < 2:
                continue
            s.last = branch_points[0][0]
            # the abandoned branch's content stays in the file; drop it from want
            del want[branch_points[0][1]:]
            prev, before = None, []
            branch_points = []
            continue
        p = "go on please" if k in ("again", "againtool", "againpar") else f"PRM{n}x ask about step {n}"
        pc = p
        if k == "doc":
            content = [T(p), {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "JVBERi0xLjQK"}, "title": f"DOC{n}d.pdf"}]
            s._rec("user", {"role": "user", "content": content}, promptId="p")
            copyc = [*before, *content]
        elif k == "image":
            content = [T(p), {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}]
            s._rec("user", {"role": "user", "content": content}, promptId="p")
            copyc = [*before, *content]
        else:
            s._rec("user", {"role": "user", "content": p}, promptId="p")
            copyc = [*before, T(p)]
        if prev is not None and not pf:
            s.copy("assistant", prev)
        s.copy("user", copyc)
        if prev is not None and pf:
            s.copy("assistant", prev)
        want.append(p)
        if k == "doc":
            want.append(f"DOC{n}d.pdf")
        before = []
        if k == "final":
            if final_reply:
                s.reply(f"RPL{n}z the end")
                want.append(f"RPL{n}z the end")
            break
        if k in ("plain", "again", "image", "doc"):
            prev = s.reply(f"RPL{n}a plain answer")
            want.append(f"RPL{n}a plain answer")
        elif k == "multi":
            a = s.reply(f"RPLA{n}m first part")
            b = s.reply(f"RPLB{n}m second part")
            s.lines[-1]["message"]["id"] = s.lines[-2]["message"]["id"] = f"msg_multi{n}"
            prev = a + b
            want += [f"RPLA{n}m first part", f"RPLB{n}m second part"]
        elif k == "think":
            prev = s.assistant({"type": "thinking", "thinking": f"THK{n}t pondering", "signature": "sig"}, T(f"RPL{n}t thought answer"))
            want += [f"THK{n}t pondering", f"RPL{n}t thought answer"]
        elif k in ("tool", "againtool"):
            c = s.call(f"toolu_{n}", "Bash", {"command": f"echo CMD{n}c"}, f"TXT{n}c running")
            r = s.result(f"toolu_{n}", f"OUT{n}c result")
            s.copy("assistant", c)
            s.copy("user", [r])
            prev = s.reply(f"RPL{n}c done")
            want += [f"TXT{n}c running", f"CMD{n}c", f"OUT{n}c result", f"RPL{n}c done"]
        elif k == "twocall":
            c = s.call(f"toolu_{n}a", "Bash", {"command": f"echo CMDA{n}w"})
            r = s.result(f"toolu_{n}a", f"OUTA{n}w result")
            s.copy("assistant", c)
            s.copy("user", [r])
            c2 = s.call(f"toolu_{n}b", "Bash", {"command": f"echo CMDB{n}w"}, f"TXT{n}w again")
            r2 = s.result(f"toolu_{n}b", f"OUTB{n}w result")
            s.copy("assistant", c2)
            s.copy("user", [r2])
            prev = s.reply(f"RPL{n}w done")
            want += [f"CMDA{n}w", f"OUTA{n}w result", f"TXT{n}w again", f"CMDB{n}w", f"OUTB{n}w result", f"RPL{n}w done"]
        elif k in ("par", "againpar"):
            b = [T(f"TXT{n}p reading"), {"type": "tool_use", "id": f"toolu_{n}a", "name": "Read", "input": {"file_path": f"/f/A{n}p"}},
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
            before = [INTR]
            want.append(f"RPL{n}i partial cut")
        elif k == "thintr":
            prev = s.assistant({"type": "thinking", "thinking": f"THK{n}u musing", "signature": "sig"}, T(f"RPL{n}u half said"))
            s.interrupt()
            before = [INTR]
            want += [f"THK{n}u musing", f"RPL{n}u half said"]
        elif k == "toolintr":
            c = s.call(f"toolu_{n}", "Bash", {"command": f"sleep CMD{n}k"}, f"TXT{n}k waiting")
            r = s.result(f"toolu_{n}", INTR_TOOL, err=True)
            s.interrupt()
            prev = c
            before = [r, INTR]
            want += [f"TXT{n}k waiting", f"CMD{n}k"]
        elif k == "reject":
            c = s.call(f"toolu_{n}", "Bash", {"command": f"rm CMD{n}r"}, f"TXT{n}r deleting")
            r = s.result(f"toolu_{n}", "The user doesn't want to proceed with this tool use. The tool use was rejected.", err=True)
            s.interrupt()
            prev = c
            before = [r, INTR]
            want += [f"TXT{n}r deleting", f"CMD{n}r"]
        elif k in ("queued", "againqueued"):
            qt = "go on please" if k == "againqueued" else f"QUEUED{n}q extra"
            c = s.call(f"toolu_{n}", "Bash", {"command": f"echo CMD{n}q"})
            res = s.result(f"toolu_{n}", f"OUT{n}q result")
            r = s._rec("attachment", None)
            att = {"type": "queued_command", "prompt": qt, "origin": {"kind": "human"}}
            s.lines[-1] = {("attachment" if kk == "message" else kk): (att if kk == "message" else v) for kk, v in r.items()}
            s.copy("assistant", c)
            s.copy("user", [res, T(f"<system-reminder>\nThe user sent a new message while you were working:\n{qt}\n\nThis is how Claude Code surfaces a message sent mid-turn.\n</system-reminder>")])
            prev = s.reply(f"RPL{n}q done")
            want += [f"CMD{n}q", f"OUT{n}q result", qt, f"RPL{n}q done"]
        if not before:
            branch_points.append((s.last, len(want)))  # (where a later rewind returns to)
    return s, want
