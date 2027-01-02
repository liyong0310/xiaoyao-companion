/*
 * 小药固件 —— 宿主机单元测试：底盘安全监管状态机、限速、动作超时、看门狗、非法指令、避障、OTA 桥接
 */
#include "test_framework.h"
#include "protocol.h"
#include "safety.h"
#include "ota.h"
#include "crc16.h"

static xf_result_t send_cmd(xf_safety_t *s, uint8_t cmd, uint8_t seq, const uint8_t *pl, uint8_t len,
                            uint32_t now_ms, xf_ack_reply_t *ack)
{
    xf_frame_t f;
    uint8_t i;
    xf_ack_reply_t local;
    if (ack == 0) {
        ack = &local;
    }
    f.ver = XF_PROTO_VERSION;
    f.cmd = cmd;
    f.seq = seq;
    f.len = len;
    for (i = 0; i < XF_UART_MAX_PAYLOAD; ++i) {
        f.payload[i] = (i < len && pl != 0) ? pl[i] : 0;
    }
    return xf_safety_handle_frame(s, &f, now_ms, ack);
}

static xf_result_t cmd_heartbeat(xf_safety_t *s, uint32_t now_ms)
{
    uint8_t pl[4];
    xf_put_u32_le(pl, now_ms);
    return send_cmd(s, XF_CMD_HEARTBEAT, 0, pl, 4, now_ms, 0);
}

static xf_result_t cmd_velocity(xf_safety_t *s, int16_t lin, int16_t ang, uint32_t now_ms, xf_ack_reply_t *ack)
{
    uint8_t pl[6];
    xf_put_i16_le(&pl[0], lin);
    xf_put_i16_le(&pl[2], ang);
    pl[4] = 0;
    pl[5] = 0;
    return send_cmd(s, XF_CMD_SET_VELOCITY, 0, pl, 6, now_ms, ack);
}

static xf_result_t cmd_brake(xf_safety_t *s, uint32_t now_ms)
{
    return send_cmd(s, XF_CMD_BRAKE, 0, 0, 0, now_ms, 0);
}

static xf_result_t cmd_arm(xf_safety_t *s, uint8_t confirm, uint32_t now_ms, xf_ack_reply_t *ack)
{
    return send_cmd(s, XF_CMD_ARM, 0, &confirm, 1, now_ms, ack);
}

static xf_result_t cmd_estop(xf_safety_t *s, uint8_t reason, uint32_t now_ms, xf_ack_reply_t *ack)
{
    return send_cmd(s, XF_CMD_ESTOP, 0, &reason, 1, now_ms, ack);
}

static xf_result_t cmd_clear(xf_safety_t *s, uint8_t confirm, uint32_t now_ms, xf_ack_reply_t *ack)
{
    return send_cmd(s, XF_CMD_CLEAR_ESTOP, 0, &confirm, 1, now_ms, ack);
}

static xf_result_t cmd_set_config(xf_safety_t *s, uint8_t param, int32_t value, uint32_t now_ms, xf_ack_reply_t *ack)
{
    uint8_t pl[5];
    pl[0] = param;
    xf_put_i32_le(&pl[1], value);
    return send_cmd(s, XF_CMD_SET_CONFIG, 0, pl, 5, now_ms, ack);
}

static xf_result_t cmd_get_config(xf_safety_t *s, uint8_t param, uint32_t now_ms, xf_ack_reply_t *ack)
{
    return send_cmd(s, XF_CMD_GET_CONFIG, 0, &param, 1, now_ms, ack);
}

static void setup_safe(xf_safety_t *s)
{
    xf_safety_init(s, 0);
    xf_safety_boot_complete(s, 0);
}

static void setup_ready(xf_safety_t *s)
{
    xf_ack_reply_t ack;
    setup_safe(s);
    (void)cmd_heartbeat(s, 1);
    XF_CHECK(cmd_arm(s, 0xA5, 2, &ack) == XF_RES_OK);
    XF_CHECK(s->state == XF_STATE_READY);
}

