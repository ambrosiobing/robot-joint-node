/* loopback.c: the experiment. See loopback.h for why it is shaped this way.
 *
 * Four things happen here and nothing else: a plan is built, the plan is
 * walked, one frame is sent, and the queue is polled until that frame comes
 * back or the bound runs out. Every one of those four is somebody else's
 * function, and what this file contributes is the order, the bound and the
 * comparison.
 */
#include "loopback.h"

const char *lb_reason(lb_why_t why)
{
    switch (why) {
    case LB_OK:                return "ok";
    case LB_BAD_ARGS:          return "bad-args";
    case LB_INDISTINGUISHABLE: return "indistinguishable-frame";
    case LB_PLAN:              return "plan";
    case LB_BRINGUP:           return "bringup";
    case LB_SEND:              return "send";
    case LB_NOTHING:           return "nothing-arrived";
    case LB_RECEIVE:           return "receive";
    case LB_MISMATCH:          return "mismatch";
    case LB_WHY_COUNT:
    default:                   return "unknown";
    }
}

const char *lb_field_name(lb_field_t field)
{
    switch (field) {
    case LB_FIELD_NONE:    return "none";
    case LB_FIELD_ID:      return "identifier";
    case LB_FIELD_FORMAT:  return "format";
    case LB_FIELD_LENGTH:  return "length";
    case LB_FIELD_PAYLOAD: return "payload";
    case LB_FIELD_FD:      return "fd";
    case LB_FIELD_BRS:     return "brs";
    case LB_FIELD_COUNT:
    default:               return "unknown";
    }
}

bool lb_frame_distinguishes(const frame_t *f, bool extended)
{
    if (f == 0) {
        return false;
    }
    /* Eighteen zero words parse as a classic frame, identifier 0, no payload,
     * standard format. A frame that differs from that in ANY field can tell a
     * loopback from an element nobody wrote. */
    if (f->id != 0u) {
        return true;
    }
    if (f->len != 0u) {
        return true;
    }
    if (f->fd || f->brs || extended) {
        return true;
    }
    return false;
}

static bool refuse(lb_t *out, lb_why_t why)
{
    out->why = why;
    out->ok = false;
    return false;
}

/* Which field disagrees, in the order a reader wants them: the two that mean
 * "a different frame with the same number" first, then the payload. */
static lb_field_t first_difference(const frame_t *a, bool a_ext,
                                   const frame_t *b, bool b_ext)
{
    if (a->id != b->id) {
        return LB_FIELD_ID;
    }
    if (a_ext != b_ext) {
        return LB_FIELD_FORMAT;
    }
    if (a->fd != b->fd) {
        return LB_FIELD_FD;
    }
    /* BRS is meaningless without FD, so it is only compared when both say FD.
     * Comparing it on a classic frame would report a difference in a field
     * neither frame has. */
    if (a->fd && b->fd && a->brs != b->brs) {
        return LB_FIELD_BRS;
    }
    if (a->len != b->len) {
        return LB_FIELD_LENGTH;
    }
    for (uint32_t i = 0u; i < a->len && i < FRAME_FD_MAX; i++) {
        if (a->data[i] != b->data[i]) {
            return LB_FIELD_PAYLOAD;
        }
    }
    return LB_FIELD_NONE;
}

bool lb_run(const fdcan_config_t *cfg, const msgram_layout_t *lay,
            const msgram_map_t *map, const fdcan_io_t *io, uint32_t ram_base,
            const frame_t *f, bool extended, uint32_t marker,
            uint32_t poll_limit, lb_t *out)
{
    fdcan_step_t steps[FDCAN_PLAN_MAX];
    uint32_t count = 0u;

    if (out == 0) {
        return false;
    }
    out->run.ok = false;
    out->run.step = 0u;
    out->run.steps_done = 0u;
    out->run.name = 0;
    out->kernel_hz = (cfg != 0) ? cfg->kernel_hz : 0u;
    out->steps = 0u;
    out->polls = 0u;
    out->field = LB_FIELD_NONE;
    out->back_extended = false;
    out->why = LB_OK;
    out->ok = false;

    if (cfg == 0 || lay == 0 || map == 0 || io == 0 || f == 0
        || io->read == 0 || io->write == 0) {
        return refuse(out, LB_BAD_ARGS);
    }
    /* A BOUND OF NONE IS THE BUG THE BOUND EXISTS TO PREVENT. See loopback.h:
     * an unbounded poll on a board with one serial port prints nothing, which
     * reads exactly like a part that never started. */
    if (poll_limit == 0u) {
        return refuse(out, LB_BAD_ARGS);
    }
    if (!lb_frame_distinguishes(f, extended)) {
        return refuse(out, LB_INDISTINGUISHABLE);
    }

    /* 1. The plan. Refused before any access, because a bit timing that cannot
     * be solved exactly is a reason not to start rather than something to
     * approximate. */
    if (!fdcan_plan(cfg, lay, steps, FDCAN_PLAN_MAX, &count, &out->timing)) {
        return refuse(out, LB_PLAN);
    }
    out->steps = count;

    /* 2. The bring-up. `run` carries the failing step and its own name, which
     * is why a failure here is reported rather than summarised. */
    if (!fdcan_run(steps, count, io, &out->run)) {
        return refuse(out, LB_BRINGUP);
    }

    /* 3. The send. */
    if (!txrx_send(lay, map, io, ram_base, f, extended, marker, &out->sent)) {
        return refuse(out, LB_SEND);
    }

    /* 4. The poll, bounded. An empty queue is the expected answer for the
     * first few attempts: the controller has to shift the frame out and back
     * in. Any OTHER refusal is a fault and stops at once, because polling
     * through it would turn a diagnosable failure into a timeout. */
    /* THE BOUND IS THE LOOP'S OWN CONDITION, and it is live. A first version
     * put the limit check inside the body and returned from there, which left
     * `polls <= poll_limit` in the header as a condition that could never be
     * false: a dead bound in the one loop whose whole subject is its bound. */
    while (out->polls < poll_limit) {
        out->polls++;
        if (txrx_receive(lay, map, io, ram_base, &out->back,
                         &out->back_extended, &out->got)) {
            break;
        }
        if (out->got.why != TXRX_QUEUE_EMPTY) {
            return refuse(out, LB_RECEIVE);
        }
    }
    if (!out->got.ok) {
        return refuse(out, LB_NOTHING);
    }

    /* 5. The comparison, which is the whole experiment. A frame that came back
     * is not evidence; a frame that came back and matches in every field is. */
    out->field = first_difference(f, extended, &out->back,
                                  out->back_extended);
    if (out->field != LB_FIELD_NONE) {
        return refuse(out, LB_MISMATCH);
    }

    out->why = LB_OK;
    out->ok = true;
    return true;
}
