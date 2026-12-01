#!/usr/bin/env python3
"""The internal loopback, against its vectors and against its invariants.

    python test/test_loopback.py

The vector comparison catches drift. The invariants catch the ways a bench
experiment reports success without having established anything:

  - a verdict that cannot fail, because the frame it sends is one an unwritten
    element also parses as
  - a comparison that checks the identifier and the bytes and not the identifier
    FORMAT, which element.h explains are different frames carrying one number
  - a poll with no bound, which on a board with one serial port prints nothing
    and reads exactly like a part that never started
  - a guard that costs a register access, so the access log of a refusal carries
    traffic that proves nothing
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import gen_element as el                                         # noqa: E402
import gen_loopback as g                                         # noqa: E402
import gen_msgram as mr                                          # noqa: E402

VECTORS = Path(__file__).resolve().parent / "vectors_loopback.json"

failures = []


def fail(msg):
    failures.append(msg)
    print(f"  FAIL {msg}")


def main():
    if not VECTORS.exists():
        print(f"{VECTORS.name} is missing; run tools/gen_loopback.py")
        return 1
    doc = json.loads(VECTORS.read_text(encoding="utf-8"))
    if json.dumps(doc, sort_keys=True) != json.dumps(g.build(), sort_keys=True):
        fail("the committed vectors differ from what the generator produces; "
             "run tools/gen_loopback.py")
    cases = doc["cases"]
    bound = doc["poll_limit"]

    # ---- 1. every reason is reached, and none is excused -------------- #
    produced = {("ok" if c["result"]["ok"] else c["result"]["why"])
                for c in cases}
    for why in doc["whys"]:
        if why not in produced:
            fail(f"reason {why!r} is declared and no case reaches it")

    # ---- 2. the poll is bounded, and the bound is where it gives up --- #
    for c in cases:
        r = c["result"]
        if r["polls"] > bound:
            fail(f'{c["name"]}: polled {r["polls"]} times against a bound of '
                 f"{bound}")
        if r["ok"] and r["polls"] < 1:
            fail(f'{c["name"]}: completed without polling at all')
        if r["why"] == "nothing-arrived" and r["polls"] != bound:
            fail(f'{c["name"]}: gave up after {r["polls"]} polls rather than '
                 f"at the bound")

    # ---- 3. THE FOUR GUARDS THAT MUST COST NO BUS ACCESS -------------- #
    #
    # A refusal decided from the arguments is a refusal whose access log should
    # be empty. If one of them took a read, the log of a failed experiment
    # would carry traffic that proves nothing, and worse, a guard that reads a
    # register has already changed the thing it was protecting in the one case
    # where the configuration is what is in doubt.
    free = {"bad-args", "indistinguishable-frame", "plan"}
    for c in cases:
        why = c["result"]["why"]
        if c["result"]["ok"]:
            continue
        if why in free and c["accesses"] != 0:
            fail(f'{c["name"]}: refused with {why!r} after '
                 f'{c["accesses"]} accesses; this refusal is decided from the '
                 f"arguments and should cost none")
        if why not in free and c["accesses"] == 0:
            fail(f'{c["name"]}: refused with {why!r} and took no access, so '
                 f"it cannot have reached the thing it refused")

    # ---- 4. A SUCCESS MUST BE IMPOSSIBLE TO FAKE ---------------------- #
    #
    # Eighteen zero words parse as a classic frame, identifier 0, no payload.
    # So every frame that any case sends must differ from that, and the one
    # case that sends it must be refused rather than tested.
    zero_words = [0] * 18
    zero_frame = el.parse_rx(zero_words)
    if zero_frame is None:
        fail("eighteen zero words do not parse at all, which would make the "
             "indistinguishable-frame guard pointless; check element.c")
    else:
        for c in cases:
            a = c["asked"]
            f = a["frame"]
            same = (f["id"] == zero_frame["id"]
                    and len(f["data"]) == zero_frame["len"]
                    and f["fd"] == zero_frame["fd"]
                    and a["extended"] == zero_frame["extended"])
            if same and c["result"]["why"] != "indistinguishable-frame":
                fail(f'{c["name"]}: sends the frame that an unwritten element '
                     f"also parses as, and was not refused for it")
            if not same and c["result"]["why"] == "indistinguishable-frame":
                fail(f'{c["name"]}: was refused as indistinguishable and its '
                     f"frame differs from the all-zero one")

    # ---- 5. THE FORMAT IS COMPARED, which is the subtle one ----------- #
    #
    # The case that matters sends an identifier and gets the same identifier
    # back in the other format. A comparison of numbers and bytes alone calls
    # that a success, and it is two different frames on the wire.
    fmt = [c for c in cases if c["result"]["field"] == "format"]
    if not fmt:
        fail("no case reaches a format mismatch, so nothing proves the "
             "comparison looks at the identifier format at all")
    for c in fmt:
        if c["result"]["ok"]:
            fail(f'{c["name"]}: a format mismatch reported as a success')
        back = c["result"]["back"]
        if back is None:
            fail(f'{c["name"]}: a format mismatch with no frame to compare')
        elif back["id"] != c["asked"]["frame"]["id"]:
            fail(f'{c["name"]}: the identifier differs too, so this case '
                 f"would be caught by a comparison that ignores the format "
                 f"and it proves nothing about the format")

    # ---- 6. a mismatch never reports ok, and ok never reports a field - #
    for c in cases:
        r = c["result"]
        if r["ok"] and r["field"] != "none":
            fail(f'{c["name"]}: complete with the {r["field"]} field '
                 f"differing")
        if r["why"] == "mismatch" and r["field"] == "none":
            fail(f'{c["name"]}: a mismatch that names no field')

    # ---- 7. the bring-up's own report survives a failure -------------- #
    for c in cases:
        r = c["result"]
        if r["why"] == "bringup":
            if r["run_step"] == 0:
                fail(f'{c["name"]}: the bring-up failed at step 0, so the '
                     f"report cannot say where")
            if not r["run_name"]:
                fail(f'{c["name"]}: the failing step has no name, and "step "'
                     f'"{r["run_step"]} of {r["steps"]}" is not something a '
                     f"reader can act on")
        if r["ok"] and not r["run_ok"]:
            fail(f'{c["name"]}: complete with a bring-up that did not')

    # ---- 8. and the timing that was solved is reported with its rate -- #
    for c in cases:
        r = c["result"]
        if r["steps"] == 0:
            continue
        if r["nbtp"] == 0:
            fail(f'{c["name"]}: a plan was built and no register word is '
                 f"reported, so a printed timing cannot be checked")
        if not 700 <= r["sample_point_permille"] <= 900:
            fail(f'{c["name"]}: the sample point is '
                 f'{r["sample_point_permille"]} per mille, outside the range '
                 f"this chapter's arithmetic allows")

    # ---- 9. THE ASSUMED CLOCK TRAVELS WITH THE VERDICT ---------------- #
    #
    # Including on a refusal, and including on bad-args. The verdict depends
    # on a number this module cannot check, so the number has to be in the
    # same struct a caller prints from, or a report of `ok` beside no clock is
    # the shape of a claim nobody can check.
    # Every case, refusals included: the config was supplied, so the clock is
    # known even when nothing else happened.
    for c in cases:
        want = c["asked"]["cfg"]["kernel_hz"]
        got = c["result"]["kernel_hz"]
        if got != want:
            fail(f'{c["name"]}: reports a kernel clock of {got} and was given '
                 f"{want}")

    # ---- 10. AND THE MODEL ITSELF MUST BE ABLE TO LIE ----------------- #
    #
    # Four of the sixteen cases exist only because the model can hand back
    # something other than what was sent. If it could not, every case would
    # pass and the comparison would be untested. So the mutations are counted.
    mutated = {c["asked"]["mutation"] for c in cases
               if c["asked"]["mutation"]}
    if len(mutated) < 3:
        fail(f"the model performs only {len(mutated)} kinds of mutation, so "
             f"the comparison is barely exercised")
    for c in cases:
        if c["asked"]["mutation"] and c["result"]["ok"]:
            fail(f'{c["name"]}: the controller handed back something altered '
                 f"and the experiment still reported success")

    if failures:
        print(f"test_loopback: {len(failures)} failure(s)")
        return 1

    done = sum(1 for c in cases if c["result"]["ok"])
    accesses = sum(c["accesses"] for c in cases)
    print(f"ok  {len(cases)} experiments, {done} round trips and "
          f"{len(cases) - done} refused, all {len(doc['whys'])} reasons "
          f"reached, {len(mutated)} kinds of lie from the controller all "
          f"caught, {accesses} accesses with every argument-only refusal "
          f"costing none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
