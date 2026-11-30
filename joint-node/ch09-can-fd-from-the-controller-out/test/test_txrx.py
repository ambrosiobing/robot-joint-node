#!/usr/bin/env python3
"""The transfer path, against its vectors and against its invariants.

    python test/test_txrx.py

The vector comparison catches drift. The invariants catch the ways a transfer
goes wrong while every register access still succeeds and every return value
still looks right:

  - the acknowledge written before the element is read, which returns the same
    frame on a quiet bus and a corrupted one under load
  - the add request written before the words, which transmits whatever the
    element held before
  - a refusal that has already written one of the two, leaving a frame that
    will never be sent or an element released without being read

And one property no vector can state on its own: that send and receive compose.
The last test here writes a frame into a model's message memory with send and
reads it back out with receive, which is the loopback done on a host, and the
only check in this chapter that the two directions agree about an element.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import gen_element as el                                         # noqa: E402
import gen_fifo as ff                                            # noqa: E402
import gen_msgaddr as ma                                         # noqa: E402
import gen_msgram as mr                                          # noqa: E402
import gen_txrx as g                                             # noqa: E402

VECTORS = Path(__file__).resolve().parent / "vectors_txrx.json"

failures = []


def fail(msg):
    failures.append(msg)
    print(f"  FAIL {msg}")


def main():
    if not VECTORS.exists():
        print(f"{VECTORS.name} is missing; run tools/gen_txrx.py")
        return 1
    doc = json.loads(VECTORS.read_text(encoding="utf-8"))
    fresh = g.build()

    # ---- 1. the committed vectors are what the generator produces ------ #
    if json.dumps(doc, sort_keys=True) != json.dumps(fresh, sort_keys=True):
        fail("the committed vectors differ from what the generator produces; "
             "run tools/gen_txrx.py")

    cases = doc["cases"]
    TXBAR, RXF0A = g.REG["TXBAR"], g.REG["RXF0A"]
    TXFQS, RXF0S = g.REG["TXFQS"], g.REG["RXF0S"]

    # ---- 2. every declared reason is reached or excused in writing ----- #
    produced = {c["result"]["why"] for c in cases} | {"ok"}
    for why in doc["whys"]:
        if why in produced:
            continue
        if why in doc["unreachable_because"]:
            if len(doc["unreachable_because"][why]) < 80:
                fail(f"reason {why!r} is excused in fewer words than the "
                     f"excuse needs; a reason nobody can read is not a reason")
            continue
        fail(f"reason {why!r} is declared, unreached and unexcused")
    for why in doc["unreachable_because"]:
        if why in produced:
            fail(f"reason {why!r} is excused as unreachable and a case reaches "
                 f"it; the excuse is stale")

    # ---- 3. the two writes, and when they may happen ------------------- #
    for c in cases:
        name = c["name"]
        log = c["log"]
        ok = c["result"]["ok"]
        launches = [i for i, a in enumerate(log)
                    if a["kind"] == "write" and a["at"] == TXBAR]
        acks = [i for i, a in enumerate(log)
                if a["kind"] == "write" and a["at"] == RXF0A]

        if c["kind"] == "send":
            if acks:
                fail(f"{name}: a send wrote the receive acknowledge")
            if ok and len(launches) != 1:
                fail(f"{name}: a send that worked wrote the add request "
                     f"{len(launches)} times, not once")
            if not ok and launches:
                fail(f"{name}: a refused send wrote the add request, so a "
                     f"frame it refused to compose will be transmitted")
            if ok and launches and launches[0] != len(log) - 1:
                fail(f"{name}: the add request is not the last access; "
                     f"anything after it races the transmission")
        else:
            if launches:
                fail(f"{name}: a receive wrote the transmit add request")
            if ok and len(acks) != 1:
                fail(f"{name}: a receive that worked wrote the acknowledge "
                     f"{len(acks)} times, not once")
            if not ok and acks:
                fail(f"{name}: a refused receive wrote the acknowledge, "
                     f"releasing an element it never delivered")
            if ok and acks and acks[0] != len(log) - 1:
                fail(f"{name}: THE ACKNOWLEDGE IS NOT THE LAST ACCESS. "
                     f"Everything after it reads an element the controller is "
                     f"already free to overwrite")

    # ---- 4. the status register is read once, and never written ------- #
    for c in cases:
        want = TXFQS if c["kind"] == "send" else RXF0S
        reads = [a for a in c["log"] if a["kind"] == "read" and a["at"] == want]
        writes = [a for a in c["log"] if a["kind"] == "write"
                  and a["at"] in (TXFQS, RXF0S)]
        if writes:
            fail(f'{c["name"]}: a status register was written, and both are '
                 f"read-only on the part")
        # THE FOUR REFUSALS DECIDED FROM THE ARGUMENTS ALONE, and the list
        # is exactly four. A first version of this rule named two, and the
        # test convicted `frame` and `too-big` of taking no bus access, which
        # is what txrx.c does on purpose: a frame the format does not allow is
        # refused before the queue is read, so the log of a transfer that
        # never had a chance carries nothing.
        if c["result"]["why"] in ("bad-args", "layout", "frame", "too-big"):
            if reads:
                fail(f'{c["name"]}: a refusal that needs no bus access took '
                     f"one; the access log is evidence and should not carry "
                     f"accesses that prove nothing")
        elif len(reads) != 1:
            fail(f'{c["name"]}: the status word was read {len(reads)} times, '
                 f"not once; two reads of a changing queue are two answers")

    # ---- 5. a send reads back every word it writes, in order ---------- #
    for c in cases:
        if c["kind"] != "send" or not c["result"]["ok"]:
            continue
        body = [a for a in c["log"] if a["at"] not in (TXFQS, TXBAR)]
        if len(body) != 2 * c["result"]["words"]:
            fail(f'{c["name"]}: {len(body)} message memory accesses for '
                 f'{c["result"]["words"]} words; a read back is missing')
            continue
        for i in range(0, len(body), 2):
            w, r = body[i], body[i + 1]
            if w["kind"] != "write" or r["kind"] != "read":
                fail(f'{c["name"]}: word {i // 2} is not a write followed by '
                     f"a read")
            elif w["at"] != r["at"]:
                fail(f'{c["name"]}: word {i // 2} was read back from '
                     f'{r["at"]:#x} and written to {w["at"]:#x}')
            elif w["value"] != r["value"]:
                fail(f'{c["name"]}: word {i // 2} read back differently and '
                     f"the transfer still reported success")

    # ---- 6. the read-back refusal names a word, and stops there -------- #
    rb = [c for c in cases if c["result"]["why"] == "read-back"]
    if not rb:
        fail("no case reaches the read-back refusal")
    for c in rb:
        r = c["result"]
        if r["wrote"] == r["read_back"]:
            fail(f'{c["name"]}: a read-back refusal where the two agree')
        if r["word"] < 2:
            fail(f'{c["name"]}: the refusal names word {r["word"]}, a header '
                 f"word, and this scenario corrupts a payload word")
        if r["words"] != 0:
            fail(f'{c["name"]}: a refused transfer reports {r["words"]} words '
                 f"moved; a partial transfer is not a thing a caller can use")
        after = [a for a in c["log"] if a["kind"] == "write"
                 and a["at"] == TXBAR]
        if after:
            fail(f'{c["name"]}: the transfer launched after a read-back '
                 f"failure")

    # ---- 7. a receive reads the whole element, and only its own ------- #
    for c in cases:
        if c["kind"] != "receive":
            continue
        if c["result"]["why"] in ("bad-args", "layout", "status-disagrees",
                                  "queue-empty", "address"):
            continue
        reads = [a for a in c["log"] if a["kind"] == "read"
                 and a["at"] != RXF0S]
        if len(reads) != doc["elem_words"]:
            fail(f'{c["name"]}: read {len(reads)} words of an element that is '
                 f'{doc["elem_words"]} words')
        base = c["result"]["address"]
        want = [base + i * mr.WORD for i in range(doc["elem_words"])]
        if [a["at"] for a in reads] != want:
            fail(f'{c["name"]}: the element was not read from its own address '
                 f"upward in order")

    # ---- 8. a refusal reports the index only when one was chosen ------ #
    for c in cases:
        r = c["result"]
        if r["why"] in ("bad-args", "layout", "status-disagrees",
                        "queue-full", "queue-empty") and r["address"] != 0:
            fail(f'{c["name"]}: a refusal before an address was computed '
                 f'reports one, {r["address"]:#x}')

    # ---- 9. SEND AND RECEIVE COMPOSE, which is the loopback on a host - #
    #
    # No vector can state this: each one measures one direction. Here a frame
    # goes into a model's message memory through send and comes back out
    # through receive, and the frame has to survive. The transmit and receive
    # elements have the same shape in this layout, which is what makes it
    # possible to point the receive at the element the send filled.
    layout = dict(mr.LAYOUT)
    probes = [
        ("classic 8", g.frame(0x123, range(8))),
        ("classic 0", g.frame(0x7FF, [])),
        ("fd 64", g.frame(0x123, range(64), fd=True, brs=True)),
        ("fd 12", g.frame(0x1, range(12), fd=True)),
    ]
    for label, frm in probes:
        for extended in (False, True):
            fid = 0x12345 if extended else frm["id"]
            send_frame = dict(frm, id=fid)
            m = g.Model("loopback",
                        tx_status=ff.tx_word(free=8, get=0, put=0))
            sent = g.send(m, layout, send_frame, extended=extended, marker=3)
            if not sent["ok"]:
                fail(f"loopback {label} extended={extended}: the send refused "
                     f'with {sent["why"]!r}')
                continue

            # Point a receive at the element the send just filled. The address
            # is taken from the send's own result rather than recomputed, so a
            # send that wrote somewhere unexpected fails here rather than
            # being followed there.
            rx0 = ma.address_of(layout, "rx_fifo0", 0, g.RAM_BASE)
            words = [m.ram.get(sent["address"] + i * mr.WORD, 0)
                     for i in range(doc["elem_words"])]
            m2 = g.Model("loopback-rx",
                         rx_status=ff.rx_word(fill=1, get=0, put=1))
            for i, w in enumerate(words):
                m2.ram[rx0 + i * mr.WORD] = w
            got = g.receive(m2, layout)
            if not got["ok"]:
                fail(f"loopback {label} extended={extended}: the receive "
                     f'refused with {got["why"]!r}')
                continue

            back = got["frame"]
            if back["id"] != fid:
                fail(f"loopback {label} extended={extended}: identifier "
                     f'{back["id"]:#x} came back for {fid:#x}')
            if back["extended"] != extended:
                fail(f"loopback {label} extended={extended}: the format did "
                     f"not survive, which makes two different frames one")
            if back["len"] != len(send_frame["data"]):
                fail(f"loopback {label} extended={extended}: "
                     f'{back["len"]} bytes came back for '
                     f'{len(send_frame["data"])}')
            elif back["data"] != list(send_frame["data"]):
                fail(f"loopback {label} extended={extended}: the payload "
                     f"changed in the message memory")
            if back["fd"] != send_frame["fd"]:
                fail(f"loopback {label} extended={extended}: the format bit "
                     f"did not survive")

    # ---- 10. A SUCCESSFUL RECEIVE RETURNS THE FRAME THAT WAS PLACED --- #
    #
    # This is the rule that found the defect it now guards. The case receiving
    # from get index 5 used to place its element at index 0, so it read
    # eighteen zero words and reported `ok`, because a zero header is a legal
    # empty classic frame with identifier 0. Every outcome matched, every
    # access was in order, and the case measured nothing about the payload.
    for c in cases:
        if c["kind"] != "receive" or not c["result"]["ok"]:
            continue
        elem = c["asked"].get("element")
        if elem is None:
            fail(f'{c["name"]}: a receive reported ok with no element placed, '
                 f"so it parsed whatever the model's memory happened to hold")
            continue
        at = c["asked"].get("element_at")
        if at != c["result"]["address"]:
            fail(f'{c["name"]}: the element was placed at {at:#x} and read '
                 f'from {c["result"]["address"]:#x}')
            continue
        want = el.parse_rx(elem)
        got = c["result"]["frame"]
        if want is None:
            fail(f'{c["name"]}: the placed element does not parse, so a '
                 f"successful receive cannot be right")
        elif got != want:
            fail(f'{c["name"]}: the frame that came back is not the frame '
                 f"that was placed")

    # ---- 11. and the element size the module assumes is the layout's -- #
    if doc["elem_words"] * mr.WORD != mr.ELEMENT_BYTES["tx_buffers"]:
        fail("the module's element size is not the layout's transmit element")
    if mr.ELEMENT_BYTES["rx_fifo0"] != mr.ELEMENT_BYTES["tx_buffers"]:
        fail("the two sections have different element sizes, so one buffer "
             "cannot serve both directions and test 9 proves nothing")

    if failures:
        print(f"test_txrx: {len(failures)} failure(s)")
        return 1

    sends = sum(1 for c in cases if c["kind"] == "send")
    refusals = sum(1 for c in cases if not c["result"]["ok"])
    accesses = sum(len(c["log"]) for c in cases)
    print(f"ok  {len(cases)} transfers, {sends} sends and "
          f"{len(cases) - sends} receives, {refusals} of them refused, "
          f"{accesses} accesses in order, "
          f"{len(doc['whys']) - len(doc['unreachable_because'])} of "
          f"{len(doc['whys'])} reasons reached and 1 excused, "
          f"{len(probes) * 2} host loopbacks round tripped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
