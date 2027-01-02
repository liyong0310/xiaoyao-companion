/*
 * 小药机器人固件 —— 平台无关 C 核心：云台二自由度舵机控制状态机
 *
 * 契约：firmware/docs/interfaces.md v0.2 第 4、6.3 节
 * 覆盖：
 *  - 状态机 BOOT / IDLE_HOLD / HOMING / MOVING / BLOCKED_LIMIT / ESTOP_LATCHED /
 *    FAULT_LATCHED / LOST_HOLD
 *  - 软件限位（pan -90.0°~+90.0°，tilt -20.0°~+60.0°）、速度上限（默认 60°/s，100~900 ddeg/s）
 *  - 300ms 失联：停止运动并保持当前位置、**不卸力**（torque 保持使能，B5）
 *  - 急停锁存并保持位置、不卸力（B5）；物理复位 + 本地清除（默认禁止远程清除，B8）
 *  - 归零/回中受阻或超时 -> FAULT_LATCHED；受阻/限位 -> BLOCKED_LIMIT（需清除障碍）
 *  - OTA 委托（仅 IDLE_HOLD 允许，云台 OTA 帧 0x1A..0x1D）
 *
 * 标准 C99，不依赖第三方库、不依赖硬件、不调用 libc。
 *
 * 并发/线程约定（L-R3）：本模块（含状态机与单槽 last_event）**非线程安全、非 ISR 安全**；
 * 所有 API 必须由硬件适配层在单一执行上下文（主循环或同一 RTOS 任务）串行调用。
 * 若 ISR 需上报受阻/故障，由适配层在外部排队并转交任务调用 report_*。
 */
#ifndef XF_GIMBAL_H
#define XF_GIMBAL_H

#include "protocol.h"
#include "ota.h"

#ifdef __cplusplus
extern "C" {
#endif

/* 角度范围占位（0.1°，待结构/舵机选型后标定） */
#define XF_G_PAN_MIN_DDEG              (-900)
#define XF_G_PAN_MAX_DDEG              (900)
#define XF_G_TILT_MIN_DDEG             (-200)
#define XF_G_TILT_MAX_DDEG             (600)
#define XF_G_HOME_PAN_DDEG             0
#define XF_G_HOME_TILT_DDEG            0

/* 速度上限 */
#define XF_G_DEFAULT_MAX_SPEED_DDEG_S  600u
#define XF_G_MIN_MAX_SPEED_DDEG_S      100u
#define XF_G_MAX_MAX_SPEED_DDEG_S      900u
#define XF_G_HOME_SPEED_DDEG_S         200u /* 归零低速占位（约 20°/s） */

#define XF_G_LOST_TIMEOUT_MS           300u
#define XF_G_HOME_TIMEOUT_MS           10000u /* 归零超时占位 */

/* 事件环形队列长度（避免单槽 last_event 覆盖连续事件） */
#define XF_GIMBAL_EVENT_QUEUE_LEN 16u

/* 云台故障原因位（与 fault_flags 对齐） */
#define XF_GCAUSE_BLOCKED      XF_GFAULT_BLOCKED
#define XF_GCAUSE_LIMIT        XF_GFAULT_LIMIT
#define XF_GCAUSE_SERVO        XF_GFAULT_SERVO
#define XF_GCAUSE_HOME_FAILED  XF_GFAULT_HOME_FAILED

typedef struct {
    xf_gimbal_state_t state;
    int16_t actual_pan_ddeg;
    int16_t actual_tilt_ddeg;
    int16_t target_pan_ddeg;
    int16_t target_tilt_ddeg;
    uint32_t pan_step_frac;       /* 0..999：0.1°*ms 步进余数，避免高频 tick 低速丢步 */
    uint32_t tilt_step_frac;
    uint16_t max_speed_ddeg_s;
    uint16_t cmd_speed_ddeg_s;
    uint8_t fault_flags;
    uint8_t fault_cause_mask;
    uint8_t fault_latch_bits;
    uint8_t estop_state;          /* bit0=物理, bit1=软件（遥测口径同底盘） */
    bool physical_estop_active;
    bool torque_enabled;          /* 舵机输出保持使能（不卸力）；失联/急停均保持 true */
    uint32_t last_valid_rx_ms;
    uint32_t last_tick_ms;
    uint32_t homing_start_ms;
    uint32_t home_timeout_ms;
    uint8_t servo_temp_c;         /* 0xFF=无回读（PWM 方案） */
    bool allow_remote_clear_estop;
    bool ota_busy;
    xf_ota_t *ota;
    uint32_t last_event_ms;
    xf_event_t last_event;        /* 最近一条事件（兼容单槽读取） */
    xf_event_t event_queue[XF_GIMBAL_EVENT_QUEUE_LEN]; /* 事件环形队列（按发生顺序） */
    uint8_t event_head;
    uint8_t event_count;
    uint32_t event_dropped;
    bool has_event;
} xf_gimbal_t;

void xf_gimbal_init(xf_gimbal_t *g, uint32_t now_ms);
void xf_gimbal_boot_complete(xf_gimbal_t *g, uint32_t now_ms);
void xf_gimbal_set_allow_remote_clear(xf_gimbal_t *g, bool allow);
void xf_gimbal_attach_ota(xf_gimbal_t *g, xf_ota_t *ota);

/* 周期 tick：按速度上限推进运动、检测失联/归零超时 */
void xf_gimbal_tick(xf_gimbal_t *g, uint32_t now_ms);
/* 链路活跃心跳（同总线/同 MCU 时可把底盘 HEARTBEAT 视为全局链路活跃） */
void xf_gimbal_note_link_activity(xf_gimbal_t *g, uint32_t now_ms);
void xf_gimbal_update_physical_estop(xf_gimbal_t *g, bool active, uint32_t now_ms);

/* 帧处理：云台 CMD 0x11/0x12/0x13、全局 0x04/0x05、云台 OTA 0x1A..0x1D、0x1E */
xf_result_t xf_gimbal_handle_frame(xf_gimbal_t *g, const xf_frame_t *f, uint32_t now_ms, xf_ack_reply_t *ack);
void xf_gimbal_on_rx_error(xf_gimbal_t *g, uint32_t now_ms, uint8_t detail, uint16_t arg);

/* 受阻/限位、舵机故障输入与清除 */
void xf_gimbal_report_blocked(xf_gimbal_t *g, uint8_t axis, uint16_t load, uint32_t now_ms);
void xf_gimbal_report_servo_fault(xf_gimbal_t *g, uint8_t servo_id, uint16_t code, uint32_t now_ms);
void xf_gimbal_clear_fault_cause(xf_gimbal_t *g, uint8_t cause_bit);

/* 本地维护清除急停/故障锁存（物理复位为必须条件；默认禁止远程清除） */
xf_result_t xf_gimbal_local_clear_estop(xf_gimbal_t *g, uint8_t confirm, uint32_t now_ms);

bool xf_gimbal_can_start_ota(const xf_gimbal_t *g);
void xf_gimbal_get_version_info(const xf_gimbal_t *g, xf_version_info_t *out);
void xf_gimbal_build_telemetry(const xf_gimbal_t *g, xf_gimbal_telemetry_t *out);
/* 取出最早一条未读事件；返回 false 表示队列为空（与 safety 相同：非线程/ISR 安全，需串行调用） */
bool xf_gimbal_pop_event(xf_gimbal_t *g, xf_event_t *out);

#ifdef __cplusplus
}
#endif

#endif /* XF_GIMBAL_H */
