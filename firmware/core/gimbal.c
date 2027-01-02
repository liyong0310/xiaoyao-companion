/*
 * 小药机器人固件 —— 平台无关 C 核心：云台二自由度舵机控制状态机实现
 */
#include "gimbal.h"

static void gimbal_zero(xf_gimbal_t *g)
{
    uint32_t i;
    uint8_t *raw = (uint8_t *)g;
    for (i = 0; i < (uint32_t)sizeof(*g); ++i) {
        raw[i] = 0;
    }
}

static uint32_t gimbal_abs(int32_t v)
{
    /* 避免 abs(INT32_MIN) 溢出 UB */
    if (v < 0) {
        return (uint32_t)(-(v + 1)) + 1u;
    }
    return (uint32_t)v;
}

static void gimbal_emit(xf_gimbal_t *g, uint8_t code, uint8_t detail, uint16_t arg, uint32_t now_ms)
{
    xf_event_t ev;
    uint8_t slot;
    ev.event_code = code;
    ev.detail = detail;
    ev.arg = arg;
    ev.timestamp_ms = now_ms;

    if (g->event_count >= XF_GIMBAL_EVENT_QUEUE_LEN) {
        g->event_head = (uint8_t)((g->event_head + 1u) % XF_GIMBAL_EVENT_QUEUE_LEN);
        g->event_count = (uint8_t)(XF_GIMBAL_EVENT_QUEUE_LEN - 1u);
        g->event_dropped++;
    }
    slot = (uint8_t)((g->event_head + g->event_count) % XF_GIMBAL_EVENT_QUEUE_LEN);
    g->event_queue[slot] = ev;
    g->event_count++;

    g->last_event.event_code = code;
    g->last_event.detail = detail;
    g->last_event.arg = arg;
    g->last_event.timestamp_ms = now_ms;
    g->has_event = true;
    g->last_event_ms = now_ms;
}

bool xf_gimbal_pop_event(xf_gimbal_t *g, xf_event_t *out)
{
    if (g == 0 || out == 0 || g->event_count == 0u) {
        return false;
    }
    *out = g->event_queue[g->event_head];
    g->event_head = (uint8_t)((g->event_head + 1u) % XF_GIMBAL_EVENT_QUEUE_LEN);
    g->event_count--;
    return true;
}

static void gimbal_ack_set(xf_ack_reply_t *ack, uint8_t cmd, xf_result_t result, uint16_t detail)
{
    if (ack == 0) {
        return;
    }
    ack->expect_ack = true;
    ack->ack.ack_cmd = cmd;
    ack->ack.result = (uint8_t)result;
    ack->ack.detail = detail;
}

static bool gimbal_abort_ota_on_stop(xf_gimbal_t *g, uint32_t now_ms)
{
    bool aborted = false;
    if (g->ota != 0) {
        aborted = xf_ota_force_abort(g->ota, now_ms);
        g->ota_busy = xf_ota_is_busy(g->ota);
        if (aborted) {
            gimbal_emit(g, XF_GEVT_OTA_RESULT, (uint8_t)XF_OTA_RES_ERR_ABORTED, 0u, now_ms);
        }
    }
    return aborted;
}

static void gimbal_latch_estop(xf_gimbal_t *g, uint8_t source_bit, uint8_t detail, uint16_t arg, uint32_t now_ms)
{
    bool newly = ((g->estop_state & source_bit) == 0u) || (g->state != XF_GSTATE_ESTOP_LATCHED);
    g->estop_state |= source_bit;
    g->state = XF_GSTATE_ESTOP_LATCHED;
    g->target_pan_ddeg = g->actual_pan_ddeg;
    g->target_tilt_ddeg = g->actual_tilt_ddeg;
    g->pan_step_frac = 0u;
    g->tilt_step_frac = 0u;
    g->cmd_speed_ddeg_s = 0;
    g->torque_enabled = true; /* B5：急停锁存保持位置、不卸力 */
    (void)gimbal_abort_ota_on_stop(g, now_ms);
    if (newly) {
        gimbal_emit(g, XF_GEVT_ESTOP, detail, arg, now_ms);
    }
}

