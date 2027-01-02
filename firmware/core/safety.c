/*
 * 小药机器人固件 —— 平台无关 C 核心：底盘安全监管状态机实现
 */
#include "safety.h"

static void safety_zero(xf_safety_t *s)
{
    uint32_t i;
    uint8_t *raw = (uint8_t *)s;
    for (i = 0; i < (uint32_t)sizeof(*s); ++i) {
        raw[i] = 0;
    }
}

static uint32_t safety_abs_i32(int32_t v)
{
    /* 避免 abs(INT32_MIN) 溢出 UB：先加 1 取负再转无符号 */
    if (v < 0) {
        return (uint32_t)(-(v + 1)) + 1u;
    }
    return (uint32_t)v;
}

static uint16_t safety_arg_u32(uint32_t v)
{
    return (v <= 65534u) ? (uint16_t)v : 0xFFFFu;
}

static int16_t safety_front_min(const xf_safety_t *s, bool *any_valid, bool *any_invalid)
{
    int16_t min = 0;
    bool valid = false;
    bool invalid = false;
    uint8_t i;
    for (i = 0; i < s->front_sensor_count && i < XF_OBSTACLE_MAX_SENSORS; ++i) {
        int16_t d = s->front_mm[i];
        if (d > 0) {
            if (!valid || d < min) {
                min = d;
            }
            valid = true;
        } else {
            invalid = true;
        }
    }
    if (any_valid != 0) {
        *any_valid = valid;
    }
    if (any_invalid != 0) {
        *any_invalid = invalid;
    }
    return valid ? min : 0;
}

static void safety_emit(xf_safety_t *s, uint8_t code, uint8_t detail, uint16_t arg, uint32_t now_ms)
{
    xf_event_t ev;
    uint8_t slot;
    ev.event_code = code;
    ev.detail = detail;
    ev.arg = arg;
    ev.timestamp_ms = now_ms;

    if (s->event_count >= XF_EVENT_QUEUE_LEN) {
        /* 队列满：丢弃最旧事件并记录计数，保留最近事件 */
        s->event_head = (uint8_t)((s->event_head + 1u) % XF_EVENT_QUEUE_LEN);
        s->event_count = (uint8_t)(XF_EVENT_QUEUE_LEN - 1u);
        s->event_dropped++;
    }
    slot = (uint8_t)((s->event_head + s->event_count) % XF_EVENT_QUEUE_LEN);
    s->event_queue[slot] = ev;
    s->event_count++;

    s->last_event.event_code = code;
    s->last_event.detail = detail;
    s->last_event.arg = arg;
    s->last_event.timestamp_ms = now_ms;
    s->has_event = true;
    s->last_event_ms = now_ms;
}

bool xf_safety_pop_event(xf_safety_t *s, xf_event_t *out)
{
    if (s == 0 || out == 0 || s->event_count == 0u) {
        return false;
    }
    *out = s->event_queue[s->event_head];
    s->event_head = (uint8_t)((s->event_head + 1u) % XF_EVENT_QUEUE_LEN);
    s->event_count--;
    return true;
}

static uint16_t safety_slow_limit(const xf_safety_t *s);

static bool safety_obstacle_stop_flag(const xf_safety_t *s)
{
    bool valid = false;
    bool invalid = false;
    int16_t min;
    if (s->cliff_detected || s->obstacle_sensor_fault) {
        return true;
    }
    min = safety_front_min(s, &valid, &invalid);
    /* 契约 7.1：前向任一路无效读数（<=0/超时）按传感器故障处理（M-R1） */
    if (s->front_sensor_count > 0 && (invalid || !valid)) {
        return true;
    }
    return valid && min <= XF_OBSTACLE_STOP_MM;
}

static void safety_update_aux(xf_safety_t *s)
{
    uint16_t aux = 0;
    bool valid = false;
    bool invalid = false;
    int16_t min = safety_front_min(s, &valid, &invalid);
    bool stop = safety_obstacle_stop_flag(s);
    bool slow = !stop && valid && !invalid && min <= XF_OBSTACLE_SLOW_MM;

    if (s->low_battery_warn_active) {
        aux |= XF_AUX_LOW_BATTERY_WARN;
    }
    if (s->low_battery_crit_active) {
        aux |= XF_AUX_LOW_BATTERY_CRITICAL;
    }
    if (stop) {
        aux |= XF_AUX_OBSTACLE_STOP;
    }
    if (slow) {
        aux |= XF_AUX_OBSTACLE_SLOW;
    }
    if (s->gimbal_estop_indicator) {
        aux |= XF_AUX_GIMBAL_ESTOP;
    }
    if (s->state == XF_STATE_READY || s->state == XF_STATE_RUNNING || s->state == XF_STATE_BRAKING) {
        aux |= XF_AUX_MOTOR_OUTPUT_ENABLED;
    }
    s->aux_flags = aux;
}

static void safety_reset_action(xf_safety_t *s)
{
    s->action_active = false;
    s->action_elapsed_ms = 0;
    s->action_distance_mm = 0;
    s->action_dist_frac = 0;
}

/*
 * 进入 BRAKING（H2）：
 *  - 不在此处清除 action_stop_latched（只能由零速指令或 CLEAR_ESTOP/ESTOP/FAULT 清除）；
 *  - 若已处于 BRAKING（如动作上限锁存后再次收到越界/非法帧/避障触发），不覆盖
 *    prev_state_before_brake，也不重复产生 BRAKE_APPLIED 事件；
 *  - 返回是否发生了状态切换；event_detail 为 BRAKE_APPLIED.detail（动作上限用 3）。
 */
static bool safety_begin_braking(xf_safety_t *s, uint8_t source, uint8_t event_detail,
                                 uint8_t prev_state, uint32_t now_ms)
{
    bool transitioned = (s->state != XF_STATE_BRAKING);
    if (transitioned) {
        s->prev_state_before_brake = prev_state;
        s->brake_source = source;
    }
    s->state = XF_STATE_BRAKING;
    s->cmd_linear_mm_s = 0;
    s->cmd_angular_ddeg_s = 0;
    s->actual_linear_mm_s = 0;
    s->actual_angular_ddeg_s = 0;
    safety_reset_action(s);
    if (transitioned) {
        safety_emit(s, XF_EVT_BRAKE_APPLIED, event_detail, 0u, now_ms);
    }
    return transitioned;
}

static void safety_note_valid(xf_safety_t *s)
{
    s->clean_window_has_valid = true;
}

static void safety_clear_comm_lost(xf_safety_t *s)
{
    s->comm_lost = false;
    s->fault_flags &= (uint8_t)(~XF_FAULT_COMM_LOST);
}

