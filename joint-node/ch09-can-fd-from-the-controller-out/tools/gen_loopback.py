#!/usr/bin/env python3
"""The internal loopback experiment, as a reference and as vectors.

    python tools/gen_loopback.py            # write the vectors
    python tools/gen_loopback.py --check    # regenerate in memory and compare
    python tools/gen_loopback.py --table    # the chapter's table

src/bus/loopback.c is the one that ships. This is the reference, and the model
below is the first one in this chapter that BEHAVES LIKE A CONTROLLER rather
than like a register file: when the add request is written it takes the element
that was filled, waits a stated number of polls, and delivers it into the
receive FIFO, advancing the fill level and the put index.

That matters because the experiment's own verdict depends on timing it cannot
control. A loopback that has not come back yet and a loopback that never will
are the same thing to a single read of the status register, which is why the
poll is bounded and why the bound is tested rather than assumed.

NINE REASONS AND SEVEN FIELDS, and every one of the nine is reached by a case.
The most instructive is the FORMAT mismatch: the model delivers the same
identifier in the other identifier format, which element.h warns are different
frames on the wire. A comparison that checks identifiers and payload bytes and
not the format reports that as a success.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gen_bt_vectors as bt                                       # noqa: E402
import gen_element as el                                         # noqa: E402
import gen_fifo as ff                                            # noqa: E402
import gen_initplan as ip                                        # noqa: E402
import gen_msgaddr as ma                                         # noqa: E402
import gen_msgram as mr                                          # noqa: E402
import gen_planrun as pr                                         # noqa: E402
import gen_txrx as tx                                            # noqa: E402

HERE = Path(__file__).resolve().parent.parent
VECTORS_JSON = HERE / "test" / "vectors_loopback.json"
VECTORS_H = HERE / "test" / "vectors_loopback.h"

REG = ip.REG
WORD = mr.WORD
ELEM_WORDS = tx.ELEM_WORDS
RAM_BASE = tx.RAM_BASE

# The configuration the chapter's own node uses, and one that cannot be solved.
CFG_OK = {"kernel_hz": 8_000_000, "bitrate": 500_000,
          "want_sp_permille": 800, "mode": "loopback internal",
          "one_shot": False}
# A bit rate that 8 MHz cannot divide into a whole number of time quanta, so
# the timing refuses and the plan with it. Checked below rather than asserted:
# a "cannot be solved" case that turns out to be solvable would quietly become
# a second successful bring-up.
CFG_UNSOLVABLE = dict(CFG_OK, bitrate=333_333)

POLL_LIMIT = 4

WHYS = [
    "ok", "bad-args", "indistinguishable-frame", "plan", "bringup", "send",
    "nothing-arrived", "receive", "mismatch",
]

FIELDS = ["none", "identifier", "format", "length", "payload", "fd", "brs"]


class Model:
    """A controller, not a register file.

    Two address spaces, because the plan and the transfer path reach the
    message memory differently and both have to work against one model:

      * registers by their own offset, which is what every plan step uses;
      * message memory by its offset from the base, which is what the plan's
        clear range uses, while txrx.c passes an ABSOLUTE address. The split in
        read and write below is where those two meet, and getting it wrong
        would make the clear and the transfer disagree about which words they
        touched.
    """

    def __init__(self, scenario, layout, tx_free=8, deliver_after=0,
                 deliver=None):
        self.scenario = scenario
        self.layout = layout
        self.mem = {REG["ENDN"]: 0x87654321,
                    REG["CCCR"]: ip.CCCR["INIT"]}
        self.ram = {}
        if scenario == "bringup stops at endn":
            self.mem[REG["ENDN"]] = 0x12345678
        # The transmit queue, synthesised on every read of TXFQS.
        self.tx_free = tx_free
        self.tx_get = 0
        self.tx_put = 0
        # The receive queue, likewise.
        self.rx_fill = 0
        self.rx_get = 0
        self.rx_put = 0
        # What the add request handed over, and how many polls it waits.
        self.pending = None
        self.deliver_after = deliver_after
        # How the delivered element is altered, if at all. A function of the
        # words that were sent, so a scenario says what the controller gives
        # back rather than patching a stored copy.
        self.deliver = deliver
        self.log = []

    # ------------------------------------------------------------ accessors
    def _is_ram(self, at):
        return at >= RAM_BASE

    def read(self, at):
        if at == REG["TXFQS"]:
            v = ff.tx_word(free=self.tx_free, get=self.tx_get,
                           put=self.tx_put, full=(self.tx_free == 0))
        elif at == REG["RXF0S"]:
            self._maybe_deliver()
            v = ff.rx_word(fill=self.rx_fill, get=self.rx_get,
                           put=self.rx_put)
        elif self._is_ram(at):
            v = self.ram.get(at - RAM_BASE, 0)
        else:
            v = self.mem.get(at, 0)
        self.log.append({"kind": "read", "at": at, "value": v})
        return v

    def write(self, at, value):
        self.log.append({"kind": "write", "at": at, "value": value})
        if at in (REG["TXFQS"], REG["RXF0S"]):
            return                      # read-only on the part
        if at == REG["TXBAR"]:
            self._launch(value)
            return
        if at == REG["RXF0A"]:
            self._release(value)
            return
        if self._is_ram(at):
            self.ram[at - RAM_BASE] = value
            return
        if at == REG["CCCR"]:
            value &= ~pr.VOLATILE
        self.mem[at] = value

    def clear_ram(self, start, end):
        """RELATIVE to the message memory base, which is what the plan's step
        five passes and what fdcan_mmio.c checks against its own size."""
        self.log.append({"kind": "clear", "at": start, "value": end})
        if end <= start or (start % WORD) or (end % WORD):
            return False
        for off in range(start, end, WORD):
            self.ram[off] = 0
        return True

    # ------------------------------------------------------- the controller
    def _launch(self, mask):
        """Take the element the add request names and hold it."""
        index = None
        for i in range(32):
            if mask == (1 << i):
                index = i
                break
        if index is None:
            return                      # a mask naming none or several
        addr = ma.address_of(self.layout, "tx_buffers", index, RAM_BASE)
        if addr is None:
            return
        off = addr - RAM_BASE
        words = [self.ram.get(off + i * WORD, 0) for i in range(ELEM_WORDS)]
        self.pending = self.deliver(words) if self.deliver else words
        self.tx_free = max(0, self.tx_free - 1)
        self.tx_put = (self.tx_put + 1) % max(1, self.layout["tx_buffers"])

    def _maybe_deliver(self):
        if self.pending is None:
            return
        if self.deliver_after > 0:
            self.deliver_after -= 1
            return
        count = self.layout.get("rx_fifo0", 0)
        if count == 0:
            return
        addr = ma.address_of(self.layout, "rx_fifo0", self.rx_put, RAM_BASE)
        if addr is None:
            return
        off = addr - RAM_BASE
        for i, w in enumerate(self.pending):
            self.ram[off + i * WORD] = w
        self.rx_put = (self.rx_put + 1) % count
        self.rx_fill += 1
        self.pending = None

    def _release(self, index):
        count = self.layout.get("rx_fifo0", 0) or 1
        if self.rx_fill > 0:
            self.rx_fill -= 1
        self.rx_get = (index + 1) % count


def run(cfg, layout, model, frame, extended=False, marker=0,
        ram_base=RAM_BASE, poll_limit=POLL_LIMIT, io_ok=True):
    """The reference experiment. Mirrors src/bus/loopback.c step for step."""
    out = {"steps": 0, "polls": 0, "field": "none", "why": "ok", "ok": False,
           "run_step": 0, "run_ok": False, "run_name": "",
           "sent_why": "ok", "got_why": "ok", "back": None,
           "back_extended": False, "nbtp": 0,
           "sample_point_permille": 0, "tq_per_bit": 0,
           "kernel_hz": cfg["kernel_hz"] if cfg else 0}

    if cfg is None or layout is None or frame is None or not io_ok:
        out["why"] = "bad-args"
        return out
    if poll_limit == 0:
        out["why"] = "bad-args"
        return out
    if not distinguishes(frame, extended):
        out["why"] = "indistinguishable-frame"
        return out

    steps, timing = ip.plan(cfg, layout)
    if steps is None:
        out["why"] = "plan"
        return out
    out["steps"] = len(steps)
    # The REGISTER WORD and the sample point, which is what makes a printed
    # timing checkable: 0x04000B02 alone cannot tell 500 kbit/s from 250.
    out["nbtp"] = bt.pack_nbtp(timing) or 0
    out["sample_point_permille"] = timing["sample_point_permille"]
    out["tq_per_bit"] = timing["tq_per_bit"]

    res = pr.run(steps, model)
    out["run_step"] = res["step"]
    out["run_ok"] = res["ok"]
    out["run_name"] = res["name"]
    if not res["ok"]:
        out["why"] = "bringup"
        return out

    sent = tx.send(model, layout, frame, extended=extended, marker=marker,
                   ram_base=ram_base)
    out["sent_why"] = sent["why"]
    if not sent["ok"]:
        out["why"] = "send"
        return out

    got = None
    while out["polls"] < poll_limit:
        out["polls"] += 1
        got = tx.receive(model, layout, ram_base=ram_base)
        out["got_why"] = got["why"]
        if got["ok"]:
            break
        if got["why"] != "queue-empty":
            out["why"] = "receive"
            return out
    if got is None or not got["ok"]:
        out["why"] = "nothing-arrived"
        return out

    back = got["frame"]
    out["back"] = back
    out["back_extended"] = back["extended"]
    out["field"] = first_difference(frame, extended, back)
    if out["field"] != "none":
        out["why"] = "mismatch"
        return out
    out["ok"] = True
    return out


def distinguishes(frame, extended):
    """False only for the frame that eighteen zero words also parse as."""
    if frame["id"] != 0:
        return True
    if len(frame["data"]) != 0:
        return True
    return bool(frame["fd"] or frame["brs"] or extended)


def first_difference(sent, sent_ext, back):
    if sent["id"] != back["id"]:
        return "identifier"
    if sent_ext != back["extended"]:
        return "format"
    if sent["fd"] != back["fd"]:
        return "fd"
    if sent["fd"] and back["fd"] and sent["brs"] != back["brs"]:
        return "brs"
    if len(sent["data"]) != back["len"]:
        return "length"
    if list(sent["data"]) != back["data"]:
        return "payload"
    return "none"


def build():
    layout = dict(mr.LAYOUT)
    f8 = tx.frame(0x123, range(8))
    fd64 = tx.frame(0x7A, range(64), fd=True, brs=True)
    fext = tx.frame(0x12345, range(4))
    fzero = tx.frame(0, [])

    def swap_format(words):
        """Deliver the same identifier in the OTHER format. The one mutation
        that a comparison of identifiers and bytes alone calls a success."""
        parsed = el.parse_rx(words)
        assert parsed is not None
        out = el.build_tx(parsed["id"], parsed["data"], parsed["fd"],
                          parsed["brs"], extended=not parsed["extended"])
        assert out is not None
        return out

    def bend_payload(words):
        out = list(words)
        out[2] ^= 0x01                  # one bit of the first payload word
        return out

    def remote(words):
        out = list(words)
        out[0] |= el.W0_RTR
        return out

    def shorten(words):
        parsed = el.parse_rx(words)
        assert parsed is not None and parsed["len"] > 4
        out = el.build_tx(parsed["id"], parsed["data"][:4], parsed["fd"],
                          parsed["brs"], extended=parsed["extended"])
        assert out is not None
        return out

    specs = [
        dict(name="loops back at once", frm=f8, after=0, expect="ok"),
        dict(name="loops back on the second poll", frm=f8, after=1,
             expect="ok"),
        dict(name="loops back on the last poll", frm=f8, after=3,
             expect="ok"),
        dict(name="fd 64 bytes loops back", frm=fd64, after=1, expect="ok"),
        dict(name="extended loops back", frm=fext, ext=True, after=1,
             expect="ok"),
        dict(name="nothing arrives", frm=f8, after=99,
             expect="nothing-arrived"),
        dict(name="bringup stops at endn", frm=f8, after=0,
             expect="bringup"),
        dict(name="plan refused", frm=f8, cfg=CFG_UNSOLVABLE, after=0,
             expect="plan"),
        dict(name="transmit queue full", frm=f8, tx_free=0, after=0,
             expect="send"),
        dict(name="a remote frame comes back", frm=f8, after=0,
             deliver=remote, expect="receive"),
        dict(name="the payload changed", frm=f8, after=0,
             deliver=bend_payload, expect="mismatch", field="payload"),
        dict(name="the format changed", frm=f8, after=0,
             deliver=swap_format, expect="mismatch", field="format"),
        dict(name="the frame came back short", frm=f8, after=0,
             deliver=shorten, expect="mismatch", field="length"),
        dict(name="the empty frame", frm=fzero, after=0,
             expect="indistinguishable-frame"),
        dict(name="no poll bound", frm=f8, after=0, poll_limit=0,
             expect="bad-args"),
        dict(name="unusable io", frm=f8, after=0, io_ok=False,
             expect="bad-args"),
    ]

    cases = []
    for s in specs:
        cfg = s.get("cfg", CFG_OK)
        m = Model(s["name"], layout, tx_free=s.get("tx_free", 8),
                  deliver_after=s["after"], deliver=s.get("deliver"))
        r = run(cfg, layout, m, s["frm"], extended=s.get("ext", False),
                marker=s.get("marker", 0),
                poll_limit=s.get("poll_limit", POLL_LIMIT),
                io_ok=s.get("io_ok", True))
        got = "ok" if r["ok"] else r["why"]
        if got != s["expect"]:
            raise SystemExit(f'{s["name"]}: expected {s["expect"]!r} and got '
                             f'{got!r}; the case does not measure what its '
                             f'name says')
        if "field" in s and r["field"] != s["field"]:
            raise SystemExit(f'{s["name"]}: expected the {s["field"]!r} field '
                             f'to differ and got {r["field"]!r}')
        cases.append({
            "name": s["name"],
            "asked": {"cfg": cfg, "frame": s["frm"],
                      "extended": s.get("ext", False),
                      "marker": s.get("marker", 0),
                      "deliver_after": s["after"],
                      "tx_free": s.get("tx_free", 8),
                      "poll_limit": s.get("poll_limit", POLL_LIMIT),
                      "io_ok": s.get("io_ok", True),
                      "mutation": s.get("deliver").__name__
                                  if s.get("deliver") else None},
            "result": r,
            "accesses": len(m.log),
        })

    return {
        "note": "the internal loopback: bring up, send to self, prove it came back",
        "ram_base": RAM_BASE,
        "poll_limit": POLL_LIMIT,
        "whys": WHYS,
        "fields": FIELDS,
        "cases": cases,
    }


def as_header(doc):
    out = ["/* Generated by tools/gen_loopback.py. Do not edit. */",
           "#ifndef JOINT_VECTORS_LOOPBACK_H",
           "#define JOINT_VECTORS_LOOPBACK_H",
           "",
           "#include <stdbool.h>",
           "#include <stdint.h>",
           "",
           f"#define LB_V_RAM_BASE 0x{doc['ram_base']:08X}u",
           f"#define LB_V_POLL_LIMIT {doc['poll_limit']}u",
           f"#define LB_V_CASES {len(doc['cases'])}u",
           ""]
    out.append("/* The reasons and the fields, by position, so the two C enums")
    out.append(" * can be compared against these lists rather than against a")
    out.append(" * second copy of them. */")
    out.append("static const char *const lb_v_whys[] = {")
    out += [f'    "{w}",' for w in doc["whys"]]
    out.append("};")
    out.append("")
    out.append("static const char *const lb_v_fields[] = {")
    out += [f'    "{f}",' for f in doc["fields"]]
    out.append("};")
    out.append("")
    out.append("typedef struct {")
    out.append("    const char *name;")
    out.append("    /* asked */")
    out.append("    uint32_t    kernel_hz;")
    out.append("    uint32_t    bitrate;")
    out.append("    uint32_t    want_sp_permille;")
    out.append("    uint32_t    id;")
    out.append("    uint32_t    len;")
    out.append("    uint8_t     data[64];")
    out.append("    bool        fd, brs, extended;")
    out.append("    uint32_t    marker;")
    out.append("    uint32_t    deliver_after;")
    out.append("    uint32_t    tx_free;")
    out.append("    uint32_t    poll_limit;")
    out.append("    bool        io_ok;")
    out.append("    const char *mutation;   /* NULL when none */")
    out.append("    /* expected */")
    out.append("    uint32_t    kernel_hz_reported;")
    out.append("    uint32_t    steps;")
    out.append("    uint32_t    polls;")
    out.append("    const char *field;")
    out.append("    const char *why;")
    out.append("    bool        ok;")
    out.append("} lb_v_case_t;")
    out.append("")
    out.append("static const lb_v_case_t lb_v_cases[LB_V_CASES] = {")
    for c in doc["cases"]:
        a, r = c["asked"], c["result"]
        f = a["frame"]
        out.append("    {")
        out.append(f'        .name = "{c["name"]}",')
        out.append(f'        .kernel_hz = {a["cfg"]["kernel_hz"]}u,')
        out.append(f'        .bitrate = {a["cfg"]["bitrate"]}u,')
        out.append(f'        .want_sp_permille = '
                   f'{a["cfg"]["want_sp_permille"]}u,')
        out.append(f'        .id = 0x{f["id"]:X}u,')
        out.append(f'        .len = {len(f["data"])}u,')
        if f["data"]:
            out.append("        .data = { "
                       + ", ".join(f"0x{b:02X}u" for b in f["data"]) + " },")
        out.append(f'        .fd = {"true" if f["fd"] else "false"},')
        out.append(f'        .brs = {"true" if f["brs"] else "false"},')
        out.append(f'        .extended = '
                   f'{"true" if a["extended"] else "false"},')
        out.append(f'        .marker = {a["marker"]}u,')
        out.append(f'        .deliver_after = {a["deliver_after"]}u,')
        out.append(f'        .tx_free = {a["tx_free"]}u,')
        out.append(f'        .poll_limit = {a["poll_limit"]}u,')
        out.append(f'        .io_ok = {"true" if a["io_ok"] else "false"},')
        out.append(f'        .mutation = '
                   + (f'"{a["mutation"]}",' if a["mutation"] else "0,"))
        out.append(f'        .kernel_hz_reported = {r["kernel_hz"]}u,')
        out.append(f'        .steps = {r["steps"]}u,')
        out.append(f'        .polls = {r["polls"]}u,')
        out.append(f'        .field = "{r["field"]}",')
        out.append(f'        .why = "{"ok" if r["ok"] else r["why"]}",')
        out.append(f'        .ok = {"true" if r["ok"] else "false"},')
        out.append("    },")
    out.append("};")
    out.append("")
    out.append("#endif /* JOINT_VECTORS_LOOPBACK_H */")
    return "\n".join(out) + "\n"


def table(doc):
    rows = ["| Case | Polls | Outcome | Field | Accesses |",
            "| --- | --- | --- | --- | --- |"]
    for c in doc["cases"]:
        r = c["result"]
        rows.append(f'| {c["name"]} | {r["polls"]} | '
                    f'{"ok" if r["ok"] else r["why"]} | {r["field"]} | '
                    f'{c["accesses"]} |')
    return "\n".join(rows)


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--table", action="store_true")
    a = ap.parse_args(argv)

    doc = build()
    js = json.dumps(doc, indent=2) + "\n"
    hd = as_header(doc)

    if a.table:
        print(table(doc))
        return 0

    produced = {("ok" if c["result"]["ok"] else c["result"]["why"])
                for c in doc["cases"]}
    for w in WHYS:
        if w not in produced:
            print(f"reason '{w}' is declared and no case produces it; this "
                  f"module excuses none, so add a case that reaches it")
            return 1

    # A successful loopback must have polled at least once and at most the
    # bound, and an unsuccessful one must not report a frame that matched.
    for c in doc["cases"]:
        r = c["result"]
        if r["ok"] and not (1 <= r["polls"] <= doc["poll_limit"]):
            print(f'{c["name"]}: {r["polls"]} polls against a bound of '
                  f'{doc["poll_limit"]}')
            return 1
        if r["ok"] and r["field"] != "none":
            print(f'{c["name"]}: reported ok with the {r["field"]} field '
                  f"differing")
            return 1
        if r["why"] == "nothing-arrived" and r["polls"] != doc["poll_limit"]:
            print(f'{c["name"]}: gave up after {r["polls"]} polls rather than '
                  f'at the bound of {doc["poll_limit"]}')
            return 1

    if a.check:
        bad = 0
        for path, want in ((VECTORS_JSON, js), (VECTORS_H, hd)):
            if not path.exists():
                print(f"{path.name} does not exist; run this without --check")
                bad = 1
            elif path.read_text(encoding="utf-8") != want:
                print(f"{path.name} differs from what the generator produces")
                bad = 1
        if bad:
            return 1
        ok = sum(1 for c in doc["cases"] if c["result"]["ok"])
        print(f"loopback vectors match the generator ({len(doc['cases'])} "
              f"experiments, {ok} of them complete a round trip, "
              f"{len(doc['cases']) - ok} refused, all {len(WHYS)} reasons "
              f"reached)")
        return 0

    VECTORS_JSON.write_text(js, encoding="utf-8")
    VECTORS_H.write_text(hd, encoding="utf-8")
    print(f"wrote {VECTORS_JSON.name} and {VECTORS_H.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