static void gimbal_latch_fault(xf_gimbal_t *g, uint8_t cause_bit, uint8_t fault_bit,
                               uint8_t event_code, uint8_t detail, uint16_t arg, uint32_t now_ms)
{
    g->fault_cause_mask |= cause_bit;
    g->fault_latch_bits |= fault_bit;
    g->fault_flags |= fault_bit;
    if (g->state != XF_GSTATE_ESTOP_LATCHED) {
        g->state = XF_GSTATE_FAULT_LATCHED;
    }
    g->target_pan_ddeg = g->actual_pan_ddeg;
    g->target_tilt_ddeg = g->actual_tilt_ddeg;
    g->pan_step_frac = 0u;
    g->tilt_step_frac = 0u;
    g->cmd_speed_ddeg_s = 0;
    g->torque_enabled = true; /* 保持位置，不卸力 */
    (void)gimbal_abort_ota_on_stop(g, now_ms);
    gimbal_emit(g, event_code, detail, arg, now_ms);
}

/*
 * 朝目标角按速度上限推进（0.1°/s * ms / 1000）；到达返回 true。
 * 使用 *frac（0..999）累积小数余数并用 uint64_t 计算，保证 dt=1ms / 低速时也能按
 * 累计时间正确步进（不会因单次 max_step 恒为 0 而失速并误触归零超时）。
 */
static bool gimbal_step_axis(int16_t *actual, int16_t target, uint16_t speed_ddeg_s, uint32_t dt,
                             uint32_t *frac)
{
    int32_t delta = (int32_t)target - (int32_t)(*actual);
    uint32_t adelta;
    uint64_t acc;
    uint32_t max_step;

    if (delta == 0) {
        *frac = 0u;
        return true;
    }
    adelta = gimbal_abs(delta);
    acc = (uint64_t)(*frac) + (uint64_t)speed_ddeg_s * (uint64_t)dt;
    max_step = (uint32_t)(acc / 1000u);
    *frac = (uint32_t)(acc % 1000u);
    if (max_step == 0u) {
        return false;
    }
    if (adelta <= max_step) {
        *actual = target;
        *frac = 0u;
        return true;
    }
    if (delta > 0) {
        *actual = (int16_t)((int32_t)(*actual) + (int32_t)max_step);
    } else {
        *actual = (int16_t)((int32_t)(*actual) - (int32_t)max_step);
    }
    if (*actual == target) {
        *frac = 0u;
        return true;
    }
    return false;
}

void xf_gimbal_init(xf_gimbal_t *g, uint32_t now_ms)
{
    if (g == 0) {
        return;
    }
    gimbal_zero(g);
    g->state = XF_GSTATE_BOOT;
    g->max_speed_ddeg_s = (uint16_t)XF_G_DEFAULT_MAX_SPEED_DDEG_S;
    g->cmd_speed_ddeg_s = 0;
    g->actual_pan_ddeg = (int16_t)XF_G_HOME_PAN_DDEG;
    g->actual_tilt_ddeg = (int16_t)XF_G_HOME_TILT_DDEG;
    g->target_pan_ddeg = g->actual_pan_ddeg;
    g->target_tilt_ddeg = g->actual_tilt_ddeg;
    g->last_valid_rx_ms = now_ms;
    g->last_tick_ms = now_ms;
    g->home_timeout_ms = XF_G_HOME_TIMEOUT_MS;
    g->servo_temp_c = 0xFFu;
    g->allow_remote_clear_estop = false;
    g->torque_enabled = true; /* 上电即保持，不卸力 */
}