/*
 * H-R2：急停/故障时立即中止进行中的 OTA 会话并同步 ota_busy。
 * 返回是否实际中止（已上报 OTA_RESULT 事件由调用方顺序决定）。
 */
static bool safety_abort_ota_on_stop(xf_safety_t *s, uint32_t now_ms)
{
    bool aborted = false;
    if (s->ota != 0) {
        aborted = xf_ota_force_abort(s->ota, now_ms);
        s->ota_busy = xf_ota_is_busy(s->ota);
        if (aborted) {
            safety_emit(s, XF_EVT_OTA_RESULT, (uint8_t)XF_OTA_RES_ERR_ABORTED, 0u, now_ms);
        }
    }
    return aborted;
}

/* ---------- 生命周期 ---------- */
void xf_safety_init(xf_safety_t *s, uint32_t now_ms)
{
    if (s == 0) {
        return;
    }
    safety_zero(s);
    s->state = XF_STATE_BOOT;
    s->last_valid_rx_ms = now_ms;
    s->last_tick_ms = now_ms;
    s->last_event_ms = now_ms;
    s->max_linear_mm_s = (uint16_t)XF_DEFAULT_MAX_LINEAR_MM_S;
    s->max_angular_ddeg_s = (uint16_t)XF_DEFAULT_MAX_ANGULAR_DDEG_S;
    s->low_battery_warn_mv = (uint16_t)XF_DEFAULT_LOW_BATTERY_WARN_MV;
    s->low_battery_crit_mv = (uint16_t)XF_DEFAULT_LOW_BATTERY_CRIT_MV;
    s->boot_slot = 0xFFu; /* 0xFF=单区/不适用 */
    s->reset_reason = 0x00u;
    s->allow_remote_clear_estop = false; /* B8：默认不允许远程清除 */
    safety_update_aux(s);
}

void xf_safety_boot_complete(xf_safety_t *s, uint32_t now_ms)
{
    if (s == 0) {
        return;
    }
    /* 以自检完成时刻作为时间基准，避免长时间自检后被误判断联 */
    s->last_tick_ms = now_ms;
    s->last_valid_rx_ms = now_ms;
    if (s->state == XF_STATE_BOOT) {
        if (s->physical_estop_active) {
            s->estop_state |= XF_ESTOP_SRC_PHYSICAL;
            s->state = XF_STATE_ESTOP_LATCHED;
            safety_emit(s, XF_EVT_ESTOP_TRIGGERED, 1u, 0u, now_ms);
        } else {
            s->state = XF_STATE_SAFE;
        }
    }
    safety_update_aux(s);
}

void xf_safety_set_allow_remote_clear(xf_safety_t *s, bool allow)
{
    if (s != 0) {
        s->allow_remote_clear_estop = allow;
    }
}

void xf_safety_set_battery_thresholds(xf_safety_t *s, uint16_t warn_mv, uint16_t crit_mv)
{
    if (s == 0) {
        return;
    }
    if (warn_mv > 0u && crit_mv > 0u && crit_mv > warn_mv) {
        /* 临界阈值必须不高于告警阈值，否则忽略（保持原配置） */
        return;
    }
    s->low_battery_warn_mv = warn_mv;
    s->low_battery_crit_mv = crit_mv;
}

void xf_safety_attach_ota(xf_safety_t *s, xf_ota_t *ota)
{
    if (s != 0) {
        s->ota = ota;
        s->ota_busy = xf_ota_is_busy(ota);
    }
}

/* ---------- 物理输入与故障输入 ---------- */
void xf_safety_update_physical_estop(xf_safety_t *s, bool active, uint32_t now_ms)
{
    if (s == 0) {
        return;
    }
    s->physical_estop_active = active;
    if (active) {
        bool newly = ((s->estop_state & XF_ESTOP_SRC_PHYSICAL) == 0) || (s->state != XF_STATE_ESTOP_LATCHED);
        s->estop_state |= XF_ESTOP_SRC_PHYSICAL;
        s->state = XF_STATE_ESTOP_LATCHED;
        s->cmd_linear_mm_s = 0;
        s->cmd_angular_ddeg_s = 0;
        s->actual_linear_mm_s = 0;
        s->actual_angular_ddeg_s = 0;
        s->action_stop_latched = false;
        s->brake_source = 0;
        safety_reset_action(s);
        (void)safety_abort_ota_on_stop(s, now_ms);
        if (newly) {
            safety_emit(s, XF_EVT_ESTOP_TRIGGERED, 1u, 0u, now_ms);
        }
    }
    safety_update_aux(s);
}

void xf_safety_set_actual_feedback(xf_safety_t *s, int16_t linear_mm_s, int16_t angular_ddeg_s)
{
    if (s == 0) {
        return;
    }
    s->actual_linear_mm_s = linear_mm_s;
    s->actual_angular_ddeg_s = angular_ddeg_s;
}

void xf_safety_set_obstacles(xf_safety_t *s, const int16_t *front_mm, uint8_t count,
                             bool sensor_fault, bool cliff, uint32_t now_ms)
{
    uint8_t i;
    bool prev_cliff;
    bool prev_sensor_fault_flag;
    bool stop;
    bool valid = false;
    bool invalid = false;
    bool fault_now;
    int16_t min;

    if (s == 0) {
        return;
    }
    prev_cliff = s->cliff_detected;
    prev_sensor_fault_flag = (s->fault_flags & XF_FAULT_SENSOR) != 0u;

    if (count > XF_OBSTACLE_MAX_SENSORS) {
        count = XF_OBSTACLE_MAX_SENSORS;
    }
    s->front_sensor_count = count;
    for (i = 0; i < XF_OBSTACLE_MAX_SENSORS; ++i) {
        s->front_mm[i] = (i < count && front_mm != 0) ? front_mm[i] : 0;
    }
    s->obstacle_sensor_fault = sensor_fault;
    s->cliff_detected = cliff;

    min = safety_front_min(s, &valid, &invalid);
    /* M-R1：任一路 <=0/超时（invalid）同样按传感器故障处理 */
    fault_now = sensor_fault || (count > 0 && (invalid || !valid));
    if (fault_now) {
        s->fault_flags |= XF_FAULT_SENSOR;
        if (!prev_sensor_fault_flag) {
            safety_emit(s, XF_EVT_SENSOR_FAULT, 1u, 0u, now_ms);
        }
    } else {
        s->fault_flags &= (uint8_t)(~XF_FAULT_SENSOR);
    }

    stop = safety_obstacle_stop_flag(s);

    if (s->state == XF_STATE_RUNNING) {
        bool threat = (cliff && !prev_cliff) || (s->cmd_linear_mm_s > 0 && stop);
        if (threat) {
            uint8_t detail = 1u;
            uint16_t arg = 0u;
            if (cliff) {
                detail = 3u;
            } else if (sensor_fault || (s->front_sensor_count > 0 && (invalid || !valid))) {
                detail = 2u;
            } else {
                detail = 1u;
                arg = (uint16_t)min;
            }
            safety_begin_braking(s, XF_BRAKE_SRC_DEFENSIVE, XF_BRAKE_SRC_DEFENSIVE,
                                 (uint8_t)XF_STATE_RUNNING, now_ms);
            safety_emit(s, XF_EVT_OBSTACLE_STOP, detail, arg, now_ms);
        } else if (s->cmd_linear_mm_s > 0 && !stop && valid && !invalid && min <= XF_OBSTACLE_SLOW_MM) {
            /* M7：RUNNING 进入降速区时实时钳位前向指令/输出（不等待下一条速度指令） */
            uint16_t lim = safety_slow_limit(s);
            if (s->cmd_linear_mm_s > (int16_t)lim) {
                s->cmd_linear_mm_s = (int16_t)lim;
                s->actual_linear_mm_s = (int16_t)lim;
            }
        }
    } else if (cliff && !prev_cliff) {
        safety_emit(s, XF_EVT_OBSTACLE_STOP, 3u, 0u, now_ms);
    }
    safety_update_aux(s);
}