void test_safety_state_machine(void)
{
    xf_safety_t s;
    xf_ack_reply_t ack;
    xf_result_t r;

    xf_safety_init(&s, 0);
    XF_CHECK(s.state == XF_STATE_BOOT);
    XF_CHECK((s.aux_flags & XF_AUX_MOTOR_OUTPUT_ENABLED) == 0);
    xf_safety_tick(&s, 10);
    XF_CHECK(s.state == XF_STATE_BOOT);
    xf_safety_boot_complete(&s, 10);
    XF_CHECK(s.state == XF_STATE_SAFE);
    XF_CHECK((s.aux_flags & XF_AUX_MOTOR_OUTPUT_ENABLED) == 0);

    /* SAFE 状态下速度指令忽略并计数，不产生运动 */
    r = cmd_velocity(&s, 200, 0, 20, &ack);
    XF_CHECK(r == XF_RES_REJECTED_STATE);
    XF_CHECK(s.state == XF_STATE_SAFE);
    XF_CHECK(s.actual_linear_mm_s == 0);
    XF_CHECK(s.has_event && s.last_event.event_code == XF_EVT_INVALID_CMD_REJECTED);
    XF_CHECK(s.last_event.detail == 4);

    /* ARM 需要最近 300ms 内有有效心跳/指令 */
    r = cmd_arm(&s, 0xA5, 400, &ack);
    XF_CHECK(r == XF_RES_REJECTED_STATE);
    XF_CHECK(ack.expect_ack && ack.ack.result == XF_RES_REJECTED_STATE);
    XF_CHECK(ack.ack.detail == XF_DETAIL_NO_RECENT_HEARTBEAT);
    XF_CHECK(s.state == XF_STATE_SAFE);

    (void)cmd_heartbeat(&s, 400);
    r = cmd_arm(&s, 0x5A, 410, &ack);
    XF_CHECK(r == XF_RES_REJECTED_CONFIRM);
    XF_CHECK(ack.ack.result == XF_RES_REJECTED_CONFIRM);
    XF_CHECK(s.state == XF_STATE_SAFE);

    r = cmd_arm(&s, 0xA5, 420, &ack);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(ack.expect_ack && ack.ack.result == XF_RES_OK && ack.ack.ack_cmd == XF_CMD_ARM);
    XF_CHECK(s.state == XF_STATE_READY);
    XF_CHECK((s.aux_flags & XF_AUX_MOTOR_OUTPUT_ENABLED) != 0);

    /* READY -> RUNNING */
    r = cmd_velocity(&s, 200, 0, 430, 0);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_RUNNING);
    XF_CHECK(s.actual_linear_mm_s == 200);
    XF_CHECK(s.action_active);

    /* RUNNING -> BRAKING（BRAKE 指令） */
    r = cmd_brake(&s, 440);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_BRAKING);
    XF_CHECK(s.has_event && s.last_event.event_code == XF_EVT_BRAKE_APPLIED && s.last_event.detail == 1);
    XF_CHECK(s.cmd_linear_mm_s == 0 && s.actual_linear_mm_s == 0);

    /* L-1：BRAKING 下 CLEAR_ESTOP 不适用（只解除 ESTOP_LATCHED / FAULT_LATCHED） */
    r = cmd_clear(&s, 0xA5, 450, &ack);
    XF_CHECK(r == XF_RES_REJECTED_STATE);
    XF_CHECK(ack.ack.result == XF_RES_REJECTED_STATE);
    XF_CHECK(ack.ack.detail == XF_DETAIL_NOT_LATCHED);
    XF_CHECK(s.state == XF_STATE_BRAKING);

    /* BRAKING 下零速指令保持刹车 */
    r = cmd_velocity(&s, 0, 0, 460, 0);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_BRAKING);

    /* BRAKING 下 ARM 被拒 */
    r = cmd_arm(&s, 0xA5, 465, &ack);
    XF_CHECK(r == XF_RES_REJECTED_STATE);
    XF_CHECK(s.state == XF_STATE_BRAKING);

    /* BRAKING 下新合法速度指令 -> RUNNING，新动作预算清零 */
    r = cmd_velocity(&s, 100, 0, 470, 0);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_RUNNING);
    XF_CHECK(s.actual_linear_mm_s == 100);
    XF_CHECK(s.action_elapsed_ms == 0 && s.action_distance_mm == 0);

    /* 软件急停：任意状态立即锁存，ACK OK，事件 detail=2 */
    r = cmd_estop(&s, 0x00, 480, &ack);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(ack.expect_ack && ack.ack.ack_cmd == XF_CMD_ESTOP && ack.ack.result == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_ESTOP_LATCHED);
    XF_CHECK(s.estop_state == 2);
    XF_CHECK(s.has_event && s.last_event.event_code == XF_EVT_ESTOP_TRIGGERED && s.last_event.detail == 2);
    XF_CHECK(s.actual_linear_mm_s == 0);

    /* 锁存后速度指令忽略、锁存不因指令解除 */
    r = cmd_velocity(&s, 100, 0, 490, 0);
    XF_CHECK(r == XF_RES_REJECTED_STATE);
    XF_CHECK(s.state == XF_STATE_ESTOP_LATCHED);

    /* 默认禁止远程 CLEAR_ESTOP */
    r = cmd_clear(&s, 0xA5, 500, &ack);
    XF_CHECK(r == XF_RES_REJECTED_STATE);
    XF_CHECK(ack.ack.result == XF_RES_REJECTED_STATE);
    XF_CHECK(ack.ack.detail == XF_DETAIL_REMOTE_CLEAR_DISABLED);
    XF_CHECK(s.state == XF_STATE_ESTOP_LATCHED);

    /* 本地清除：confirm 错误拒绝；正确则回到 SAFE */
    XF_CHECK(xf_safety_local_clear_estop(&s, 0x00, 505) == XF_RES_REJECTED_CONFIRM);
    XF_CHECK(s.state == XF_STATE_ESTOP_LATCHED);
    XF_CHECK(xf_safety_local_clear_estop(&s, 0xA5, 510) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_SAFE);
    XF_CHECK(s.estop_state == 0);
    XF_CHECK(s.has_event && s.last_event.event_code == XF_EVT_ESTOP_CLEARED && s.last_event.detail == 1);

    /* 清除后必须重新 ARM + 新指令，不自动恢复运动 */
    (void)cmd_heartbeat(&s, 515);
    XF_CHECK(cmd_arm(&s, 0xA5, 520, &ack) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_READY);
    XF_CHECK(s.actual_linear_mm_s == 0);

    /* 物理急停：任意状态锁存；按下期间（含本地/远程）不可清除 */
    XF_CHECK(cmd_velocity(&s, 150, 0, 530, 0) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_RUNNING);
    xf_safety_update_physical_estop(&s, true, 540);
    XF_CHECK(s.state == XF_STATE_ESTOP_LATCHED);
    XF_CHECK(s.estop_state == 1);
    XF_CHECK(s.has_event && s.last_event.event_code == XF_EVT_ESTOP_TRIGGERED && s.last_event.detail == 1);
    XF_CHECK(xf_safety_local_clear_estop(&s, 0xA5, 550) == XF_RES_REJECTED_CONFIRM);
    XF_CHECK(s.state == XF_STATE_ESTOP_LATCHED);

    /* 物理复位后仍保持锁存，直到明确清除 */
    xf_safety_update_physical_estop(&s, false, 560);
    XF_CHECK(s.state == XF_STATE_ESTOP_LATCHED);
    XF_CHECK(s.estop_state == 1); /* 锁存触发源保持到 CLEAR */
    XF_CHECK(xf_safety_local_clear_estop(&s, 0xA5, 570) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_SAFE);
    XF_CHECK(s.estop_state == 0);

    /* 允许远程清除时：物理仍按下仍拒绝；物理复位后远程 CLEAR_ESTOP 生效 */
    xf_safety_set_allow_remote_clear(&s, true);
    xf_safety_update_physical_estop(&s, true, 600);
    XF_CHECK(s.state == XF_STATE_ESTOP_LATCHED);
    r = cmd_clear(&s, 0xA5, 610, &ack);
    XF_CHECK(r == XF_RES_REJECTED_CONFIRM);
    XF_CHECK(ack.ack.detail == XF_DETAIL_PHYSICAL_ESTOP_ACTIVE);
    XF_CHECK(s.state == XF_STATE_ESTOP_LATCHED);
    xf_safety_update_physical_estop(&s, false, 620);
    r = cmd_clear(&s, 0xA5, 630, &ack);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_SAFE);
    XF_CHECK(s.has_event && s.last_event.event_code == XF_EVT_ESTOP_CLEARED && s.last_event.detail == 2);

    /* 物理 + 软件同时触发：estop_state=3 */
    xf_safety_update_physical_estop(&s, true, 640);
    r = cmd_estop(&s, 0x00, 650, &ack);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(s.estop_state == 3);
    XF_CHECK(s.last_event.event_code == XF_EVT_ESTOP_TRIGGERED && s.last_event.detail == 2);
    XF_CHECK(xf_safety_local_clear_estop(&s, 0xA5, 655) == XF_RES_REJECTED_CONFIRM);
    xf_safety_update_physical_estop(&s, false, 660);
    XF_CHECK(xf_safety_local_clear_estop(&s, 0xA5, 665) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_SAFE && s.estop_state == 0);

    /* 非法 reason=0xFF 拒绝并计数，不锁存 */
    r = cmd_estop(&s, 0xFF, 670, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);
    XF_CHECK(s.state == XF_STATE_SAFE);
    XF_CHECK(s.has_event && s.last_event.event_code == XF_EVT_INVALID_CMD_REJECTED && s.last_event.detail == 3);

    /* 故障锁存（堵转）：需排除原因 + 人工清除；不自动恢复 */
    setup_ready(&s);
    (void)cmd_heartbeat(&s, 10);
    XF_CHECK(cmd_velocity(&s, 150, 0, 11, 0) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_RUNNING);
    xf_safety_report_stall(&s, 1, 4500, 20);
    XF_CHECK(s.state == XF_STATE_FAULT_LATCHED);
    XF_CHECK((s.fault_flags & XF_FAULT_STALL) != 0);
    XF_CHECK(s.has_event && s.last_event.event_code == XF_EVT_STALL_FAULT &&
             s.last_event.detail == 1 && s.last_event.arg == 4500);
    XF_CHECK(s.current_left_ma == 4500);
    XF_CHECK(cmd_velocity(&s, 100, 0, 21, 0) == XF_RES_REJECTED_STATE);
    XF_CHECK(s.state == XF_STATE_FAULT_LATCHED);
    r = cmd_clear(&s, 0xA5, 22, &ack);
    XF_CHECK(r == XF_RES_REJECTED_STATE); /* 远程清除默认禁用 */
    XF_CHECK(xf_safety_local_clear_estop(&s, 0xA5, 23) == XF_RES_REJECTED_CONFIRM); /* 故障条件未消除 */
    XF_CHECK(s.state == XF_STATE_FAULT_LATCHED);
    xf_safety_clear_fault_cause(&s, XF_CAUSE_STALL);
    XF_CHECK(xf_safety_local_clear_estop(&s, 0xA5, 24) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_SAFE);
    XF_CHECK((s.fault_flags & XF_FAULT_STALL) == 0);
    XF_CHECK(s.last_event.event_code == XF_EVT_ESTOP_CLEARED);

    /* 过流与驱动故障 */
    (void)cmd_heartbeat(&s, 30);
    XF_CHECK(cmd_arm(&s, 0xA5, 31, &ack) == XF_RES_OK);
    (void)cmd_heartbeat(&s, 32);
    XF_CHECK(cmd_velocity(&s, 100, 0, 33, 0) == XF_RES_OK);
    xf_safety_report_overcurrent(&s, 2, 6000, 34);
    XF_CHECK(s.state == XF_STATE_FAULT_LATCHED);
    XF_CHECK((s.fault_flags & XF_FAULT_OVERCURRENT) != 0);
    XF_CHECK(s.last_event.event_code == XF_EVT_OVERCURRENT_FAULT && s.last_event.detail == 2 && s.last_event.arg == 6000);
    xf_safety_clear_fault_cause(&s, XF_CAUSE_OVERCURRENT);
    XF_CHECK(xf_safety_local_clear_estop(&s, 0xA5, 35) == XF_RES_OK);
    (void)cmd_heartbeat(&s, 36);
    XF_CHECK(cmd_arm(&s, 0xA5, 37, &ack) == XF_RES_OK);
    (void)cmd_heartbeat(&s, 38);
    XF_CHECK(cmd_velocity(&s, 100, 0, 39, 0) == XF_RES_OK);
    xf_safety_report_driver_fault(&s, 1, 0x55, 40);
    XF_CHECK(s.state == XF_STATE_FAULT_LATCHED);
    XF_CHECK((s.fault_flags & XF_FAULT_DRIVER) != 0);
    XF_CHECK(s.last_event.event_code == XF_EVT_DRIVER_FAULT && s.last_event.detail == 1 && s.last_event.arg == 0x55);

    /* 遥测构建：seq 递增、字段正确 */
    {
        xf_telemetry1_t t1;
        xf_telemetry1_t t1b;
        xf_telemetry2_t t2;
        xf_heartbeat_telem_t hb;
        xf_safety_build_telemetry1(&s, &t1);
        xf_safety_build_telemetry1(&s, &t1b);
        XF_CHECK(t1b.seq == (uint8_t)(t1.seq + 1));
        XF_CHECK(t1.state == (uint8_t)XF_STATE_FAULT_LATCHED);
        XF_CHECK((t1.fault_flags & XF_FAULT_DRIVER) != 0);
        xf_safety_build_telemetry2(&s, &t2);
        XF_CHECK(t2.current_left_ma == 4500);
        xf_safety_build_heartbeat(&s, 123456u, &hb);
        XF_CHECK(hb.mcu_uptime_ms == 123456u && hb.state == (uint8_t)XF_STATE_FAULT_LATCHED && hb.reserved == 0);
    }
}