void xf_gimbal_boot_complete(xf_gimbal_t *g, uint32_t now_ms)
{
    if (g == 0) {
        return;
    }
    g->last_valid_rx_ms = now_ms;
    g->last_tick_ms = now_ms;
    if (g->state == XF_GSTATE_BOOT) {
        if (g->physical_estop_active) {
            g->estop_state |= XF_ESTOP_SRC_PHYSICAL;
            g->state = XF_GSTATE_ESTOP_LATCHED;
            gimbal_emit(g, XF_GEVT_ESTOP, 1u, 0u, now_ms);
        } else {
            g->state = XF_GSTATE_IDLE_HOLD;
        }
    }
}

void xf_gimbal_set_allow_remote_clear(xf_gimbal_t *g, bool allow)
{
    if (g != 0) {
        g->allow_remote_clear_estop = allow;
    }
}

void xf_gimbal_attach_ota(xf_gimbal_t *g, xf_ota_t *ota)
{
    if (g != 0) {
        g->ota = ota;
        g->ota_busy = xf_ota_is_busy(ota);
    }
}

void xf_gimbal_note_link_activity(xf_gimbal_t *g, uint32_t now_ms)
{
    if (g == 0) {
        return;
    }
    if (g->state != XF_GSTATE_ESTOP_LATCHED && g->state != XF_GSTATE_FAULT_LATCHED) {
        g->last_valid_rx_ms = now_ms;
    }
}

void xf_gimbal_update_physical_estop(xf_gimbal_t *g, bool active, uint32_t now_ms)
{
    if (g == 0) {
        return;
    }
    g->physical_estop_active = active;
    if (active) {
        gimbal_latch_estop(g, XF_ESTOP_SRC_PHYSICAL, 1u, 0u, now_ms);
    }
}

void xf_gimbal_report_blocked(xf_gimbal_t *g, uint8_t axis, uint16_t load, uint32_t now_ms)
{
    if (g == 0) {
        return;
    }
    if (g->state == XF_GSTATE_HOMING) {
        /* L-R3：HOMING 受阻只上报 HOMING_FAILED（arg=2），不先发 BLOCKED 再被覆盖 */
        gimbal_latch_fault(g, XF_GCAUSE_HOME_FAILED, XF_GFAULT_HOME_FAILED,
                           XF_GEVT_HOMING_FAILED, axis, 2u, now_ms);
        return;
    }
    if (g->state == XF_GSTATE_MOVING) {
        g->state = XF_GSTATE_BLOCKED_LIMIT;
        g->fault_cause_mask |= XF_GCAUSE_BLOCKED;
        g->fault_latch_bits |= XF_GFAULT_BLOCKED;
        g->fault_flags |= XF_GFAULT_BLOCKED;
        g->target_pan_ddeg = g->actual_pan_ddeg;
        g->target_tilt_ddeg = g->actual_tilt_ddeg;
        g->pan_step_frac = 0u;
        g->tilt_step_frac = 0u;
        g->cmd_speed_ddeg_s = 0;
        g->torque_enabled = true;
        gimbal_emit(g, XF_GEVT_BLOCKED, axis, load, now_ms);
    }
}

void xf_gimbal_report_servo_fault(xf_gimbal_t *g, uint8_t servo_id, uint16_t code, uint32_t now_ms)
{
    if (g == 0) {
        return;
    }
    gimbal_latch_fault(g, XF_GCAUSE_SERVO, XF_GFAULT_SERVO, XF_GEVT_SERVO_FAULT,
                       servo_id, code, now_ms);
}