static void safety_latch_fault(xf_safety_t *s, uint8_t cause_bit, uint8_t fault_bit,
                               uint8_t event_code, uint8_t detail, uint16_t arg, uint32_t now_ms)
{
    s->fault_cause_mask |= cause_bit;
    s->fault_latch_bits |= fault_bit;
    s->fault_flags |= fault_bit;
    if (s->state != XF_STATE_ESTOP_LATCHED) {
        s->state = XF_STATE_FAULT_LATCHED;
    }
    s->cmd_linear_mm_s = 0;
    s->cmd_angular_ddeg_s = 0;
    s->actual_linear_mm_s = 0;
    s->actual_angular_ddeg_s = 0;
    s->action_stop_latched = false;
    s->brake_source = 0;
    safety_reset_action(s);
    (void)safety_abort_ota_on_stop(s, now_ms);
    safety_emit(s, event_code, detail, arg, now_ms);
    safety_update_aux(s);
}

void xf_safety_report_stall(xf_safety_t *s, uint8_t motor, uint16_t current_ma, uint32_t now_ms)
{
    if (s == 0) {
        return;
    }
    if (current_ma > s->current_left_ma && motor == 1u) {
        s->current_left_ma = current_ma;
    }
    if (current_ma > s->current_right_ma && motor == 2u) {
        s->current_right_ma = current_ma;
    }
    safety_latch_fault(s, XF_CAUSE_STALL, XF_FAULT_STALL, XF_EVT_STALL_FAULT, motor, current_ma, now_ms);
}

void xf_safety_report_overcurrent(xf_safety_t *s, uint8_t motor, uint16_t current_ma, uint32_t now_ms)
{
    if (s == 0) {
        return;
    }
    safety_latch_fault(s, XF_CAUSE_OVERCURRENT, XF_FAULT_OVERCURRENT, XF_EVT_OVERCURRENT_FAULT,
                       motor, current_ma, now_ms);
}

void xf_safety_report_driver_fault(xf_safety_t *s, uint8_t driver, uint16_t code, uint32_t now_ms)
{
    if (s == 0) {
        return;
    }
    safety_latch_fault(s, XF_CAUSE_DRIVER_FAULT, XF_FAULT_DRIVER, XF_EVT_DRIVER_FAULT,
                       driver, code, now_ms);
}

void xf_safety_clear_fault_cause(xf_safety_t *s, uint8_t cause_bit)
{
    if (s == 0) {
        return;
    }
    s->fault_cause_mask &= (uint8_t)(~cause_bit);
}

void xf_safety_report_battery(xf_safety_t *s, uint16_t battery_mv, uint32_t now_ms)
{
    bool warn;
    bool crit;
    if (s == 0) {
        return;
    }
    s->battery_mv = battery_mv;
    warn = (s->low_battery_warn_mv > 0u) && (battery_mv <= s->low_battery_warn_mv);
    crit = (s->low_battery_crit_mv > 0u) && (battery_mv <= s->low_battery_crit_mv);

    if (warn && !s->low_battery_warn_active) {
        safety_emit(s, XF_EVT_LOW_BATTERY_WARN, 0u, battery_mv, now_ms);
    }
    if (crit && !s->low_battery_crit_active) {
        s->fault_flags |= XF_FAULT_LOW_BATTERY;
        if (s->state == XF_STATE_RUNNING || s->state == XF_STATE_READY) {
            uint8_t prev = (uint8_t)s->state;
            safety_begin_braking(s, XF_BRAKE_SRC_DEFENSIVE, XF_BRAKE_SRC_DEFENSIVE, prev, now_ms);
        }
        safety_emit(s, XF_EVT_LOW_BATTERY_CRITICAL, 0u, battery_mv, now_ms);
    }
    if (!crit && s->low_battery_crit_active) {
        if ((s->fault_latch_bits & XF_FAULT_LOW_BATTERY) == 0) {
            s->fault_flags &= (uint8_t)(~XF_FAULT_LOW_BATTERY);
        }
    }
    s->low_battery_warn_active = warn;
    s->low_battery_crit_active = crit;
    safety_update_aux(s);
}

/* ---------- 非法帧计数 / 干净窗口 ---------- */
void xf_safety_on_rx_error(xf_safety_t *s, uint32_t now_ms, uint8_t detail, uint16_t arg)
{
    if (s == 0) {
        return;
    }
    if (s->invalid_count == 0u ||
        (uint32_t)(now_ms - s->invalid_window_start_ms) > XF_INVALID_WINDOW_MS) {
        s->invalid_count = 1u;
        s->invalid_window_start_ms = now_ms;
    } else if (s->invalid_count < 255u) {
        s->invalid_count++;
    }
    s->last_invalid_ms = now_ms;
    s->clean_window_active = true;
    s->clean_window_has_valid = false;

    safety_emit(s, XF_EVT_INVALID_CMD_REJECTED, detail, arg, now_ms);

    if (s->invalid_count >= XF_INVALID_FRAME_THRESHOLD) {
        s->fault_flags |= XF_FAULT_INVALID_CMD;
        if (s->state == XF_STATE_READY || s->state == XF_STATE_RUNNING || s->state == XF_STATE_BRAKING) {
            uint8_t prev = (uint8_t)s->state;
            /* 已在 BRAKING 时不会重复 BRAKE_APPLIED，也不会覆盖 prev_state_before_brake */
            safety_begin_braking(s, XF_BRAKE_SRC_DEFENSIVE, XF_BRAKE_SRC_DEFENSIVE, prev, now_ms);
        }
    }
    safety_update_aux(s);
}