void test_safety_limits_and_config(void)
{
    xf_safety_t s;
    xf_ack_reply_t ack;
    xf_result_t r;
    xf_config_value_t cv;

    /* 默认限速 200 mm/s：201 越界 -> 拒绝并 BRAKING + INVALID_CMD */
    setup_ready(&s);
    XF_CHECK(s.max_linear_mm_s == 200);
    XF_CHECK(s.max_angular_ddeg_s == 600);
    r = cmd_velocity(&s, 201, 0, 10, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);
    XF_CHECK(s.state == XF_STATE_BRAKING);
    XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) != 0);
    XF_CHECK(s.actual_linear_mm_s == 0);
    XF_CHECK(s.has_event && s.last_event.event_code == XF_EVT_INVALID_CMD_REJECTED && s.last_event.detail == 2);

    /* 默认角速度 600：601 越界 */
    setup_ready(&s);
    r = cmd_velocity(&s, 0, 601, 10, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);
    XF_CHECK(s.state == XF_STATE_BRAKING);

    /* 负向越界同样拒绝 */
    setup_ready(&s);
    r = cmd_velocity(&s, -201, 0, 10, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);
    XF_CHECK(s.state == XF_STATE_BRAKING);

    /* flags / reserved 非 0 整帧拒绝 */
    {
        uint8_t pl[6] = { 0, 0, 0, 0, 1, 0 };
        setup_ready(&s);
        r = send_cmd(&s, XF_CMD_SET_VELOCITY, 0, pl, 6, 10, 0);
        XF_CHECK(r == XF_RES_REJECTED_RANGE);
        XF_CHECK(s.state == XF_STATE_READY);
        XF_CHECK(s.last_event.event_code == XF_EVT_INVALID_CMD_REJECTED && s.last_event.detail == 3);
        pl[4] = 0;
        pl[5] = 1;
        r = send_cmd(&s, XF_CMD_SET_VELOCITY, 0, pl, 6, 11, 0);
        XF_CHECK(r == XF_RES_REJECTED_RANGE);
        XF_CHECK(s.state == XF_STATE_READY);
    }

    /* SET_CONFIG：SAFE/READY 可改；范围 200~500 / 100~900；硬上限 500 */
    setup_safe(&s);
    r = cmd_set_config(&s, XF_CFG_MAX_LINEAR_SPEED_MM_S, 500, 10, &ack);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(ack.ack.result == XF_RES_OK && ack.ack.detail == 500);
    XF_CHECK(s.max_linear_mm_s == 500);
    XF_CHECK(s.last_event.event_code == XF_EVT_CONFIG_APPLIED &&
             s.last_event.detail == XF_CFG_MAX_LINEAR_SPEED_MM_S && s.last_event.arg == 500);

    r = cmd_set_config(&s, XF_CFG_MAX_LINEAR_SPEED_MM_S, 501, 11, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE && ack.ack.result == XF_RES_REJECTED_RANGE);
    XF_CHECK(s.max_linear_mm_s == 500);
    r = cmd_set_config(&s, XF_CFG_MAX_LINEAR_SPEED_MM_S, 199, 12, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);
    r = cmd_set_config(&s, XF_CFG_MAX_LINEAR_SPEED_MM_S, 300, 13, &ack);
    XF_CHECK(r == XF_RES_OK && s.max_linear_mm_s == 300);

    r = cmd_set_config(&s, XF_CFG_MAX_ANGULAR_DDEG_S, 900, 14, &ack);
    XF_CHECK(r == XF_RES_OK && s.max_angular_ddeg_s == 900);
    r = cmd_set_config(&s, XF_CFG_MAX_ANGULAR_DDEG_S, 901, 15, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);
    r = cmd_set_config(&s, XF_CFG_MAX_ANGULAR_DDEG_S, 99, 16, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);

    /* 未开放/只读参数 */
    r = cmd_set_config(&s, XF_CFG_STALL_CURRENT_MA, 1000, 17, &ack);
    XF_CHECK(r == XF_RES_UNSUPPORTED && ack.ack.result == XF_RES_UNSUPPORTED);
    r = cmd_set_config(&s, XF_CFG_STALL_TIME_MS, 100, 18, &ack);
    XF_CHECK(r == XF_RES_UNSUPPORTED);
    r = cmd_set_config(&s, 0x7F, 1, 19, &ack);
    XF_CHECK(r == XF_RES_UNSUPPORTED);
    r = cmd_set_config(&s, XF_CFG_RO_WATCHDOG_TIMEOUT_MS, 500, 20, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE && ack.ack.result == XF_RES_REJECTED_RANGE);
    XF_CHECK(s.max_linear_mm_s == 300);

    /* GET_CONFIG：配置值 + 只读安全常量 */
    r = cmd_get_config(&s, XF_CFG_MAX_LINEAR_SPEED_MM_S, 21, &ack);
    XF_CHECK(r == XF_RES_OK && ack.ack.ack_cmd == XF_CMD_GET_CONFIG);
    XF_CHECK(xf_safety_get_config_value(&s, XF_CFG_MAX_LINEAR_SPEED_MM_S, &cv));
    XF_CHECK(cv.result == XF_RES_OK && cv.value == 300);
    XF_CHECK(xf_safety_get_config_value(&s, XF_CFG_MAX_ANGULAR_DDEG_S, &cv) && cv.value == 900);
    XF_CHECK(xf_safety_get_config_value(&s, XF_CFG_RO_WATCHDOG_TIMEOUT_MS, &cv) && cv.value == 300);
    XF_CHECK(xf_safety_get_config_value(&s, XF_CFG_RO_HARD_MAX_LINEAR_MM_S, &cv) && cv.value == 500);
    XF_CHECK(xf_safety_get_config_value(&s, XF_CFG_RO_ACTION_MAX_MS, &cv) && cv.value == 3000);
    XF_CHECK(xf_safety_get_config_value(&s, XF_CFG_RO_ACTION_MAX_DIST_MM, &cv) && cv.value == 500);
    XF_CHECK(xf_safety_get_config_value(&s, XF_CFG_RO_PROTOCOL_VERSION, &cv) && cv.value == 2);
    XF_CHECK(xf_safety_get_config_value(&s, XF_CFG_RO_FW_VERSION_CODE, &cv) && cv.value == (int32_t)XF_FW_VERSION_CODE);
    XF_CHECK(!xf_safety_get_config_value(&s, XF_CFG_STALL_CURRENT_MA, &cv) && cv.result == XF_RES_UNSUPPORTED);
    r = cmd_get_config(&s, XF_CFG_STALL_CURRENT_MA, 22, &ack);
    XF_CHECK(r == XF_RES_UNSUPPORTED && ack.ack.result == XF_RES_UNSUPPORTED);
    r = cmd_get_config(&s, 0x7F, 23, &ack);
    XF_CHECK(r == XF_RES_UNSUPPORTED);

    /* 设到 500 后 500 接受、501 拒绝 */
    setup_ready(&s);
    XF_CHECK(cmd_set_config(&s, XF_CFG_MAX_LINEAR_SPEED_MM_S, 500, 5, &ack) == XF_RES_OK);
    XF_CHECK(cmd_velocity(&s, 500, 0, 6, 0) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_RUNNING && s.actual_linear_mm_s == 500);
    XF_CHECK(cmd_velocity(&s, 501, 0, 7, 0) == XF_RES_REJECTED_RANGE);
    XF_CHECK(s.state == XF_STATE_BRAKING);

    /* RUNNING 状态禁止 SET_CONFIG */
    setup_ready(&s);
    XF_CHECK(cmd_velocity(&s, 100, 0, 5, 0) == XF_RES_OK);
    r = cmd_set_config(&s, XF_CFG_MAX_LINEAR_SPEED_MM_S, 500, 6, &ack);
    XF_CHECK(r == XF_RES_REJECTED_STATE && ack.ack.result == XF_RES_REJECTED_STATE);
    XF_CHECK(s.max_linear_mm_s == 200);
    XF_CHECK(s.state == XF_STATE_RUNNING);

    /* QUERY_STATUS 与 QUERY_VERSION 应答 */
    {
        setup_ready(&s);
        r = send_cmd(&s, XF_CMD_QUERY_STATUS, 0, 0, 0, 10, &ack);
        XF_CHECK(r == XF_RES_OK && ack.expect_ack && ack.ack.ack_cmd == XF_CMD_QUERY_STATUS);
        XF_CHECK(s.state == XF_STATE_READY);
        r = send_cmd(&s, XF_CMD_QUERY_VERSION, 0, 0, 0, 11, &ack);
        XF_CHECK(r == XF_RES_OK && ack.expect_ack && ack.ack.ack_cmd == XF_CMD_QUERY_VERSION);
        {
            xf_version_info_t vi;
            xf_safety_get_version_info(&s, &vi);
            XF_CHECK(vi.hw_node == XF_HW_NODE_CHASSIS_MCU);
            XF_CHECK(vi.protocol_ver == XF_PROTO_VERSION);
            XF_CHECK(vi.fw_major == 0 && vi.fw_minor == 2 && vi.fw_patch == 0);
            XF_CHECK(vi.boot_slot == 0xFF && vi.reserved == 0);
        }
    }

    /* 临界低电量：拒绝新运动并刹车 */
    {
        xf_safety_t b;
        setup_ready(&b);
        XF_CHECK(cmd_velocity(&b, 100, 0, 5, 0) == XF_RES_OK);
        xf_safety_report_battery(&b, 9500, 6);
        XF_CHECK((b.aux_flags & XF_AUX_LOW_BATTERY_CRITICAL) != 0);
        XF_CHECK((b.fault_flags & XF_FAULT_LOW_BATTERY) != 0);
        XF_CHECK(b.state == XF_STATE_BRAKING);
        XF_CHECK(b.last_event.event_code == XF_EVT_LOW_BATTERY_CRITICAL && b.last_event.arg == 9500);
        XF_CHECK(cmd_velocity(&b, 100, 0, 7, 0) == XF_RES_REJECTED_STATE);
        xf_safety_report_battery(&b, 12000, 8);
        XF_CHECK((b.aux_flags & XF_AUX_LOW_BATTERY_CRITICAL) == 0);
        XF_CHECK((b.fault_flags & XF_FAULT_LOW_BATTERY) == 0);
        XF_CHECK(cmd_velocity(&b, 100, 0, 9, 0) == XF_RES_OK);
        XF_CHECK(b.state == XF_STATE_RUNNING);
    }
}