void xf_gimbal_clear_fault_cause(xf_gimbal_t *g, uint8_t cause_bit)
{
    uint8_t clear_mask = 0u;
    if (g == 0) {
        return;
    }
    /* 按位清除：支持一次传入多个原因位（如 BLOCKED|LIMIT） */
    g->fault_cause_mask &= (uint8_t)(~cause_bit);

    if (cause_bit & XF_GCAUSE_BLOCKED) {
        clear_mask |= XF_GFAULT_BLOCKED;
    }
    if (cause_bit & XF_GCAUSE_LIMIT) {
        clear_mask |= XF_GFAULT_LIMIT;
    }
    if (cause_bit & XF_GCAUSE_SERVO) {
        clear_mask |= XF_GFAULT_SERVO;
    }
    if (cause_bit & XF_GCAUSE_HOME_FAILED) {
        clear_mask |= XF_GFAULT_HOME_FAILED;
    }

    /* FAULT_LATCHED / ESTOP_LATCHED 下保留故障指示直到 CLEAR_ESTOP；
     * 仅 BLOCKED_LIMIT/IDLE_HOLD 等未锁存态才同步清除 fault_flags 与锁存位。 */
    if (g->state != XF_GSTATE_FAULT_LATCHED && g->state != XF_GSTATE_ESTOP_LATCHED) {
        g->fault_flags &= (uint8_t)(~clear_mask);
        g->fault_latch_bits &= (uint8_t)(~clear_mask);
    }
    if (g->state == XF_GSTATE_BLOCKED_LIMIT && g->fault_cause_mask == 0u) {
        /* 障碍已消除：退出 BLOCKED_LIMIT 回到保持态，仍需新的目标角度指令才运动 */
        g->state = XF_GSTATE_IDLE_HOLD;
        g->torque_enabled = true;
    }
}

void xf_gimbal_tick(xf_gimbal_t *g, uint32_t now_ms)
{
    uint32_t elapsed;
    uint32_t dt;
    bool arrived_pan = true;
    bool arrived_tilt = true;
    uint16_t speed;

    if (g == 0) {
        return;
    }
    dt = (uint32_t)(now_ms - g->last_tick_ms);
    g->last_tick_ms = now_ms;

    /* 驱动 OTA 超时检测并同步 busy/事件（H-R2） */
    if (g->ota != 0) {
        uint8_t prev_ota_state = g->ota->state;
        xf_ota_tick(g->ota, now_ms);
        if (prev_ota_state == XF_OTA_STATE_RECEIVING && g->ota->state == XF_OTA_STATE_FAILED) {
            gimbal_emit(g, XF_GEVT_OTA_RESULT, g->ota->result, 0u, now_ms);
        }
        g->ota_busy = xf_ota_is_busy(g->ota);
    }

    switch (g->state) {
    case XF_GSTATE_MOVING:
        elapsed = (uint32_t)(now_ms - g->last_valid_rx_ms);
        if (elapsed > XF_G_LOST_TIMEOUT_MS) {
            /* B5：失联保持当前位置、不卸力 */
            g->state = XF_GSTATE_LOST_HOLD;
            g->target_pan_ddeg = g->actual_pan_ddeg;
            g->target_tilt_ddeg = g->actual_tilt_ddeg;
            g->pan_step_frac = 0u;
            g->tilt_step_frac = 0u;
            g->cmd_speed_ddeg_s = 0;
            g->fault_flags |= XF_GFAULT_COMM_LOST;
            g->torque_enabled = true;
            gimbal_emit(g, XF_GEVT_COMM_TIMEOUT, 0u,
                        (elapsed > 0xFFFFu) ? 0xFFFFu : (uint16_t)elapsed, now_ms);
            return;
        }
        break;
    case XF_GSTATE_HOMING:
        elapsed = (uint32_t)(now_ms - g->last_valid_rx_ms);
        if (elapsed > XF_G_LOST_TIMEOUT_MS) {
            g->state = XF_GSTATE_LOST_HOLD;
            g->target_pan_ddeg = g->actual_pan_ddeg;
            g->target_tilt_ddeg = g->actual_tilt_ddeg;
            g->pan_step_frac = 0u;
            g->tilt_step_frac = 0u;
            g->cmd_speed_ddeg_s = 0;
            g->fault_flags |= XF_GFAULT_COMM_LOST;
            g->torque_enabled = true;
            gimbal_emit(g, XF_GEVT_COMM_TIMEOUT, 0u,
                        (elapsed > 0xFFFFu) ? 0xFFFFu : (uint16_t)elapsed, now_ms);
            return;
        }
        if ((uint32_t)(now_ms - g->homing_start_ms) > g->home_timeout_ms) {
            gimbal_latch_fault(g, XF_GCAUSE_HOME_FAILED, XF_GFAULT_HOME_FAILED,
                               XF_GEVT_HOMING_FAILED, 0u, 1u, now_ms);
            return;
        }
        break;
    case XF_GSTATE_LOST_HOLD:
    case XF_GSTATE_IDLE_HOLD:
    case XF_GSTATE_BLOCKED_LIMIT:
    case XF_GSTATE_ESTOP_LATCHED:
    case XF_GSTATE_FAULT_LATCHED:
    case XF_GSTATE_BOOT:
    default:
        return;
    }

    /* 推进运动：按实际 tick 间隔 dt 计算步长（不超速度上限） */
    if (g->state == XF_GSTATE_HOMING) {
        speed = (uint16_t)XF_G_HOME_SPEED_DDEG_S;
        if (speed > g->max_speed_ddeg_s) {
            speed = g->max_speed_ddeg_s;
        }
    } else {
        speed = g->cmd_speed_ddeg_s;
        if (speed == 0u || speed > g->max_speed_ddeg_s) {
            speed = g->max_speed_ddeg_s;
        }
    }
    arrived_pan = gimbal_step_axis(&g->actual_pan_ddeg, g->target_pan_ddeg, speed, dt, &g->pan_step_frac);
    arrived_tilt = gimbal_step_axis(&g->actual_tilt_ddeg, g->target_tilt_ddeg, speed, dt, &g->tilt_step_frac);

    if (arrived_pan && arrived_tilt) {
        if (g->state == XF_GSTATE_HOMING) {
            g->state = XF_GSTATE_IDLE_HOLD;
            g->cmd_speed_ddeg_s = 0;
            g->torque_enabled = true;
            gimbal_emit(g, XF_GEVT_HOME_DONE, 0u, 0u, now_ms);
        } else if (g->state == XF_GSTATE_MOVING) {
            g->state = XF_GSTATE_IDLE_HOLD;
            g->cmd_speed_ddeg_s = 0;
            g->torque_enabled = true;
        }
    }
}