/* ---------- 周期 tick ---------- */
void xf_safety_tick(xf_safety_t *s, uint32_t now_ms)
{
    uint32_t dt;
    if (s == 0) {
        return;
    }
    dt = (uint32_t)(now_ms - s->last_tick_ms);
    s->last_tick_ms = now_ms;

    if (s->physical_estop_active && s->state != XF_STATE_ESTOP_LATCHED) {
        xf_safety_update_physical_estop(s, true, now_ms);
    }

    /* 驱动 OTA 超时检测并同步 busy/事件（H-R2） */
    if (s->ota != 0) {
        uint8_t prev_ota_state = s->ota->state;
        xf_ota_tick(s->ota, now_ms);
        if (prev_ota_state == XF_OTA_STATE_RECEIVING && s->ota->state == XF_OTA_STATE_FAILED) {
            safety_emit(s, XF_EVT_OTA_RESULT, s->ota->result, 0u, now_ms);
        }
        s->ota_busy = xf_ota_is_busy(s->ota);
    }

    /* 单次动作上限（3s / 50cm，先到先停） */
    if (s->state == XF_STATE_RUNNING && s->action_active) {
        uint32_t abs_v = safety_abs_i32((int32_t)s->actual_linear_mm_s);
        if (abs_v > 0u && dt > 0u) {
            uint64_t acc = (uint64_t)s->action_dist_frac + (uint64_t)abs_v * (uint64_t)dt;
            s->action_distance_mm += (uint32_t)(acc / 1000u);
            s->action_dist_frac = (uint32_t)(acc % 1000u);
        }
        s->action_elapsed_ms += dt;
        {
            bool time_hit = s->action_elapsed_ms >= XF_ACTION_MAX_DURATION_MS;
            bool dist_hit = s->action_distance_mm >= XF_ACTION_MAX_DISTANCE_MM;
            if (time_hit || dist_hit) {
                uint8_t detail = (time_hit && dist_hit) ? 3u : (time_hit ? 1u : 2u);
                uint32_t val = (detail == 2u) ? s->action_distance_mm : s->action_elapsed_ms;
                uint16_t arg = safety_arg_u32(val);
                safety_begin_braking(s, XF_BRAKE_SRC_ACTION_LIMIT, XF_BRAKE_SRC_DEFENSIVE,
                                     (uint8_t)XF_STATE_RUNNING, now_ms);
                s->action_stop_latched = true;
                safety_emit(s, XF_EVT_ACTION_LIMIT_STOP, detail, arg, now_ms);
            }
        }
    }

    /* 300ms 看门狗（固定不可配置） */
    if (s->state == XF_STATE_SAFE || s->state == XF_STATE_READY ||
        s->state == XF_STATE_RUNNING || s->state == XF_STATE_BRAKING) {
        uint32_t elapsed = (uint32_t)(now_ms - s->last_valid_rx_ms);
        if (elapsed > XF_WATCHDOG_TIMEOUT_MS) {
            if (!s->comm_lost) {
                s->comm_lost = true;
                s->fault_flags |= XF_FAULT_COMM_LOST;
            }
            if (s->state == XF_STATE_RUNNING) {
                uint8_t prev = (uint8_t)XF_STATE_RUNNING;
                uint16_t arg = safety_arg_u32(elapsed);
                safety_begin_braking(s, XF_BRAKE_SRC_WATCHDOG, XF_BRAKE_SRC_WATCHDOG, prev, now_ms);
                safety_emit(s, XF_EVT_WATCHDOG_BRAKE, prev, arg, now_ms);
            }
        }
    }

    /* INVALID_CMD 干净窗口清除：最后一次非法帧后连续 1s 无非法帧且窗口内至少 1 帧合法 */
    if (s->clean_window_active &&
        (uint32_t)(now_ms - s->last_invalid_ms) >= XF_CLEAN_WINDOW_MS &&
        s->clean_window_has_valid) {
        s->invalid_count = 0u;
        s->fault_flags &= (uint8_t)(~XF_FAULT_INVALID_CMD);
        s->clean_window_active = false;
        s->clean_window_has_valid = false;
    }

    safety_update_aux(s);
}

/* ---------- 配置查询 ---------- */
bool xf_safety_get_config_value(const xf_safety_t *s, uint8_t param_id, xf_config_value_t *out)
{
    if (s == 0 || out == 0) {
        return false;
    }
    out->param_id = param_id;
    out->result = (uint8_t)XF_RES_OK;
    out->value = 0;
    switch (param_id) {
    case XF_CFG_MAX_LINEAR_SPEED_MM_S:
        out->value = (int32_t)s->max_linear_mm_s;
        return true;
    case XF_CFG_MAX_ANGULAR_DDEG_S:
        out->value = (int32_t)s->max_angular_ddeg_s;
        return true;
    case XF_CFG_RO_WATCHDOG_TIMEOUT_MS:
        out->value = (int32_t)XF_WATCHDOG_TIMEOUT_MS;
        return true;
    case XF_CFG_RO_HARD_MAX_LINEAR_MM_S:
        out->value = (int32_t)XF_HARD_MAX_LINEAR_MM_S;
        return true;
    case XF_CFG_RO_ACTION_MAX_MS:
        out->value = (int32_t)XF_ACTION_MAX_DURATION_MS;
        return true;
    case XF_CFG_RO_ACTION_MAX_DIST_MM:
        out->value = (int32_t)XF_ACTION_MAX_DISTANCE_MM;
        return true;
    case XF_CFG_RO_PROTOCOL_VERSION:
        out->value = (int32_t)XF_PROTO_VERSION;
        return true;
    case XF_CFG_RO_FW_VERSION_CODE:
        out->value = (int32_t)XF_FW_VERSION_CODE;
        return true;
    default:
        out->result = (uint8_t)XF_RES_UNSUPPORTED;
        out->value = 0;
        return false;
    }
}

void xf_safety_get_version_info(const xf_safety_t *s, xf_version_info_t *out)
{
    if (out == 0) {
        return;
    }
    out->hw_node = XF_HW_NODE_CHASSIS_MCU;
    out->protocol_ver = XF_PROTO_VERSION;
    out->fw_major = XF_FW_VERSION_MAJOR;
    out->fw_minor = XF_FW_VERSION_MINOR;
    out->fw_patch = XF_FW_VERSION_PATCH;
    out->boot_slot = (s != 0) ? s->boot_slot : 0xFFu;
    out->reset_reason = (s != 0) ? s->reset_reason : 0u;
    out->reserved = 0u;
}