void test_safety_actions_and_watchdog(void)
{
    xf_safety_t s;
    xf_ack_reply_t ack;
    xf_result_t r;
    uint32_t t;

    /* 单次动作距离上限 50cm（200 mm/s -> 2.5s 达到 500mm，先于 3s） */
    setup_ready(&s);
    XF_CHECK(cmd_velocity(&s, 200, 0, 0, 0) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_RUNNING);
    for (t = 10; t <= 2500; t += 10) {
        if (t % 50 == 0 && t < 2500) {
            /* 周期重发速度指令不重置单次动作预算 */
            XF_CHECK(cmd_velocity(&s, 200, 0, t, 0) == XF_RES_OK);
        }
        if (t == 2490) {
            xf_safety_tick(&s, t);
            XF_CHECK(s.state == XF_STATE_RUNNING);
            XF_CHECK(s.action_distance_mm == 498);
        } else {
            xf_safety_tick(&s, t);
        }
    }
    XF_CHECK(s.state == XF_STATE_BRAKING);
    XF_CHECK(s.action_stop_latched);
    XF_CHECK(s.brake_source == XF_BRAKE_SRC_ACTION_LIMIT);
    XF_CHECK(s.has_event && s.last_event.event_code == XF_EVT_ACTION_LIMIT_STOP);
    XF_CHECK(s.last_event.detail == 2);
    XF_CHECK(s.last_event.arg == 500);
    XF_CHECK(s.actual_linear_mm_s == 0);
    XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) == 0);

    /* 动作上限锁存：须先收到零速指令，再发非零指令才恢复 */
    r = cmd_velocity(&s, 200, 0, 2510, 0);
    XF_CHECK(r == XF_RES_REJECTED_STATE);
    XF_CHECK(s.state == XF_STATE_BRAKING);
    r = cmd_velocity(&s, 0, 0, 2520, 0);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_BRAKING);
    XF_CHECK(!s.action_stop_latched);
    r = cmd_velocity(&s, 200, 0, 2530, 0);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_RUNNING);
    XF_CHECK(s.action_elapsed_ms == 0 && s.action_distance_mm == 0);

    /* 单次动作时间上限 3s（100 mm/s 仅 300mm，先到 3s） */
    setup_ready(&s);
    XF_CHECK(cmd_velocity(&s, 100, 0, 0, 0) == XF_RES_OK);
    for (t = 10; t <= 3000; t += 10) {
        if (t % 100 == 0 && t < 3000) {
            XF_CHECK(cmd_velocity(&s, 100, 0, t, 0) == XF_RES_OK);
        }
        if (t == 2990) {
            xf_safety_tick(&s, t);
            XF_CHECK(s.state == XF_STATE_RUNNING);
            XF_CHECK(s.action_distance_mm == 299);
        } else {
            xf_safety_tick(&s, t);
        }
    }
    XF_CHECK(s.state == XF_STATE_BRAKING);
    XF_CHECK(s.last_event.event_code == XF_EVT_ACTION_LIMIT_STOP);
    XF_CHECK(s.last_event.detail == 1);
    XF_CHECK(s.last_event.arg == 3000);

    /* 原地转向（linear=0）：距离 0，3s 时间上限同样生效 */
    setup_ready(&s);
    XF_CHECK(cmd_velocity(&s, 0, 300, 0, 0) == XF_RES_OK);
    for (t = 10; t <= 3000; t += 10) {
        if (t % 100 == 0 && t < 3000) {
            XF_CHECK(cmd_velocity(&s, 0, 300, t, 0) == XF_RES_OK);
        }
        xf_safety_tick(&s, t);
    }
    XF_CHECK(s.state == XF_STATE_BRAKING);
    XF_CHECK(s.action_distance_mm == 0);
    XF_CHECK(s.last_event.event_code == XF_EVT_ACTION_LIMIT_STOP && s.last_event.detail == 1);

    /* 看门狗：RUNNING 下 300ms 无有效帧 -> BRAKING + COMM_LOST + 事件 */
    xf_safety_init(&s, 0);
    xf_safety_boot_complete(&s, 0);
    XF_CHECK(cmd_heartbeat(&s, 0) == XF_RES_OK);
    XF_CHECK(cmd_arm(&s, 0xA5, 10, &ack) == XF_RES_OK);
    XF_CHECK(cmd_velocity(&s, 200, 0, 20, 0) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_RUNNING);
    xf_safety_tick(&s, 319);
    XF_CHECK(s.state == XF_STATE_RUNNING); /* 299ms，未超时 */
    xf_safety_tick(&s, 321);
    XF_CHECK(s.state == XF_STATE_BRAKING); /* 301ms，触发 */
    XF_CHECK(s.comm_lost);
    XF_CHECK((s.fault_flags & XF_FAULT_COMM_LOST) != 0);
    XF_CHECK(s.last_event.event_code == XF_EVT_WATCHDOG_BRAKE);
    XF_CHECK(s.last_event.detail == (uint8_t)XF_STATE_RUNNING);
    XF_CHECK(s.last_event.arg == 301);
    XF_CHECK(s.actual_linear_mm_s == 0);

    /* 心跳恢复清除 COMM_LOST，但不自动恢复运动；需新的合法速度指令 */
    XF_CHECK(cmd_heartbeat(&s, 330) == XF_RES_OK);
    XF_CHECK(!s.comm_lost);
    XF_CHECK((s.fault_flags & XF_FAULT_COMM_LOST) == 0);
    XF_CHECK(s.state == XF_STATE_BRAKING);
    XF_CHECK(cmd_velocity(&s, 100, 0, 340, 0) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_RUNNING);
    XF_CHECK(s.actual_linear_mm_s == 100);

    /* 边界：恰好 300ms 不触发，301ms 触发 */
    xf_safety_init(&s, 0);
    xf_safety_boot_complete(&s, 0);
    XF_CHECK(cmd_heartbeat(&s, 0) == XF_RES_OK);
    XF_CHECK(cmd_arm(&s, 0xA5, 0, &ack) == XF_RES_OK);
    XF_CHECK(cmd_velocity(&s, 100, 0, 0, 0) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_RUNNING);
    xf_safety_tick(&s, 300);
    XF_CHECK(s.state == XF_STATE_RUNNING);
    xf_safety_tick(&s, 301);
    XF_CHECK(s.state == XF_STATE_BRAKING);

    /* READY 下超时不触发运动刹车，仅置 COMM_LOST；SAFE 同理 */
    xf_safety_init(&s, 0);
    xf_safety_boot_complete(&s, 0);
    XF_CHECK(cmd_heartbeat(&s, 0) == XF_RES_OK);
    XF_CHECK(cmd_arm(&s, 0xA5, 10, &ack) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_READY);
    xf_safety_tick(&s, 100);
    XF_CHECK(s.state == XF_STATE_READY);
    xf_safety_tick(&s, 400);
    XF_CHECK(s.state == XF_STATE_READY);
    XF_CHECK((s.fault_flags & XF_FAULT_COMM_LOST) != 0);
    XF_CHECK(cmd_heartbeat(&s, 410) == XF_RES_OK);
    XF_CHECK((s.fault_flags & XF_FAULT_COMM_LOST) == 0);

    xf_safety_init(&s, 0);
    xf_safety_boot_complete(&s, 0);
    xf_safety_tick(&s, 500);
    XF_CHECK(s.state == XF_STATE_SAFE);
    XF_CHECK((s.fault_flags & XF_FAULT_COMM_LOST) != 0);

    /* 被拒绝的越界速度指令不刷新看门狗 */
    setup_ready(&s);
    XF_CHECK(cmd_velocity(&s, 100, 0, 0, 0) == XF_RES_OK);
    XF_CHECK(s.last_valid_rx_ms == 0);
    XF_CHECK(cmd_velocity(&s, 999, 0, 200, 0) == XF_RES_REJECTED_RANGE);
    XF_CHECK(s.last_valid_rx_ms == 0);
}