xf_result_t xf_gimbal_handle_frame(xf_gimbal_t *g, const xf_frame_t *f, uint32_t now_ms, xf_ack_reply_t *ack)
{
    if (g == 0 || f == 0) {
        return XF_RES_INVALID_ARG;
    }
    if (ack != 0) {
        ack->expect_ack = false;
        ack->ack.ack_cmd = 0;
        ack->ack.result = 0;
        ack->ack.detail = 0;
    }

    switch (f->cmd) {
    case XF_CMD_ESTOP: {
        xf_estop_t m;
        if (f->len != 1u || !xf_dec_estop(f->payload, f->len, &m)) {
            xf_gimbal_on_rx_error(g, now_ms, 1u, f->cmd);
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        if (m.reason == 0xFFu) {
            xf_gimbal_on_rx_error(g, now_ms, 3u, 0xFFu);
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        gimbal_latch_estop(g, XF_ESTOP_SRC_SOFTWARE, 2u, (uint16_t)m.reason, now_ms);
        gimbal_ack_set(ack, f->cmd, XF_RES_OK, 0u);
        return XF_RES_OK;
    }
    case XF_CMD_CLEAR_ESTOP: {
        xf_confirm_t m;
        if (f->len != 1u || !xf_dec_confirm(f->payload, f->len, &m)) {
            xf_gimbal_on_rx_error(g, now_ms, 1u, f->cmd);
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        if (m.confirm != 0xA5u) {
            xf_gimbal_on_rx_error(g, now_ms, 3u, (uint16_t)m.confirm);
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_CONFIRM, 0u);
            return XF_RES_REJECTED_CONFIRM;
        }
        if (g->state != XF_GSTATE_ESTOP_LATCHED && g->state != XF_GSTATE_FAULT_LATCHED) {
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, XF_DETAIL_NOT_LATCHED);
            return XF_RES_REJECTED_STATE;
        }
        if (!g->allow_remote_clear_estop) {
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, XF_DETAIL_REMOTE_CLEAR_DISABLED);
            return XF_RES_REJECTED_STATE;
        }
        if (g->physical_estop_active) {
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_CONFIRM, XF_DETAIL_PHYSICAL_ESTOP_ACTIVE);
            return XF_RES_REJECTED_CONFIRM;
        }
        if (g->fault_cause_mask != 0u) {
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_CONFIRM, XF_DETAIL_FAULT_ACTIVE);
            return XF_RES_REJECTED_CONFIRM;
        }
        g->estop_state = 0u;
        g->fault_flags &= (uint8_t)(~g->fault_latch_bits);
        g->fault_latch_bits = 0u;
        g->fault_cause_mask = 0u;
        g->state = XF_GSTATE_IDLE_HOLD;
        g->target_pan_ddeg = g->actual_pan_ddeg;
        g->target_tilt_ddeg = g->actual_tilt_ddeg;
        g->cmd_speed_ddeg_s = 0;
        g->torque_enabled = true;
        gimbal_emit(g, XF_GEVT_ESTOP_CLEARED, 2u, 0u, now_ms);
        gimbal_ack_set(ack, f->cmd, XF_RES_OK, 0u);
        return XF_RES_OK;
    }
    case XF_CMD_GIMBAL_SET_ANGLE: {
        xf_gimbal_set_angle_t m;
        uint16_t speed;
        uint8_t axis = 0;
        int16_t bad_value = 0;
        if (f->len != 7u || !xf_dec_gimbal_set_angle(f->payload, f->len, &m)) {
            xf_gimbal_on_rx_error(g, now_ms, 1u, f->cmd);
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        if (m.flags & 0xFEu) {
            xf_gimbal_on_rx_error(g, now_ms, 3u, (uint16_t)m.flags);
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        if (m.pan_ddeg < XF_G_PAN_MIN_DDEG || m.pan_ddeg > XF_G_PAN_MAX_DDEG) {
            axis = 1u;
            bad_value = m.pan_ddeg;
        } else if (m.tilt_ddeg < XF_G_TILT_MIN_DDEG || m.tilt_ddeg > XF_G_TILT_MAX_DDEG) {
            axis = 2u;
            bad_value = m.tilt_ddeg;
        } else if (m.speed_ddeg_s > g->max_speed_ddeg_s) {
            axis = 3u;
            bad_value = (int16_t)m.speed_ddeg_s;
        }
        if (axis != 0u) {
            gimbal_emit(g, XF_GEVT_LIMIT_REJECTED, axis, (uint16_t)bad_value, now_ms);
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, (uint16_t)axis);
            return XF_RES_REJECTED_RANGE;
        }
        if (g->state == XF_GSTATE_BOOT || g->state == XF_GSTATE_ESTOP_LATCHED ||
            g->state == XF_GSTATE_FAULT_LATCHED || g->state == XF_GSTATE_BLOCKED_LIMIT) {
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, (uint16_t)g->state);
            return XF_RES_REJECTED_STATE;
        }
        if (g->ota != 0) {
            g->ota_busy = xf_ota_is_busy(g->ota);
        }
        if (g->ota_busy) {
            gimbal_ack_set(ack, f->cmd, XF_RES_BUSY, XF_DETAIL_OTA_BUSY);
            return XF_RES_BUSY;
        }
        speed = (m.speed_ddeg_s == 0u) ? g->max_speed_ddeg_s : m.speed_ddeg_s;
        g->target_pan_ddeg = m.pan_ddeg;
        g->target_tilt_ddeg = m.tilt_ddeg;
        /* L-R4：新目标/换向清零步进余数，避免旧方向小数余数带入新运动 */
        g->pan_step_frac = 0u;
        g->tilt_step_frac = 0u;
        g->cmd_speed_ddeg_s = speed;
        g->state = XF_GSTATE_MOVING;
        g->last_valid_rx_ms = now_ms;
        g->fault_flags &= (uint8_t)(~XF_GFAULT_COMM_LOST);
        g->torque_enabled = true;
        gimbal_ack_set(ack, f->cmd, XF_RES_OK, 0u);
        return XF_RES_OK;
    }
    case XF_CMD_GIMBAL_HOME:
        if (f->len != 0u) {
            xf_gimbal_on_rx_error(g, now_ms, 1u, f->cmd);
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        if (g->state == XF_GSTATE_BOOT || g->state == XF_GSTATE_ESTOP_LATCHED ||
            g->state == XF_GSTATE_FAULT_LATCHED || g->state == XF_GSTATE_BLOCKED_LIMIT) {
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, (uint16_t)g->state);
            return XF_RES_REJECTED_STATE;
        }
        if (g->ota != 0) {
            g->ota_busy = xf_ota_is_busy(g->ota);
        }
        if (g->ota_busy) {
            gimbal_ack_set(ack, f->cmd, XF_RES_BUSY, XF_DETAIL_OTA_BUSY);
            return XF_RES_BUSY;
        }
        g->target_pan_ddeg = (int16_t)XF_G_HOME_PAN_DDEG;
        g->target_tilt_ddeg = (int16_t)XF_G_HOME_TILT_DDEG;
        g->pan_step_frac = 0u;
        g->tilt_step_frac = 0u;
        g->cmd_speed_ddeg_s = (uint16_t)XF_G_HOME_SPEED_DDEG_S;
        g->state = XF_GSTATE_HOMING;
        g->homing_start_ms = now_ms;
        g->last_valid_rx_ms = now_ms;
        g->fault_flags &= (uint8_t)(~XF_GFAULT_COMM_LOST);
        g->torque_enabled = true;
        gimbal_ack_set(ack, f->cmd, XF_RES_OK, 0u);
        return XF_RES_OK;
    case XF_CMD_GIMBAL_STOP:
        if (f->len != 0u) {
            xf_gimbal_on_rx_error(g, now_ms, 1u, f->cmd);
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        if (g->state == XF_GSTATE_BOOT || g->state == XF_GSTATE_ESTOP_LATCHED ||
            g->state == XF_GSTATE_FAULT_LATCHED || g->state == XF_GSTATE_BLOCKED_LIMIT) {
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, (uint16_t)g->state);
            return XF_RES_REJECTED_STATE;
        }
        g->target_pan_ddeg = g->actual_pan_ddeg;
        g->target_tilt_ddeg = g->actual_tilt_ddeg;
        g->pan_step_frac = 0u;
        g->tilt_step_frac = 0u;
        g->cmd_speed_ddeg_s = 0;
        g->state = XF_GSTATE_IDLE_HOLD;
        g->last_valid_rx_ms = now_ms;
        g->fault_flags &= (uint8_t)(~XF_GFAULT_COMM_LOST);
        g->torque_enabled = true;
        gimbal_ack_set(ack, f->cmd, XF_RES_OK, 0u);
        return XF_RES_OK;
    case XF_CMD_GIMBAL_OTA_BEGIN:
    case XF_CMD_GIMBAL_OTA_DATA:
    case XF_CMD_GIMBAL_OTA_END:
    case XF_CMD_GIMBAL_OTA_ABORT:
        if (g->state != XF_GSTATE_IDLE_HOLD) {
            if (f->cmd == XF_CMD_GIMBAL_OTA_DATA) {
                xf_gimbal_on_rx_error(g, now_ms, 4u, f->cmd);
                return XF_RES_REJECTED_STATE;
            }
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, (uint16_t)XF_OTA_RES_ERR_STATE);
            return XF_RES_REJECTED_STATE;
        }
        if (g->ota == 0) {
            gimbal_ack_set(ack, f->cmd, XF_RES_UNSUPPORTED, (uint16_t)XF_OTA_RES_ERR_UNSUPPORTED);
            return XF_RES_UNSUPPORTED;
        }
        {
            xf_result_t r = xf_ota_handle_frame(g->ota, f, now_ms, ack);
            g->ota_busy = xf_ota_is_busy(g->ota);
            if (r == XF_RES_OK) {
                g->last_valid_rx_ms = now_ms;
            }
            return r;
        }
    case XF_CMD_GIMBAL_QUERY_VERSION:
        if (f->len != 0u) {
            xf_gimbal_on_rx_error(g, now_ms, 1u, f->cmd);
            gimbal_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        gimbal_ack_set(ack, f->cmd, XF_RES_OK, 0u);
        return XF_RES_OK;
    default:
        xf_gimbal_on_rx_error(g, now_ms, 3u, f->cmd);
        if ((f->cmd & 0x80u) == 0u) {
            gimbal_ack_set(ack, f->cmd, XF_RES_UNSUPPORTED, 0u);
        }
        return XF_RES_UNSUPPORTED;
    }
}