void xf_safety_build_telemetry1(xf_safety_t *s, xf_telemetry1_t *out)
{
    if (s == 0 || out == 0) {
        return;
    }
    out->seq = s->tele_seq;
    s->tele_seq++;
    out->actual_linear_mm_s = s->actual_linear_mm_s;
    out->actual_angular_ddeg_s = s->actual_angular_ddeg_s;
    out->state = (uint8_t)s->state;
    out->fault_flags = s->fault_flags;
    out->estop_state = s->estop_state;
}

void xf_safety_build_telemetry2(const xf_safety_t *s, xf_telemetry2_t *out)
{
    if (s == 0 || out == 0) {
        return;
    }
    out->current_left_ma = s->current_left_ma;
    out->current_right_ma = s->current_right_ma;
    out->battery_mv = s->battery_mv;
    out->aux_flags = s->aux_flags;
}

void xf_safety_build_heartbeat(const xf_safety_t *s, uint32_t uptime_ms, xf_heartbeat_telem_t *out)
{
    if (s == 0 || out == 0) {
        return;
    }
    out->mcu_uptime_ms = uptime_ms;
    out->state = (uint8_t)s->state;
    out->estop_state = s->estop_state;
    out->reserved = 0u;
}

bool xf_safety_can_start_ota(const xf_safety_t *s)
{
    bool busy;
    if (s == 0) {
        return false;
    }
    busy = (s->ota != 0) ? xf_ota_is_busy(s->ota) : s->ota_busy;
    return s->state == XF_STATE_SAFE && !busy && !s->physical_estop_active;
}

/* ---------- ACK 辅助 ---------- */
static void safety_ack_set(xf_ack_reply_t *ack, uint8_t cmd, xf_result_t result, uint16_t detail)
{
    if (ack == 0) {
        return;
    }
    ack->expect_ack = true;
    ack->ack.ack_cmd = cmd;
    ack->ack.result = (uint8_t)result;
    ack->ack.detail = detail;
}

/* ---------- 清除急停/故障锁存核心 ---------- */
static xf_result_t safety_clear_latch_core(xf_safety_t *s, uint32_t now_ms, uint8_t source_detail,
                                           xf_ack_reply_t *ack)
{
    if (s->physical_estop_active) {
        safety_ack_set(ack, XF_CMD_CLEAR_ESTOP, XF_RES_REJECTED_CONFIRM, XF_DETAIL_PHYSICAL_ESTOP_ACTIVE);
        return XF_RES_REJECTED_CONFIRM;
    }
    if (s->fault_cause_mask != 0u || s->low_battery_crit_active) {
        safety_ack_set(ack, XF_CMD_CLEAR_ESTOP, XF_RES_REJECTED_CONFIRM, XF_DETAIL_FAULT_ACTIVE);
        return XF_RES_REJECTED_CONFIRM;
    }
    s->estop_state = 0u;
    s->fault_flags &= (uint8_t)(~s->fault_latch_bits);
    s->fault_latch_bits = 0u;
    s->fault_cause_mask = 0u;
    s->state = XF_STATE_SAFE;
    s->cmd_linear_mm_s = 0;
    s->cmd_angular_ddeg_s = 0;
    s->actual_linear_mm_s = 0;
    s->actual_angular_ddeg_s = 0;
    s->action_stop_latched = false;
    s->brake_source = 0;
    safety_reset_action(s);
    safety_emit(s, XF_EVT_ESTOP_CLEARED, source_detail, 0u, now_ms);
    safety_update_aux(s);
    safety_ack_set(ack, XF_CMD_CLEAR_ESTOP, XF_RES_OK, 0u);
    return XF_RES_OK;
}

xf_result_t xf_safety_local_clear_estop(xf_safety_t *s, uint8_t confirm, uint32_t now_ms)
{
    if (s == 0) {
        return XF_RES_INVALID_ARG;
    }
    if (confirm != 0xA5u) {
        return XF_RES_REJECTED_CONFIRM;
    }
    if (s->state != XF_STATE_ESTOP_LATCHED && s->state != XF_STATE_FAULT_LATCHED) {
        return XF_RES_REJECTED_STATE;
    }
    return safety_clear_latch_core(s, now_ms, 1u, 0);
}

/* ---------- SET_VELOCITY 处理（含避障/动作预算） ---------- */
static uint16_t safety_slow_limit(const xf_safety_t *s)
{
    uint32_t lim = ((uint32_t)s->max_linear_mm_s * XF_OBSTACLE_SLOW_PERCENT + 99u) / 100u;
    if (lim < 1u) {
        lim = 1u;
    }
    return (uint16_t)lim;
}