void test_safety_invalid_and_obstacles(void)
{
    xf_safety_t s;
    xf_ack_reply_t ack;
    xf_result_t r;
    uint32_t i;

    /* 连续 10 帧/1s 非法帧 -> BRAKING + INVALID_CMD；干净窗口 1s 后清除 */
    xf_safety_init(&s, 0);
    xf_safety_boot_complete(&s, 0);
    XF_CHECK(cmd_heartbeat(&s, 0) == XF_RES_OK);
    XF_CHECK(cmd_arm(&s, 0xA5, 1, &ack) == XF_RES_OK);
    for (i = 0; i < 9; ++i) {
        xf_safety_on_rx_error(&s, 10 + i, 1, 0);
    }
    XF_CHECK(s.state == XF_STATE_READY);
    XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) == 0);
    XF_CHECK(s.invalid_count == 9);
    xf_safety_on_rx_error(&s, 20, 1, 0); /* 第 10 帧 */
    XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) != 0);
    XF_CHECK(s.state == XF_STATE_BRAKING);
    XF_CHECK(s.last_event.event_code == XF_EVT_BRAKE_APPLIED);

    /* 单帧合法不会立即清除；窗口内无合法帧也不清 */
    XF_CHECK(cmd_heartbeat(&s, 100) == XF_RES_OK);
    xf_safety_tick(&s, 1019);
    XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) != 0);
    xf_safety_tick(&s, 1020);
    XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) == 0);
    XF_CHECK(s.invalid_count == 0);

    /* 窗口内没有合法帧：过了 1s 也不清除，直到收到合法帧 */
    for (i = 0; i < 10; ++i) {
        xf_safety_on_rx_error(&s, 2000 + i, 1, 0);
    }
    XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) != 0);
    xf_safety_tick(&s, 3500);
    XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) != 0);
    XF_CHECK(cmd_heartbeat(&s, 3600) == XF_RES_OK);
    xf_safety_tick(&s, 3601);
    XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) == 0);

    /* 超过 1s 的非法帧不累计到阈值（窗口重置后从 1 重新计数） */
    setup_ready(&s);
    for (i = 0; i < 9; ++i) {
        xf_safety_on_rx_error(&s, 10 + i * 200, 1, 0);
    }
    XF_CHECK(s.invalid_count == 3);
    XF_CHECK(s.state == XF_STATE_READY);
    XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) == 0);

    /* 非法越界速度立即置 INVALID_CMD 并刹车 */
    setup_ready(&s);
    XF_CHECK(cmd_velocity(&s, 201, 0, 10, 0) == XF_RES_REJECTED_RANGE);
    XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) != 0);
    XF_CHECK(s.state == XF_STATE_BRAKING);

    /* 未知 CMD：UNSUPPORTED + 计数 */
    setup_ready(&s);
    r = send_cmd(&s, 0x0F, 0, 0, 0, 10, &ack);
    XF_CHECK(r == XF_RES_UNSUPPORTED);
    XF_CHECK(ack.expect_ack && ack.ack.result == XF_RES_UNSUPPORTED && ack.ack.ack_cmd == 0x0F);
    XF_CHECK(s.invalid_count == 1);
    XF_CHECK(s.last_event.event_code == XF_EVT_INVALID_CMD_REJECTED && s.last_event.detail == 3);

    /* 长度错误的帧拒绝 */
    {
        uint8_t pl[5] = { 0 };
        setup_ready(&s);
        r = send_cmd(&s, XF_CMD_SET_VELOCITY, 0, pl, 5, 10, 0);
        XF_CHECK(r == XF_RES_REJECTED_RANGE);
        XF_CHECK(s.state == XF_STATE_READY);
        XF_CHECK(s.last_event.event_code == XF_EVT_INVALID_CMD_REJECTED && s.last_event.detail == 1);
    }

    /* 避障：前向停车区（<=300mm）禁止前进、允许后退；停车区不设 INVALID_CMD */
    {
        int16_t d[1] = { 250 };
        setup_ready(&s);
        xf_safety_set_obstacles(&s, d, 1, false, false, 2);
        XF_CHECK((s.aux_flags & XF_AUX_OBSTACLE_STOP) != 0);
        XF_CHECK((s.aux_flags & XF_AUX_OBSTACLE_SLOW) == 0);
        r = cmd_velocity(&s, 100, 0, 3, 0);
        XF_CHECK(r == XF_RES_REJECTED_STATE);
        XF_CHECK(s.state == XF_STATE_READY);
        XF_CHECK(s.actual_linear_mm_s == 0);
        XF_CHECK(s.last_event.event_code == XF_EVT_OBSTACLE_STOP &&
                 s.last_event.detail == 1 && s.last_event.arg == 250);
        XF_CHECK((s.fault_flags & XF_FAULT_INVALID_CMD) == 0);
        /* 后退脱离允许 */
        r = cmd_velocity(&s, -100, 0, 4, 0);
        XF_CHECK(r == XF_RES_OK);
        XF_CHECK(s.state == XF_STATE_RUNNING && s.actual_linear_mm_s == -100);
    }

    /* 避障：RUNNING 中前向遇到停车区 -> 立即刹车 */
    {
        int16_t clear[1] = { 800 };
        int16_t d[1] = { 250 };
        setup_ready(&s);
        xf_safety_set_obstacles(&s, clear, 1, false, false, 1);
        XF_CHECK(cmd_velocity(&s, 100, 0, 2, 0) == XF_RES_OK);
        XF_CHECK(s.state == XF_STATE_RUNNING);
        xf_safety_set_obstacles(&s, d, 1, false, false, 3);
        XF_CHECK(s.state == XF_STATE_BRAKING);
        XF_CHECK(s.last_event.event_code == XF_EVT_OBSTACLE_STOP && s.last_event.detail == 1);
        XF_CHECK(s.actual_linear_mm_s == 0);
    }

    /* 避障：前向传感器故障 -> 禁止前进（detail=2），允许后退 */
    {
        int16_t d[1] = { 800 };
        setup_ready(&s);
        xf_safety_set_obstacles(&s, d, 1, true, false, 2);
        XF_CHECK((s.aux_flags & XF_AUX_OBSTACLE_STOP) != 0);
        XF_CHECK((s.fault_flags & XF_FAULT_SENSOR) != 0);
        XF_CHECK(s.last_event.event_code == XF_EVT_SENSOR_FAULT);
        r = cmd_velocity(&s, 100, 0, 3, 0);
        XF_CHECK(r == XF_RES_REJECTED_STATE);
        XF_CHECK(s.last_event.event_code == XF_EVT_OBSTACLE_STOP && s.last_event.detail == 2);
        r = cmd_velocity(&s, -100, 0, 4, 0);
        XF_CHECK(r == XF_RES_OK);
    }

    /* 避障：防跌落对任何运动生效（detail=3） */
    {
        setup_ready(&s);
        xf_safety_set_obstacles(&s, 0, 0, false, true, 2);
        XF_CHECK(s.last_event.event_code == XF_EVT_OBSTACLE_STOP && s.last_event.detail == 3);
        r = cmd_velocity(&s, 0, 300, 3, 0);
        XF_CHECK(r == XF_RES_REJECTED_STATE);
        r = cmd_velocity(&s, -100, 0, 4, 0);
        XF_CHECK(r == XF_RES_REJECTED_STATE);
        XF_CHECK(s.state == XF_STATE_READY);
    }

    /* 避障降速区（<=500mm）：前进限到配置上限的 30%，后退不受限 */
    {
        int16_t d[1] = { 400 };
        setup_ready(&s);
        xf_safety_set_obstacles(&s, d, 1, false, false, 2);
        XF_CHECK((s.aux_flags & XF_AUX_OBSTACLE_SLOW) != 0);
        XF_CHECK((s.aux_flags & XF_AUX_OBSTACLE_STOP) == 0);
        XF_CHECK(cmd_velocity(&s, 200, 0, 3, 0) == XF_RES_OK);
        XF_CHECK(s.state == XF_STATE_RUNNING);
        XF_CHECK(s.actual_linear_mm_s == 60); /* 200 * 30% */
        XF_CHECK(s.last_event.event_code != XF_EVT_OBSTACLE_STOP);
        setup_ready(&s);
        xf_safety_set_obstacles(&s, d, 1, false, false, 2);
        XF_CHECK(cmd_velocity(&s, -200, 0, 3, 0) == XF_RES_OK);
        XF_CHECK(s.actual_linear_mm_s == -200);
    }

    /* 正常区（>500mm）与无效读数按故障处理 */
    {
        int16_t far_d[1] = { 600 };
        int16_t bad[1] = { 0 };
        setup_ready(&s);
        xf_safety_set_obstacles(&s, far_d, 1, false, false, 2);
        XF_CHECK((s.aux_flags & (XF_AUX_OBSTACLE_STOP | XF_AUX_OBSTACLE_SLOW)) == 0);
        XF_CHECK(cmd_velocity(&s, 200, 0, 3, 0) == XF_RES_OK);
        XF_CHECK(s.actual_linear_mm_s == 200);
        setup_ready(&s);
        xf_safety_set_obstacles(&s, bad, 1, false, false, 2);
        XF_CHECK((s.aux_flags & XF_AUX_OBSTACLE_STOP) != 0);
        r = cmd_velocity(&s, 100, 0, 3, 0);
        XF_CHECK(r == XF_RES_REJECTED_STATE);
        XF_CHECK(s.last_event.detail == 2);
    }
}

