#!/usr/bin/env python3
"""The transfer path, as a reference and as vectors.

    python tools/gen_txrx.py            # write the vectors
    python tools/gen_txrx.py --check    # regenerate in memory and compare
    python tools/gen_txrx.py --table    # the chapter's table

src/bus/txrx.c is the one that ships. This exists so the two can be compared
against ONE ACCESS LOG rather than against each other's return values, which is
the only comparison that catches the failure this module is about.

WHY A LOG AND NOT A RETURN VALUE. Every rule txrx.c obeys is a rule about the
ORDER of accesses, and none of them changes what it returns:

  * a receive that writes the acknowledge BEFORE reading the element returns
    exactly the same frame on a quiet bus, and corrupts frames on a busy one;
  * a send that writes the add request before the words returns true and
    transmits whatever the element held before;
  * a send that composes the request mask after filling the element returns the
    same refusal and leaves a frame behind that nothing will ever send.

So the vectors carry the sequence of reads and writes with their addresses and
values, and a mismatch names the access rather than the outcome.

ELEVEN OF THE TWELVE REFUSALS ARE REACHED HERE. The twelfth, `encode`, is
excused in writing below, and the generator refuses to emit anything if that
bookkeeping is wrong in either direction: a refusal neither reached nor excused
fails, and an excuse for one that is reached fails too.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gen_element as el                                         # noqa: E402
import gen_fifo as ff                                            # noqa: E402
import gen_frame_vectors as fr                                   # noqa: E402
import gen_initplan as ip                                        # noqa: E402
import gen_msgaddr as ma                                         # noqa: E402
import gen_msgram as mr                                          # noqa: E402

HERE = Path(__file__).resolve().parent.parent
VECTORS_JSON = HERE / "test" / "vectors_txrx.json"
VECTORS_H = HERE / "test" / "vectors_txrx.h"

REG = ip.REG

# The element in this chapter's layout: two header words and sixteen of
# payload, read out of the layout's own table rather than typed. The two
# sections this module touches must agree on it, because one buffer of
# ELEM_WORDS words is used for both directions, and a layout where they
# differed would overflow that buffer in one of the two.
WORD = mr.WORD
ELEM_WORDS = mr.ELEMENT_BYTES["tx_buffers"] // WORD
assert mr.ELEMENT_BYTES["rx_fifo0"] == mr.ELEMENT_BYTES["tx_buffers"], (
    "the transmit and receive elements are different sizes in this layout, so "
    "one buffer cannot serve both directions")

# The message memory base this chapter uses, which is a number the layout is
# relative to and not an address anything here dereferences.
RAM_BASE = 0x4000B400

# Every reason the module can give, in the order the C enum declares them, so
# the generated header can be compared against the enum by position as well as
# by name.
WHYS = [
    "ok", "bad-args", "layout", "status-disagrees", "queue-full",
    "queue-empty", "address", "frame", "too-big", "read-back", "parse",
    "encode",
]

# A refusal no scenario reaches, with the reason it cannot be reached. The
# reason is part of the vectors, so it travels with them and is read by anybody
# who wonders why the count is eleven and not twelve.
UNREACHABLE_BECAUSE = {
    "encode": (
        "By the time txrx.c asks fifo.c to compose a request mask or an "
        "acknowledge index, the inputs that would make either refuse are "
        "already excluded. A transmit index came out of a status word that "
        "fifo_tx_parse checked against the register's own width, and an "
        "acknowledge of one element follows an fifo_rx_at that already proved "
        "the fill level is at least one. The check stays because it is the "
        "guard that catches the next person who moves the composition earlier "
        "or drops the parse, which is precisely the change that would make it "
        "reachable."
    ),
}


class Model:
    """Registers and message memory, with one named defect per scenario.

    Deliberately dull, and specified here so the C test can implement the same
    one rather than something similar.
    """

    def __init__(self, scenario, rx_status=0, tx_status=0, rx_element=None,
                 corrupt_at=None, rx_element_at=None):
        self.scenario = scenario
        # THE ADDRESS THAT DOES NOT TAKE A WRITE, named by the caller rather
        # than derived from an alignment. A first version of this model picked
        # the word by arithmetic on the offset and the element size, and the
        # arithmetic missed: the transmit section starts at 1856, so the
        # condition never matched any word of the element and the read-back
        # refusal went unreached. The generator caught that, which is what the
        # reachability check is for, and the remedy is that a defect is now
        # SAID rather than computed.
        self.corrupt_at = corrupt_at
        self.reg = {}
        self.ram = {}
        self.reg[REG["TXFQS"]] = tx_status
        self.reg[REG["RXF0S"]] = rx_status
        # WHERE THE ELEMENT IS PUT IS SAID, NOT ASSUMED TO BE ELEMENT ZERO.
        # The first version always placed it at receive element 0, so the case
        # that receives from get index 5 read eighteen zero words instead. It
        # still reported `ok`, because a zero header is a legal empty classic
        # frame with identifier 0, so the case measured the address arithmetic
        # and the access order and nothing about the payload. An outcome check
        # cannot catch that; only comparing the frame that comes back against
        # the frame that was put in can, which test_txrx.py now does.
        self.element_at = rx_element_at
        if rx_element is not None:
            assert rx_element_at is not None, (
                "an element with no address is a case that reads zeroes")
            for i, w in enumerate(rx_element):
                self.ram[rx_element_at + i * WORD] = w
        self.log = []

    def read(self, at):
        v = self.reg.get(at, self.ram.get(at, 0))
        self.log.append({"kind": "read", "at": at, "value": v})
        return v

    def write(self, at, value):
        self.log.append({"kind": "write", "at": at, "value": value})
        if at in (REG["TXFQS"], REG["RXF0S"]):
            # Status registers are read-only on the part. A model that accepted
            # a write to one would hide a sequence writing to the wrong offset.
            return
        if at in (REG["TXBAR"], REG["RXF0A"]):
            self.reg[at] = value
            return
        # Message memory. One scenario refuses one word, which is what a wrong
        # element size or a wrong base looks like from here: the write is
        # accepted and the read gives back something else.
        if self.corrupt_at is not None and at == self.corrupt_at:
            self.ram[at] = value ^ 0xFFFFFFFF
            return
        self.ram[at] = value


def send(model, layout, frame, extended=False, marker=0, ram_base=RAM_BASE,
         io_ok=True):
    """The reference send. Mirrors src/bus/txrx.c step for step."""
    out = {"index": 0, "address": 0, "words": 0, "status": 0, "wrote": 0,
           "read_back": 0, "word": 0, "why": "ok", "ok": False}

    if layout is None or frame is None or not io_ok:
        out["why"] = "bad-args"
        return out

    if not fr.frame_ok(len(frame["data"]), frame["fd"], frame["brs"]):
        out["why"] = "frame"
        return out
    words = el.build_tx(frame["id"], frame["data"], frame["fd"], frame["brs"],
                        extended=extended, marker=marker)
    if words is None or len(words) > ELEM_WORDS:
        out["why"] = "too-big"
        return out

    configured = layout.get("tx_buffers", 0)
    if configured == 0:
        out["why"] = "layout"
        return out

    status = model.read(REG["TXFQS"])
    out["status"] = status
    st = ff.tx_parse(status, configured)
    if st is None:
        out["why"] = "status-disagrees"
        return out
    index = ff.tx_put(st)
    if index is None:
        out["why"] = "queue-full"
        return out
    out["index"] = index

    addr = ma.address_of(layout, "tx_buffers", index, ram_base)
    if addr is None:
        out["why"] = "address"
        return out
    out["address"] = addr

    mask = ff.tx_request_mask(index, configured)
    if mask is None:
        out["why"] = "encode"
        return out

    for i, w in enumerate(words):
        at = addr + i * WORD
        model.write(at, w)
        got = model.read(at)
        if got != w:
            out["wrote"] = w
            out["read_back"] = got
            out["word"] = i
            out["why"] = "read-back"
            return out

    model.write(REG["TXBAR"], mask)
    out["words"] = len(words)
    out["ok"] = True
    return out


def receive(model, layout, ram_base=RAM_BASE, io_ok=True):
    """The reference receive. Mirrors src/bus/txrx.c step for step."""
    out = {"index": 0, "address": 0, "words": 0, "status": 0, "wrote": 0,
           "read_back": 0, "word": 0, "why": "ok", "ok": False, "frame": None}

    if layout is None or not io_ok:
        out["why"] = "bad-args"
        return out

    configured = layout.get("rx_fifo0", 0)
    if configured == 0:
        out["why"] = "layout"
        return out

    status = model.read(REG["RXF0S"])
    out["status"] = status
    st = ff.rx_parse(status, configured)
    if st is None:
        out["why"] = "status-disagrees"
        return out

    index = ff.rx_at(st, configured, 0)
    if index is None:
        out["why"] = "queue-empty"
        return out
    out["index"] = index

    addr = ma.address_of(layout, "rx_fifo0", index, ram_base)
    if addr is None:
        out["why"] = "address"
        return out
    out["address"] = addr

    ack = ff.rx_ack_index(st, configured, 1)
    if ack is None:
        out["why"] = "encode"
        return out

    words = [model.read(addr + i * WORD) for i in range(ELEM_WORDS)]
    parsed = el.parse_rx(words)
    if parsed is None:
        # NOT ACKNOWLEDGED, and the log is what proves it: no write follows.
        out["why"] = "parse"
        return out

    model.write(REG["RXF0A"], ack)
    out["words"] = ELEM_WORDS
    out["frame"] = parsed
    out["ok"] = True
    return out


def frame(fid, data, fd=False, brs=False):
    return {"id": fid, "data": list(data), "fd": fd, "brs": brs}


def build():
    layout = dict(mr.LAYOUT)
    no_tx = dict(layout, tx_buffers=0)
    no_rx = dict(layout, rx_fifo0=0)

    # The word that will not take a write: the FIRST PAYLOAD WORD of transmit
    # element 0, chosen because it is the word an element size left at its
    # eight byte reset value would put somewhere else. Computed from the layout
    # so that a change to the sections ahead of it moves this with them.
    tx0 = ma.address_of(layout, "tx_buffers", 0, RAM_BASE)
    assert tx0 is not None
    corrupt_word = tx0 + 2 * WORD

    # A base high enough that BOTH sections this module touches compute past
    # the end of the address space. It is asserted rather than assumed, for the
    # reason written above the send specs: the receive FIFO sits at a much
    # lower offset than the transmit buffers, so a base chosen for one of them
    # can leave the other perfectly addressable.
    WRAPPING_BASE = (1 << 32) - 32
    for section in ("rx_fifo0", "tx_buffers"):
        assert ma.address_of(layout, section, 0, WRAPPING_BASE) is None, (
            f"the wrapping base does not make {section} wrap, so a case using "
            f"it would measure nothing")

    # An element holding a legal eight byte frame, for the receive cases, and
    # one the parser refuses, for the parse refusal.
    #
    # THE REFUSED ELEMENT IS A REMOTE FRAME, and arriving at that took being
    # wrong first. The first version set the length code to 0xD expecting it to
    # be rejected as not a length, and the generator reported the parse refusal
    # as unreached. The reason is that THERE IS NO SUCH THING AS A LENGTH CODE
    # THAT IS NOT A LENGTH: a classic frame clamps every code above 8 to 8, and
    # the flexible-data format gives all sixteen a meaning. So the claim in
    # txrx.h that the parser guards against a bad length code was false, and it
    # has been corrected to say what the parser actually refuses.
    #
    # Of elem_parse_rx's three refusals, only the RTR bit is reachable from
    # this module. A word count below two and a count below what the element
    # needs both require a SHORT READ, and this module always reads the
    # element's full eighteen words. The two stage read rejected in txrx.h
    # would have made them reachable, which is an argument for it that the
    # fourteen saved reads were not.
    good_words = el.build_tx(0x123, list(range(8)), False, False)
    assert good_words is not None
    bad_words = list(good_words)
    bad_words[0] |= el.W0_RTR

    cases = []

    def add(name, kind, asked, result, log):
        cases.append({"name": name, "kind": kind, "asked": asked,
                      "result": result, "log": log})

    # ---------------------------------------------------------------- send
    # EVERY CASE SAYS WHAT IT EXPECTS, and build() refuses when a case does
    # not deliver it. That check exists because of a defect in this very file:
    # "receive base wraps" used the base that makes a TRANSMIT address wrap,
    # 0xFFFFFF00, and reported `ok`. The receive FIFO starts at offset 64 and
    # the transmit buffers at 1856, so a base that overflows one section need
    # not overflow the other.
    #
    # The reachability check above could not catch it: `address` was already
    # reached by the send case, so the list of reasons was complete while one
    # case silently measured nothing. A check that some case reaches a refusal
    # is not a check that THIS case does.
    specs = [
        dict(name="send classic 8 bytes", lay=layout,
             frm=frame(0x123, range(8)), txs=ff.tx_word(free=8, get=0, put=0),
             expect="ok"),
        dict(name="send fd 64 bytes", lay=layout,
             frm=frame(0x123, range(64), fd=True, brs=True), marker=7,
             txs=ff.tx_word(free=8, get=0, put=0), expect="ok"),
        dict(name="send empty frame", lay=layout, frm=frame(0x7FF, []),
             txs=ff.tx_word(free=8, get=0, put=0), expect="ok"),
        dict(name="send extended at put 3", lay=layout,
             frm=frame(0x12345, range(4)), ext=True, marker=255,
             txs=ff.tx_word(free=5, get=0, put=3), expect="ok"),
        dict(name="send queue full", lay=layout, frm=frame(0x123, range(8)),
             txs=ff.tx_word(free=0, get=0, put=0, full=True),
             expect="queue-full"),
        dict(name="send status disagrees", lay=layout,
             frm=frame(0x123, range(8)), txs=ff.tx_word(free=8, get=0, put=9),
             expect="status-disagrees"),
        dict(name="send frame refused", lay=layout, frm=frame(0x123, range(9)),
             txs=ff.tx_word(free=8, get=0, put=0), expect="frame"),
        dict(name="send marker too big", lay=layout,
             frm=frame(0x123, range(8)), marker=256,
             txs=ff.tx_word(free=8, get=0, put=0), expect="too-big"),
        dict(name="send no tx buffers", lay=no_tx, frm=frame(0x123, range(8)),
             txs=ff.tx_word(free=8, get=0, put=0), expect="layout"),
        dict(name="send base wraps", lay=layout, frm=frame(0x123, range(8)),
             txs=ff.tx_word(free=8, get=0, put=0), base=WRAPPING_BASE,
             expect="address"),
        dict(name="send read-back fails", lay=layout,
             frm=frame(0x123, range(8)), txs=ff.tx_word(free=8, get=0, put=0),
             corrupt=corrupt_word, expect="read-back"),
        dict(name="send unusable io", lay=layout, frm=frame(0x123, range(8)),
             txs=ff.tx_word(free=8, get=0, put=0), io_ok=False,
             expect="bad-args"),
    ]
    for s in specs:
        base = s.get("base", RAM_BASE)
        m = Model(s["name"], tx_status=s["txs"], corrupt_at=s.get("corrupt"))
        r = send(m, s["lay"], s["frm"], extended=s.get("ext", False),
                 marker=s.get("marker", 0), ram_base=base,
                 io_ok=s.get("io_ok", True))
        got = "ok" if r["ok"] else r["why"]
        if got != s["expect"]:
            raise SystemExit(f'{s["name"]}: expected {s["expect"]!r} and got '
                             f'{got!r}; the case does not measure what its '
                             f'name says')
        add(s["name"], "send",
            {"layout": s["lay"], "frame": s["frm"],
             "extended": s.get("ext", False), "marker": s.get("marker", 0),
             "tx_status": s["txs"], "ram_base": base,
             "corrupt_at": s.get("corrupt", 0) or 0,
             "io_ok": s.get("io_ok", True)},
            r, m.log)

    # ------------------------------------------------------------- receive
    rspecs = [
        dict(name="receive one waiting", lay=layout,
             rxs=ff.rx_word(fill=1, get=0, put=1), elem=good_words,
             expect="ok"),
        dict(name="receive at get 5", lay=layout,
             rxs=ff.rx_word(fill=3, get=5, put=8), elem=good_words,
             expect="ok"),
        dict(name="receive empty", lay=layout,
             rxs=ff.rx_word(fill=0, get=0, put=0), expect="queue-empty"),
        dict(name="receive status disagrees", lay=layout,
             rxs=ff.rx_word(fill=17, get=0, put=0),
             expect="status-disagrees"),
        # NO ELEMENT, because a layout with no receive FIFO has no address an
        # element could sit at. The placement guard in Model said so when this
        # case tried to carry one, which is the right answer: the case refuses
        # at `layout` before any read, so an element would have been scenery.
        dict(name="receive no rx fifo0", lay=no_rx,
             rxs=ff.rx_word(fill=1, get=0, put=1), expect="layout"),
        dict(name="receive base wraps", lay=layout,
             rxs=ff.rx_word(fill=1, get=0, put=1), elem=good_words,
             base=WRAPPING_BASE, expect="address"),
        dict(name="receive remote frame refused", lay=layout,
             rxs=ff.rx_word(fill=1, get=0, put=1), elem=bad_words,
             expect="parse"),
        dict(name="receive unusable io", lay=layout,
             rxs=ff.rx_word(fill=1, get=0, put=1), elem=good_words,
             io_ok=False, expect="bad-args"),
    ]
    for s in rspecs:
        base = s.get("base", RAM_BASE)
        # The element goes at the GET INDEX the status word reports, read out
        # of the status word rather than assumed, and always from the real base
        # so that a case with a wrapping base still has its element somewhere.
        st = ff.rx_parse(s["rxs"], s["lay"].get("rx_fifo0", 0) or 1)
        at = None
        if s.get("elem") is not None and st is not None:
            idx = ff.rx_at(st, s["lay"].get("rx_fifo0", 0) or 1, 0)
            if idx is not None:
                at = ma.address_of(s["lay"], "rx_fifo0", idx, RAM_BASE)
        m = Model(s["name"], rx_status=s["rxs"], rx_element=s.get("elem"),
                  rx_element_at=at)
        r = receive(m, s["lay"], ram_base=base, io_ok=s.get("io_ok", True))
        got = "ok" if r["ok"] else r["why"]
        if got != s["expect"]:
            raise SystemExit(f'{s["name"]}: expected {s["expect"]!r} and got '
                             f'{got!r}; the case does not measure what its '
                             f'name says')
        add(s["name"], "receive",
            {"layout": s["lay"], "rx_status": s["rxs"],
             "element": s.get("elem"), "element_at": at, "ram_base": base,
             "io_ok": s.get("io_ok", True)},
            r, m.log)

    return {
        "note": "the transfer path: one frame in, one frame out, with the log",
        "ram_base": RAM_BASE,
        "elem_words": ELEM_WORDS,
        "whys": WHYS,
        "unreachable_because": UNREACHABLE_BECAUSE,
        "cases": cases,
    }


def as_header(doc):
    out = []
    out.append("/* Generated by tools/gen_txrx.py. Do not edit. */")
    out.append("#ifndef JOINT_VECTORS_TXRX_H")
    out.append("#define JOINT_VECTORS_TXRX_H")
    out.append("")
    out.append("#include <stdbool.h>")
    out.append("#include <stdint.h>")
    out.append("")
    out.append(f"#define TXRX_V_RAM_BASE 0x{doc['ram_base']:08X}u")
    out.append(f"#define TXRX_V_ELEM_WORDS {doc['elem_words']}u")
    out.append(f"#define TXRX_V_CASES {len(doc['cases'])}u")
    out.append("")
    out.append("/* The reasons, by position, so the C enum can be compared")
    out.append(" * against this list rather than against a second copy of it. */")
    out.append("static const char *const txrx_v_whys[] = {")
    for w in doc["whys"]:
        out.append(f'    "{w}",')
    out.append("};")
    out.append("")
    out.append("typedef struct {")
    out.append("    uint8_t  kind;      /* 0 read, 1 write */")
    out.append("    uint32_t at;")
    out.append("    uint32_t value;")
    out.append("} txrx_v_access_t;")
    out.append("")
    longest = max((len(c["log"]) for c in doc["cases"]), default=0)
    out.append(f"#define TXRX_V_LOG_MAX {longest}u")
    out.append("")
    # THE INPUTS TRAVEL WITH THE OUTPUTS. A vector file carrying only what
    # happened cannot drive a second implementation: the C test has to be able
    # to set up the same model and ask the same question. The first version of
    # this header emitted the results and the log alone, which made it a record
    # of the Python rather than a specification both halves answer.
    out.append("/* What each case was asked. The C test replays these. */")
    out.append("typedef struct {")
    out.append("    uint32_t std_filters, ext_filters, rx_fifo0, rx_fifo1;")
    out.append("    uint32_t rx_buffers, tx_event, tx_buffers;")
    out.append("} txrx_v_layout_t;")
    out.append("")
    out.append("typedef struct {")
    out.append("    txrx_v_layout_t layout;")
    out.append("    uint32_t        ram_base;")
    out.append("    uint32_t        status;      /* TXFQS or RXF0S */")
    out.append("    uint32_t        corrupt_at;  /* 0 when no word refuses */")
    out.append("    bool            io_ok;")
    out.append("    /* send only */")
    out.append("    uint32_t        id;")
    out.append("    uint32_t        len;")
    out.append("    uint8_t         data[64];")
    out.append("    bool            fd, brs, extended;")
    out.append("    uint32_t        marker;")
    out.append("    /* receive only: the element already in the memory */")
    out.append("    bool            has_element;")
    out.append("    uint32_t        element_at;  /* where it was placed */")
    out.append("    uint32_t        element[TXRX_V_ELEM_WORDS];")
    out.append("} txrx_v_asked_t;")
    out.append("")
    out.append("typedef struct {")
    out.append("    const char *name;")
    out.append("    uint8_t     kind;       /* 0 send, 1 receive */")
    out.append("    txrx_v_asked_t asked;")
    out.append("    uint32_t    index;")
    out.append("    uint32_t    address;")
    out.append("    uint32_t    words;")
    out.append("    uint32_t    status;")
    out.append("    uint32_t    wrote;")
    out.append("    uint32_t    read_back;")
    out.append("    uint32_t    word;")
    out.append("    const char *why;")
    out.append("    bool        ok;")
    out.append("    uint32_t    log_len;")
    out.append("    txrx_v_access_t log[TXRX_V_LOG_MAX];")
    out.append("} txrx_v_case_t;")
    out.append("")
    out.append("static const txrx_v_case_t txrx_v_cases[TXRX_V_CASES] = {")
    for c in doc["cases"]:
        r = c["result"]
        out.append("    {")
        out.append(f'        .name = "{c["name"]}",')
        out.append(f'        .kind = {0 if c["kind"] == "send" else 1}u,')
        a = c["asked"]
        lay = a["layout"]
        out.append("        .asked = {")
        out.append("            .layout = { "
                   + ", ".join(f'{lay[k]}u' for k in
                               ("std_filters", "ext_filters", "rx_fifo0",
                                "rx_fifo1", "rx_buffers", "tx_event",
                                "tx_buffers"))
                   + " },")
        out.append(f'            .ram_base = 0x{a["ram_base"]:08X}u,')
        status = a.get("tx_status", a.get("rx_status", 0))
        out.append(f'            .status = 0x{status:08X}u,')
        out.append(f'            .corrupt_at = 0x{a.get("corrupt_at", 0):08X}u,')
        out.append(f'            .io_ok = {"true" if a["io_ok"] else "false"},')
        if c["kind"] == "send":
            f = a["frame"]
            out.append(f'            .id = 0x{f["id"]:X}u,')
            out.append(f'            .len = {len(f["data"])}u,')
            if f["data"]:
                out.append("            .data = { "
                           + ", ".join(f'0x{b:02X}u' for b in f["data"])
                           + " },")
            out.append(f'            .fd = {"true" if f["fd"] else "false"},')
            out.append(f'            .brs = {"true" if f["brs"] else "false"},')
            out.append(f'            .extended = '
                       f'{"true" if a["extended"] else "false"},')
            out.append(f'            .marker = {a["marker"]}u,')
        else:
            el_words = a.get("element")
            out.append(f'            .has_element = '
                       f'{"true" if el_words else "false"},')
            out.append(f'            .element_at = '
                       f'0x{a.get("element_at") or 0:08X}u,')
            if el_words:
                out.append("            .element = { "
                           + ", ".join(f'0x{w:08X}u' for w in el_words)
                           + " },")
        out.append("        },")
        out.append(f'        .index = {r["index"]}u,')
        out.append(f'        .address = 0x{r["address"]:08X}u,')
        out.append(f'        .words = {r["words"]}u,')
        out.append(f'        .status = 0x{r["status"]:08X}u,')
        out.append(f'        .wrote = 0x{r["wrote"]:08X}u,')
        out.append(f'        .read_back = 0x{r["read_back"]:08X}u,')
        out.append(f'        .word = {r["word"]}u,')
        out.append(f'        .why = "{r["why"]}",')
        out.append(f'        .ok = {"true" if r["ok"] else "false"},')
        out.append(f'        .log_len = {len(c["log"])}u,')
        out.append("        .log = {")
        for a in c["log"]:
            k = 0 if a["kind"] == "read" else 1
            out.append(f'            {{ {k}u, 0x{a["at"]:08X}u, '
                       f'0x{a["value"]:08X}u }},')
        out.append("        },")
        out.append("    },")
    out.append("};")
    out.append("")
    out.append("#endif /* JOINT_VECTORS_TXRX_H */")
    return "\n".join(out) + "\n"


def table(doc):
    rows = []
    rows.append("| Case | Kind | Outcome | Accesses |")
    rows.append("| --- | --- | --- | --- |")
    for c in doc["cases"]:
        r = c["result"]
        outcome = "ok" if r["ok"] else r["why"]
        rows.append(f'| {c["name"]} | {c["kind"]} | {outcome} | '
                    f'{len(c["log"])} |')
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

    produced = {c["result"]["why"] for c in doc["cases"]}
    produced.add("ok")
    for w in WHYS:
        if w in produced or w in UNREACHABLE_BECAUSE:
            continue
        print(f"reason '{w}' is declared and no case produces it; add a case "
              f"that reaches it, or a reason in UNREACHABLE_BECAUSE")
        return 1
    for w in UNREACHABLE_BECAUSE:
        if w in produced:
            print(f"reason '{w}' is excused as unreachable and a case reaches "
                  f"it; delete the excuse")
            return 1
        if w not in WHYS:
            print(f"reason '{w}' is excused and is not declared at all")
            return 1

    # Every send that reports ok must end in the add request, and no send that
    # refuses may contain one. This is checked HERE as well as in the test,
    # because a generator that emits a wrong log makes the C agree with it.
    for c in doc["cases"]:
        writes = [a for a in c["log"] if a["kind"] == "write"]
        launch = [a for a in writes if a["at"] == REG["TXBAR"]]
        ack = [a for a in writes if a["at"] == REG["RXF0A"]]
        if c["kind"] == "send":
            if c["result"]["ok"] and len(launch) != 1:
                print(f'{c["name"]}: a send that worked must write TXBAR once')
                return 1
            if not c["result"]["ok"] and launch:
                print(f'{c["name"]}: a refused send wrote the add request')
                return 1
        else:
            if c["result"]["ok"] and len(ack) != 1:
                print(f'{c["name"]}: a receive that worked must write RXF0A '
                      f'once')
                return 1
            if not c["result"]["ok"] and ack:
                print(f'{c["name"]}: a refused receive wrote the acknowledge')
                return 1
            # THE ORDER. The acknowledge must be the LAST access of a receive.
            if c["result"]["ok"] and c["log"][-1] != ack[0]:
                print(f'{c["name"]}: the acknowledge is not the last access')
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
        sends = sum(1 for c in doc["cases"] if c["kind"] == "send")
        refusals = sum(1 for c in doc["cases"] if not c["result"]["ok"])
        print(f"txrx vectors match the generator ({len(doc['cases'])} "
              f"transfers, {sends} of them sends, {refusals} of them refusals, "
              f"{len(WHYS) - len(UNREACHABLE_BECAUSE)} of {len(WHYS)} reasons "
              f"reached and {len(UNREACHABLE_BECAUSE)} excused in writing)")
        return 0

    VECTORS_JSON.write_text(js, encoding="utf-8")
    VECTORS_H.write_text(hd, encoding="utf-8")
    print(f"wrote {VECTORS_JSON.name} and {VECTORS_H.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