static xf_result_t safety_handle_set_velocity(xf_safety_t *s, const xf_frame_t *f, uint32_t now_ms,
                                              xf_ack_reply_t *ack)
{
    xf_set_velocity_t m;
    int32_t max_lin;
    int32_t max_ang;
    bool lin_bad;
    bool ang_bad;
    bool valid_min = false;
    bool invalid_any = false;
    int16_t min_d;
    bool stop_flag;
    bool cliff_block;
    bool fwd_block;
    bool fwd_slow;
    int16_t eff_lin;
    int16_t eff_ang;

    (void)ack;
    if (!xf_dec_set_velocity(f->payload, f->len, &m)) {
        xf_safety_on_rx_error(s, now_ms, 1u, f->cmd);
        return XF_RES_REJECTED_RANGE;
    }
    if (m.flags != 0u || m.reserved != 0u) {
        xf_safety_on_rx_error(s, now_ms, 3u,
                              (uint16_t)(((uint16_t)m.flags << 8) | (uint16_t)m.reserved));
        return XF_RES_REJECTED_RANGE;
    }

    max_lin = (int32_t)s->max_linear_mm_s;
    if (max_lin > (int32_t)XF_HARD_MAX_LINEAR_MM_S) {
        max_lin = (int32_t)XF_HARD_MAX_LINEAR_MM_S;
    }
    max_ang = (int32_t)s->max_angular_ddeg_s;
    lin_bad = safety_abs_i32((int32_t)m.linear_mm_s) > (uint32_t)max_lin;
    ang_bad = safety_abs_i32((int32_t)m.angular_ddeg_s) > (uint32_t)max_ang;
    if (lin_bad || ang_bad) {
        uint16_t arg = lin_bad ? (uint16_t)m.linear_mm_s : (uint16_t)m.angular_ddeg_s;
        if (s->state == XF_STATE_READY || s->state == XF_STATE_RUNNING || s->state == XF_STATE_BRAKING) {
            uint8_t prev = (uint8_t)s->state;
            s->fault_flags |= XF_FAULT_INVALID_CMD;
            safety_begin_braking(s, XF_BRAKE_SRC_DEFENSIVE, XF_BRAKE_SRC_DEFENSIVE, prev, now_ms);
        }
        /* 计数并只产生一条 INVALID_CMD_REJECTED 事件（不再重复 emit） */
        xf_safety_on_rx_error(s, now_ms, 2u, arg);
        safety_update_aux(s);
        return XF_RES_REJECTED_RANGE;
    }

    if (s->state == XF_STATE_BOOT || s->state == XF_STATE_ESTOP_LATCHED ||
        s->state == XF_STATE_FAULT_LATCHED || s->state == XF_STATE_SAFE) {
        /* 未使能/锁存/状态不允许：忽略并计数，不产生运动，不刷新看门狗 */
        xf_safety_on_rx_error(s, now_ms, 4u, f->cmd);
        return XF_RES_REJECTED_STATE;
    }

    if (s->low_battery_crit_active) {
        xf_safety_on_rx_error(s, now_ms, 4u, f->cmd);
        if (s->state == XF_STATE_RUNNING || s->state == XF_STATE_READY) {
            uint8_t prev = (uint8_t)s->state;
            safety_begin_braking(s, XF_BRAKE_SRC_DEFENSIVE, XF_BRAKE_SRC_DEFENSIVE, prev, now_ms);
            safety_update_aux(s);
        }
        return XF_RES_REJECTED_STATE;
    }

    safety_note_valid(s);

    /* 避障：防跌落对任何运动生效；前向障碍/传感器故障禁止前进；降速区限制前向速度 */
    min_d = safety_front_min(s, &valid_min, &invalid_any);
    (void)invalid_any;
    stop_flag = safety_obstacle_stop_flag(s);
    cliff_block = s->cliff_detected && (m.linear_mm_s != 0 || m.angular_ddeg_s != 0);
    fwd_block = (m.linear_mm_s > 0) &&
                (stop_flag || (s->front_sensor_count > 0 && (invalid_any || !valid_min)));
    fwd_slow = (m.linear_mm_s > 0) && !fwd_block && valid_min && !invalid_any &&
               min_d <= XF_OBSTACLE_SLOW_MM;

    if (cliff_block || fwd_block) {
        uint8_t detail;
        uint16_t arg = 0u;
        if (cliff_block) {
            detail = 3u;
        } else if (s->obstacle_sensor_fault ||
                   (s->front_sensor_count > 0 && (invalid_any || !valid_min))) {
            detail = 2u;
        } else {
            detail = 1u;
            arg = (uint16_t)min_d;
        }
        if (s->state == XF_STATE_RUNNING) {
            safety_begin_braking(s, XF_BRAKE_SRC_DEFENSIVE, XF_BRAKE_SRC_DEFENSIVE,
                                 (uint8_t)XF_STATE_RUNNING, now_ms);
        }
        safety_emit(s, XF_EVT_OBSTACLE_STOP, detail, arg, now_ms);
        safety_update_aux(s);
        return XF_RES_REJECTED_STATE;
    }

    if (s->state == XF_STATE_BRAKING) {
        if (m.linear_mm_s == 0 && m.angular_ddeg_s == 0) {
            /* 零速指令解除动作上限锁存；仍保持 BRAKING，等待下一次非零动作指令 */
            s->action_stop_latched = false;
            s->last_valid_rx_ms = now_ms;
            safety_clear_comm_lost(s);
            safety_update_aux(s);
            return XF_RES_OK;
        }
        if (s->action_stop_latched) {
            /* 动作上限锁存：必须先收到零速指令再开始下一次动作 */
            return XF_RES_REJECTED_STATE;
        }
    }

    /* H3：INVALID_CMD 未按干净窗口清除前，拒绝恢复/开始非零运动（保持零速/刹车） */
    if ((s->fault_flags & XF_FAULT_INVALID_CMD) != 0u &&
        (m.linear_mm_s != 0 || m.angular_ddeg_s != 0)) {
        if (s->state == XF_STATE_RUNNING) {
            safety_begin_braking(s, XF_BRAKE_SRC_DEFENSIVE, XF_BRAKE_SRC_DEFENSIVE,
                                 (uint8_t)XF_STATE_RUNNING, now_ms);
            safety_update_aux(s);
        }
        return XF_RES_REJECTED_STATE;
    }

    /* 指令被接受：刷新看门狗并清除 COMM_LOST */
    s->last_valid_rx_ms = now_ms;
    safety_clear_comm_lost(s);

    eff_lin = m.linear_mm_s;
    eff_ang = m.angular_ddeg_s;
    if (fwd_slow) {
        uint16_t lim = safety_slow_limit(s);
        if (eff_lin > (int16_t)lim) {
            eff_lin = (int16_t)lim;
        }
    }

    if (s->state == XF_STATE_READY) {
        s->cmd_linear_mm_s = eff_lin;
        s->cmd_angular_ddeg_s = eff_ang;
        if (eff_lin == 0 && eff_ang == 0) {
            s->actual_linear_mm_s = 0;
            s->actual_angular_ddeg_s = 0;
            safety_update_aux(s);
            return XF_RES_OK;
        }
        s->state = XF_STATE_RUNNING;
        s->action_active = true;
        s->action_elapsed_ms = 0u;
        s->action_distance_mm = 0u;
        s->action_dist_frac = 0u;
        s->action_stop_latched = false;
        s->actual_linear_mm_s = eff_lin;
        s->actual_angular_ddeg_s = eff_ang;
        safety_update_aux(s);
        return XF_RES_OK;
    }

    if (s->state == XF_STATE_RUNNING) {
        if (eff_lin == 0 && eff_ang == 0) {
            s->cmd_linear_mm_s = 0;
            s->cmd_angular_ddeg_s = 0;
            s->actual_linear_mm_s = 0;
            s->actual_angular_ddeg_s = 0;
            safety_reset_action(s);
        } else {
            if (!s->action_active) {
                s->action_active = true;
                s->action_elapsed_ms = 0u;
                s->action_distance_mm = 0u;
                s->action_dist_frac = 0u;
            }
            s->cmd_linear_mm_s = eff_lin;
            s->cmd_angular_ddeg_s = eff_ang;
            s->actual_linear_mm_s = eff_lin;
            s->actual_angular_ddeg_s = eff_ang;
        }
        safety_update_aux(s);
        return XF_RES_OK;
    }

    /* BRAKING + 合法非零指令（非动作上限锁存）→ 恢复 RUNNING，开始新的单次动作预算 */
    s->state = XF_STATE_RUNNING;
    s->action_active = true;
    s->action_elapsed_ms = 0u;
    s->action_distance_mm = 0u;
    s->action_dist_frac = 0u;
    s->action_stop_latched = false;
    s->cmd_linear_mm_s = eff_lin;
    s->cmd_angular_ddeg_s = eff_ang;
    s->actual_linear_mm_s = eff_lin;
    s->actual_angular_ddeg_s = eff_ang;
    safety_update_aux(s);
    return XF_RES_OK;
}