void test_safety_ota_bridge(void)
{
    xf_safety_t s;
    xf_ota_t ota;
    uint8_t storage[128];
    uint8_t image[64];
    uint32_t crc;
    uint32_t i;
    xf_ack_reply_t ack;
    xf_result_t r;
    uint8_t pl[64];
    uint32_t offset;

    for (i = 0; i < 64; ++i) {
        image[i] = (uint8_t)(i * 3u + 1u);
    }
    crc = xf_crc32(image, 64);

    xf_safety_init(&s, 0);
    xf_safety_boot_complete(&s, 0);
    xf_ota_init(&ota, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_safety_attach_ota(&s, &ota);
    XF_CHECK(xf_safety_can_start_ota(&s));

    /* READY 状态不允许 OTA_BEGIN */
    XF_CHECK(cmd_heartbeat(&s, 1) == XF_RES_OK);
    XF_CHECK(cmd_arm(&s, 0xA5, 2, &ack) == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_READY);
    xf_put_u32_le(&pl[0], 64);
    xf_put_u32_le(&pl[4], crc);
    r = send_cmd(&s, XF_CMD_OTA_BEGIN, 0, pl, 8, 3, &ack);
    XF_CHECK(r == XF_RES_REJECTED_STATE);
    XF_CHECK(ack.ack.result == XF_RES_REJECTED_STATE);
    XF_CHECK(ota.state == XF_OTA_STATE_IDLE);

    /* 回到 SAFE 需 BRAKE？READY -> BRAKE -> BRAKING 不能回 SAFE；新建安全态验证 */
    xf_safety_init(&s, 0);
    xf_safety_boot_complete(&s, 0);
    xf_ota_init(&ota, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_safety_attach_ota(&s, &ota);
    XF_CHECK(xf_safety_can_start_ota(&s));

    /* SAFE 状态 OTA_BEGIN 受理 */
    xf_put_u32_le(&pl[0], 64);
    xf_put_u32_le(&pl[4], crc);
    r = send_cmd(&s, XF_CMD_OTA_BEGIN, 0x01, pl, 8, 10, &ack);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(ack.expect_ack && ack.ack.ack_cmd == XF_CMD_OTA_BEGIN && ack.ack.result == XF_RES_OK);
    XF_CHECK(ota.state == XF_OTA_STATE_RECEIVING);
    XF_CHECK(xf_ota_is_busy(&ota));
    XF_CHECK(!xf_safety_can_start_ota(&s));

    /* 升级期间禁止 ARM */
    XF_CHECK(cmd_heartbeat(&s, 11) == XF_RES_OK);
    r = cmd_arm(&s, 0xA5, 12, &ack);
    XF_CHECK(r == XF_RES_REJECTED_STATE && ack.ack.detail == XF_DETAIL_OTA_BUSY);
    XF_CHECK(s.state == XF_STATE_SAFE);

    /* 分 4 块传输（每块 16 字节） */
    offset = 0;
    for (i = 0; i < 4; ++i) {
        uint8_t chunk[16];
        uint8_t j;
        for (j = 0; j < 16; ++j) {
            chunk[j] = image[offset + j];
        }
        XF_CHECK(xf_enc_ota_data(offset, chunk, 16, pl, 20));
        r = send_cmd(&s, XF_CMD_OTA_DATA, (uint8_t)(0x10 + i), pl, 20, 20 + i * 10, &ack);
        XF_CHECK(r == XF_RES_OK);
        XF_CHECK(!ack.expect_ack); /* 成功的数据帧不应答 */
        offset += 16;
        XF_CHECK(ota.bytes_received == offset);
        XF_CHECK(ota.progress_pct == (uint8_t)(offset * 100u / 64u));
    }

    /* OTA_END：版本 0.3.0，校验通过 -> REBOOTING */
    xf_put_u32_le(pl, 0x00030000u);
    r = send_cmd(&s, XF_CMD_OTA_END, 0x20, pl, 4, 100, &ack);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(ack.expect_ack && ack.ack.ack_cmd == XF_CMD_OTA_END && ack.ack.result == XF_RES_OK);
    XF_CHECK(ota.state == XF_OTA_STATE_REBOOTING);
    XF_CHECK(ota.pending_reboot);
    XF_CHECK(ota.result == XF_OTA_RES_OK);
    {
        xf_ota_status_t st;
        xf_ota_build_status(&ota, &st);
        XF_CHECK(st.state == XF_OTA_STATE_REBOOTING && st.progress_pct == 100 &&
                 st.result == XF_OTA_RES_OK && st.bytes_received == 64);
    }
    /* REBOOTING 期间仍为 busy */
    XF_CHECK(cmd_heartbeat(&s, 101) == XF_RES_OK);
    XF_CHECK(cmd_arm(&s, 0xA5, 102, &ack) == XF_RES_REJECTED_STATE);
    XF_CHECK(ack.ack.detail == XF_DETAIL_OTA_BUSY);

    /* 新固件自检通过：确认新版本，OTA 结束，可重新 ARM */
    XF_CHECK(xf_ota_confirm_reboot(&ota, true, 110));
    XF_CHECK(ota.state == XF_OTA_STATE_DONE);
    XF_CHECK(ota.current_version_code == 0x00030000u);
    XF_CHECK(!xf_ota_is_busy(&ota));
    XF_CHECK(cmd_heartbeat(&s, 120) == XF_RES_OK);
    r = cmd_arm(&s, 0xA5, 121, &ack);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(s.state == XF_STATE_READY);

    /* 未挂接 OTA 模块时返回 UNSUPPORTED */
    {
        xf_safety_t s2;
        xf_ota_t ota2;
        xf_safety_init(&s2, 0);
        xf_safety_boot_complete(&s2, 0);
        xf_ota_init(&ota2, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
        r = send_cmd(&s2, XF_CMD_OTA_BEGIN, 0, pl, 8, 10, &ack);
        XF_CHECK(r == XF_RES_UNSUPPORTED && ack.ack.result == XF_RES_UNSUPPORTED);
        XF_CHECK(xf_safety_can_start_ota(&s2)); /* 未挂接时 SAFE 仍可升级（由集成层挂接 OTA） */
    }
}