xf_result_t xf_gimbal_local_clear_estop(xf_gimbal_t *g, uint8_t confirm, uint32_t now_ms)
{
    if (g == 0) {
        return XF_RES_INVALID_ARG;
    }
    if (confirm != 0xA5u) {
        return XF_RES_REJECTED_CONFIRM;
    }
    if (g->state != XF_GSTATE_ESTOP_LATCHED && g->state != XF_GSTATE_FAULT_LATCHED) {
        return XF_RES_REJECTED_STATE;
    }
    if (g->physical_estop_active) {
        return XF_RES_REJECTED_CONFIRM;
    }
    if (g->fault_cause_mask != 0u) {
        return XF_RES_REJECTED_CONFIRM;
    }
    g->estop_state = 0u;
    g->fault_flags &= (uint8_t)(~g->fault_latch_bits);
    g->fault_latch_bits = 0u;
    g->fault_cause_mask = 0u;
    g->state = XF_GSTATE_IDLE_HOLD;
    g->target_pan_ddeg = g->actual_pan_ddeg;
    g->target_tilt_ddeg = g->actual_tilt_ddeg;
    g->cmd_speed_ddeg_s = 0;
    g->torque_enabled = true;
    gimbal_emit(g, XF_GEVT_ESTOP_CLEARED, 1u, 0u, now_ms);
    return XF_RES_OK;
}