/* ---------- 帧处理 ---------- */
xf_result_t xf_safety_handle_frame(xf_safety_t *s, const xf_frame_t *f, uint32_t now_ms, xf_ack_reply_t *ack)
{
    if (s == 0 || f == 0) {
        return XF_RES_INVALID_ARG;
    }
    if (ack != 0) {
        ack->expect_ack = false;
        ack->ack.ack_cmd = 0;
        ack->ack.result = 0;
        ack->ack.detail = 0;
    }

    if (!xf_cmd_is_known(f->cmd)) {
        xf_safety_on_rx_error(s, now_ms, 3u, (uint16_t)f->cmd);
        if ((f->cmd & 0x80u) == 0u) {
            safety_ack_set(ack, f->cmd, XF_RES_UNSUPPORTED, 0u);
        }
        return XF_RES_UNSUPPORTED;
    }
    {
        uint8_t min_len = 0;
        uint8_t max_len = 0;
        if (!xf_cmd_len_range(f->cmd, false, &min_len, &max_len) || f->len < min_len || f->len > max_len) {
            xf_safety_on_rx_error(s, now_ms, 1u, (uint16_t)f->cmd);
            if (f->cmd == XF_CMD_ARM || f->cmd == XF_CMD_CLEAR_ESTOP || f->cmd == XF_CMD_SET_CONFIG ||
                f->cmd == XF_CMD_GET_CONFIG || f->cmd == XF_CMD_QUERY_STATUS || f->cmd == XF_CMD_QUERY_VERSION ||
                f->cmd == XF_CMD_OTA_BEGIN || f->cmd == XF_CMD_OTA_END || f->cmd == XF_CMD_OTA_ABORT) {
                safety_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            }
            return XF_RES_REJECTED_RANGE;
        }
    }

    switch (f->cmd) {
    case XF_CMD_HEARTBEAT: {
        xf_heartbeat_req_t m;
        if (!xf_dec_heartbeat_req(f->payload, f->len, &m)) {
            xf_safety_on_rx_error(s, now_ms, 1u, f->cmd);
            return XF_RES_REJECTED_RANGE;
        }
        (void)m;
        safety_note_valid(s);
        s->last_valid_rx_ms = now_ms;
        safety_clear_comm_lost(s);
        safety_update_aux(s);
        return XF_RES_OK;
    }
    case XF_CMD_SET_VELOCITY:
        return safety_handle_set_velocity(s, f, now_ms, ack);
    case XF_CMD_BRAKE:
        if (s->state == XF_STATE_READY || s->state == XF_STATE_RUNNING) {
            uint8_t prev = (uint8_t)s->state;
            safety_note_valid(s);
            safety_begin_braking(s, XF_BRAKE_SRC_CMD, XF_BRAKE_SRC_CMD, prev, now_ms);
            safety_update_aux(s);
            return XF_RES_OK;
        }
        if (s->state == XF_STATE_BRAKING) {
            safety_note_valid(s);
            return XF_RES_OK;
        }
        xf_safety_on_rx_error(s, now_ms, 4u, f->cmd);
        return XF_RES_REJECTED_STATE;
    case XF_CMD_ESTOP: {
        xf_estop_t m;
        if (!xf_dec_estop(f->payload, f->len, &m)) {
            xf_safety_on_rx_error(s, now_ms, 1u, f->cmd);
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        if (m.reason == 0xFFu) {
            xf_safety_on_rx_error(s, now_ms, 3u, 0xFFu);
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        /* 经校验的 ESTOP 在任何状态均接受，不受 SEQ 去重与看门狗影响 */
        safety_note_valid(s);
        s->estop_state |= XF_ESTOP_SRC_SOFTWARE;
        s->state = XF_STATE_ESTOP_LATCHED;
        s->cmd_linear_mm_s = 0;
        s->cmd_angular_ddeg_s = 0;
        s->actual_linear_mm_s = 0;
        s->actual_angular_ddeg_s = 0;
        s->action_stop_latched = false;
        s->brake_source = 0;
        safety_reset_action(s);
        (void)safety_abort_ota_on_stop(s, now_ms);
        safety_emit(s, XF_EVT_ESTOP_TRIGGERED, 2u, (uint16_t)m.reason, now_ms);
        safety_update_aux(s);
        safety_ack_set(ack, f->cmd, XF_RES_OK, 0u);
        return XF_RES_OK;
    }
    case XF_CMD_CLEAR_ESTOP: {
        xf_confirm_t m;
        if (!xf_dec_confirm(f->payload, f->len, &m)) {
            xf_safety_on_rx_error(s, now_ms, 1u, f->cmd);
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        if (m.confirm != 0xA5u) {
            xf_safety_on_rx_error(s, now_ms, 3u, (uint16_t)m.confirm);
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_CONFIRM, 0u);
            return XF_RES_REJECTED_CONFIRM;
        }
        safety_note_valid(s);
        if (s->state != XF_STATE_ESTOP_LATCHED && s->state != XF_STATE_FAULT_LATCHED) {
            /* 仅解除 ESTOP_LATCHED / FAULT_LATCHED；BRAKING 不适用本指令（L-1） */
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, XF_DETAIL_NOT_LATCHED);
            return XF_RES_REJECTED_STATE;
        }
        if (!s->allow_remote_clear_estop) {
            /* B8：默认不允许远程清除；仅本地维护接口可在物理复位后清除 */
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, XF_DETAIL_REMOTE_CLEAR_DISABLED);
            return XF_RES_REJECTED_STATE;
        }
        return safety_clear_latch_core(s, now_ms, 2u, ack);
    }
    case XF_CMD_QUERY_STATUS:
        safety_note_valid(s);
        safety_ack_set(ack, f->cmd, XF_RES_OK, 0u);
        return XF_RES_OK;
    case XF_CMD_SET_CONFIG: {
        xf_set_config_t m;
        if (!xf_dec_set_config(f->payload, f->len, &m)) {
            xf_safety_on_rx_error(s, now_ms, 1u, f->cmd);
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        if (s->state != XF_STATE_SAFE && s->state != XF_STATE_READY) {
            safety_note_valid(s);
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, (uint16_t)m.param_id);
            return XF_RES_REJECTED_STATE;
        }
        if (m.param_id == XF_CFG_MAX_LINEAR_SPEED_MM_S) {
            if (m.value < XF_MIN_MAX_LINEAR_MM_S || m.value > XF_HARD_MAX_LINEAR_MM_S) {
                xf_safety_on_rx_error(s, now_ms, 2u, (uint16_t)m.param_id);
                safety_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, (uint16_t)m.param_id);
                return XF_RES_REJECTED_RANGE;
            }
            s->max_linear_mm_s = (uint16_t)m.value;
            safety_note_valid(s);
            safety_ack_set(ack, f->cmd, XF_RES_OK, xf_u16_sentinel(m.value));
            safety_emit(s, XF_EVT_CONFIG_APPLIED, m.param_id, xf_u16_sentinel(m.value), now_ms);
            safety_update_aux(s);
            return XF_RES_OK;
        }
        if (m.param_id == XF_CFG_MAX_ANGULAR_DDEG_S) {
            if (m.value < XF_MIN_MAX_ANGULAR_DDEG_S || m.value > XF_MAX_MAX_ANGULAR_DDEG_S) {
                xf_safety_on_rx_error(s, now_ms, 2u, (uint16_t)m.param_id);
                safety_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, (uint16_t)m.param_id);
                return XF_RES_REJECTED_RANGE;
            }
            s->max_angular_ddeg_s = (uint16_t)m.value;
            safety_note_valid(s);
            safety_ack_set(ack, f->cmd, XF_RES_OK, xf_u16_sentinel(m.value));
            safety_emit(s, XF_EVT_CONFIG_APPLIED, m.param_id, xf_u16_sentinel(m.value), now_ms);
            safety_update_aux(s);
            return XF_RES_OK;
        }
        if (m.param_id >= 0x80u) {
            /* 只读安全常量不可写 */
            safety_note_valid(s);
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, (uint16_t)m.param_id);
            return XF_RES_REJECTED_RANGE;
        }
        /* 0x03/0x04 选型前未开放，0x05~0x7F 预留，0x00 未定义 -> UNSUPPORTED */
        safety_note_valid(s);
        safety_ack_set(ack, f->cmd, XF_RES_UNSUPPORTED, (uint16_t)m.param_id);
        return XF_RES_UNSUPPORTED;
    }
    case XF_CMD_ARM: {
        xf_confirm_t m;
        if (!xf_dec_confirm(f->payload, f->len, &m)) {
            xf_safety_on_rx_error(s, now_ms, 1u, f->cmd);
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        if (m.confirm != 0xA5u) {
            xf_safety_on_rx_error(s, now_ms, 3u, (uint16_t)m.confirm);
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_CONFIRM, 0u);
            return XF_RES_REJECTED_CONFIRM;
        }
        safety_note_valid(s);
        if (s->state != XF_STATE_SAFE) {
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, (uint16_t)s->state);
            return XF_RES_REJECTED_STATE;
        }
        if (s->ota != 0) {
            s->ota_busy = xf_ota_is_busy(s->ota);
        }
        if (s->ota_busy) {
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, XF_DETAIL_OTA_BUSY);
            return XF_RES_REJECTED_STATE;
        }
        if (s->physical_estop_active) {
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_CONFIRM, XF_DETAIL_PHYSICAL_ESTOP_ACTIVE);
            return XF_RES_REJECTED_CONFIRM;
        }
        if (s->fault_latch_bits != 0u || s->fault_cause_mask != 0u || s->low_battery_crit_active) {
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_CONFIRM, XF_DETAIL_FAULT_ACTIVE);
            return XF_RES_REJECTED_CONFIRM;
        }
        if ((uint32_t)(now_ms - s->last_valid_rx_ms) > XF_WATCHDOG_TIMEOUT_MS) {
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, XF_DETAIL_NO_RECENT_HEARTBEAT);
            return XF_RES_REJECTED_STATE;
        }
        s->state = XF_STATE_READY;
        /* ARM 成功即确认链路有效：刷新看门狗基准并清除 COMM_LOST */
        s->last_valid_rx_ms = now_ms;
        safety_clear_comm_lost(s);
        safety_update_aux(s);
        safety_ack_set(ack, f->cmd, XF_RES_OK, 0u);
        return XF_RES_OK;
    }
    case XF_CMD_GET_CONFIG: {
        xf_config_value_t cv;
        if (f->len != 1u) {
            xf_safety_on_rx_error(s, now_ms, 1u, f->cmd);
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_RANGE, 0u);
            return XF_RES_REJECTED_RANGE;
        }
        safety_note_valid(s);
        (void)xf_safety_get_config_value(s, f->payload[0], &cv);
        if (cv.result == (uint8_t)XF_RES_OK) {
            safety_ack_set(ack, f->cmd, XF_RES_OK, (uint16_t)f->payload[0]);
            return XF_RES_OK;
        }
        safety_ack_set(ack, f->cmd, XF_RES_UNSUPPORTED, (uint16_t)f->payload[0]);
        return XF_RES_UNSUPPORTED;
    }
    case XF_CMD_QUERY_VERSION:
        safety_note_valid(s);
        safety_ack_set(ack, f->cmd, XF_RES_OK, 0u);
        return XF_RES_OK;
    case XF_CMD_OTA_BEGIN:
    case XF_CMD_OTA_DATA:
    case XF_CMD_OTA_END:
    case XF_CMD_OTA_ABORT:
        if (s->state != XF_STATE_SAFE) {
            if (f->cmd == XF_CMD_OTA_DATA) {
                xf_safety_on_rx_error(s, now_ms, 4u, f->cmd);
                return XF_RES_REJECTED_STATE;
            }
            safety_note_valid(s);
            safety_ack_set(ack, f->cmd, XF_RES_REJECTED_STATE, (uint16_t)XF_OTA_RES_ERR_STATE);
            return XF_RES_REJECTED_STATE;
        }
        if (s->ota == 0) {
            safety_note_valid(s);
            safety_ack_set(ack, f->cmd, XF_RES_UNSUPPORTED, (uint16_t)XF_OTA_RES_ERR_UNSUPPORTED);
            return XF_RES_UNSUPPORTED;
        }
        safety_note_valid(s);
        {
            xf_result_t r = xf_ota_handle_frame(s->ota, f, now_ms, ack);
            s->ota_busy = xf_ota_is_busy(s->ota);
            safety_update_aux(s);
            return r;
        }
    default:
        /* 已知但非请求方向的 CMD（如把响应帧发给 MCU） */
        xf_safety_on_rx_error(s, now_ms, 3u, f->cmd);
        return XF_RES_UNSUPPORTED;
    }
}