void xf_gimbal_on_rx_error(xf_gimbal_t *g, uint32_t now_ms, uint8_t detail, uint16_t arg)
{
    if (g == 0) {
        return;
    }
    /* 云台事件表未单独定义 INVALID_CMD 事件，复用底盘 0x07 事件码记录非法帧（detail 同底盘定义） */
    gimbal_emit(g, XF_EVT_INVALID_CMD_REJECTED, detail, arg, now_ms);
}

bool xf_gimbal_can_start_ota(const xf_gimbal_t *g)
{
    bool busy;
    if (g == 0) {
        return false;
    }
    busy = (g->ota != 0) ? xf_ota_is_busy(g->ota) : g->ota_busy;
    return g->state == XF_GSTATE_IDLE_HOLD && !busy && !g->physical_estop_active;
}

void xf_gimbal_get_version_info(const xf_gimbal_t *g, xf_version_info_t *out)
{
    if (out == 0) {
        return;
    }
    out->hw_node = XF_HW_NODE_GIMBAL_MCU;
    out->protocol_ver = XF_PROTO_VERSION;
    out->fw_major = XF_FW_VERSION_MAJOR;
    out->fw_minor = XF_FW_VERSION_MINOR;
    out->fw_patch = XF_FW_VERSION_PATCH;
    out->boot_slot = 0xFFu;
    out->reset_reason = 0u;
    out->reserved = 0u;
    (void)g;
}

void xf_gimbal_build_telemetry(const xf_gimbal_t *g, xf_gimbal_telemetry_t *out)
{
    if (g == 0 || out == 0) {
        return;
    }
    out->actual_pan_ddeg = g->actual_pan_ddeg;
    out->actual_tilt_ddeg = g->actual_tilt_ddeg;
    out->state = (uint8_t)g->state;
    out->fault_flags = g->fault_flags;
    out->servo_temp_c = g->servo_temp_c;
    out->reserved = 0u;
}
