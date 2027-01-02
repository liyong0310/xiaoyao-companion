/*
 * 小药机器人固件 —— 平台无关 C 核心：底盘安全监管状态机与限速/看门狗/动作超时
 *
 * 契约：firmware/docs/interfaces.md v0.2（第 3、6、7 节）
 * 覆盖：
 *  - 状态机 BOOT / SAFE / READY / RUNNING / BRAKING / ESTOP_LATCHED / FAULT_LATCHED
 *  - 上电 SAFE、显式 ARM、物理/软件急停锁存、物理复位后 CLEAR_ESTOP（默认禁止远程清除）
 *  - 300ms 看门狗断联刹车（固定不可配置）
 *  - 限速：默认 200 mm/s，硬上限 500 mm/s；角速度默认 600 ddeg/s（100~900）
 *  - 单次动作 3s / 50cm 自动停（B7），先到先停；动作上限触发后须先收到零速指令再开始下一次动作
 *  - 堵转/过流阈值占位接口；故障锁存需人工清除
 *  - 避障（前向 1~3 路 + 防跌落，30~50cm 起步）：前向停车/降速、传感器故障禁止前进
 *  - 非法/越界指令拒绝与 INVALID_CMD 干净窗口清除
 *  - OTA 命令委托（仅 SAFE 状态允许升级，升级期间禁止 ARM）
 *
 * 标准 C99，不依赖第三方库、不依赖硬件、不调用 libc。
 *
 * 并发/线程约定（L-R3）：本模块（含状态机、事件环形队列）**非线程安全、非 ISR 安全**；
 * 所有 API（tick/handle_frame/update_physical_estop/pop_event 等）必须由硬件适配层在
 * 单一执行上下文（主循环或同一 RTOS 任务）串行调用。若需 ISR 与任务间传递事件，
 * 由硬件适配层在外部使用经典无锁 SPSC 环形缓冲，不得在 ISR 中直接调用本模块。
 */
#ifndef XF_SAFETY_H
#define XF_SAFETY_H

#include "protocol.h"
#include "ota.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ---------- 不可配置的安全常量（只读） ---------- */
#define XF_WATCHDOG_TIMEOUT_MS          300u
#define XF_HARD_MAX_LINEAR_MM_S         500
#define XF_DEFAULT_MAX_LINEAR_MM_S      200
#define XF_MIN_MAX_LINEAR_MM_S          200
#define XF_DEFAULT_MAX_ANGULAR_DDEG_S   600
#define XF_MIN_MAX_ANGULAR_DDEG_S       100
#define XF_MAX_MAX_ANGULAR_DDEG_S       900
#define XF_ACTION_MAX_DURATION_MS       3000u
#define XF_ACTION_MAX_DISTANCE_MM       500u
#define XF_INVALID_WINDOW_MS            1000u
#define XF_INVALID_FRAME_THRESHOLD      10u
#define XF_CLEAN_WINDOW_MS              1000u

/* 避障占位阈值（B6：前向 1~3 路 + 防跌落，阈值 30~50cm 起步，实机标定） */
#define XF_OBSTACLE_STOP_MM             300
#define XF_OBSTACLE_SLOW_MM             500
#define XF_OBSTACLE_SLOW_PERCENT        30u
#define XF_OBSTACLE_SENSOR_TIMEOUT_MS   100u
#define XF_OBSTACLE_MAX_SENSORS         3u

/* 事件队列长度（单槽 last_event 会覆盖连续事件；队列按顺序保留最近 N 条供集成层发送） */
#define XF_EVENT_QUEUE_LEN              16u

/* 低电量占位阈值（mV，待电池选型标定；0=禁用） */
#define XF_DEFAULT_LOW_BATTERY_WARN_MV  11000u
#define XF_DEFAULT_LOW_BATTERY_CRIT_MV  10000u

/* 配置参数编号（SET_CONFIG / GET_CONFIG） */
#define XF_CFG_MAX_LINEAR_SPEED_MM_S    0x01u
#define XF_CFG_MAX_ANGULAR_DDEG_S       0x02u
#define XF_CFG_STALL_CURRENT_MA         0x03u
#define XF_CFG_STALL_TIME_MS            0x04u
#define XF_CFG_RO_WATCHDOG_TIMEOUT_MS   0x80u
#define XF_CFG_RO_HARD_MAX_LINEAR_MM_S  0x81u
#define XF_CFG_RO_ACTION_MAX_MS         0x82u
#define XF_CFG_RO_ACTION_MAX_DIST_MM    0x83u
#define XF_CFG_RO_PROTOCOL_VERSION      0x84u
#define XF_CFG_RO_FW_VERSION_CODE       0x85u

/* BRAKING 触发源（EVENT BRAKE_APPLIED.detail） */
#define XF_BRAKE_SRC_CMD            1u
#define XF_BRAKE_SRC_WATCHDOG       2u
#define XF_BRAKE_SRC_DEFENSIVE      3u
#define XF_BRAKE_SRC_ACTION_LIMIT   4u

/* 故障原因位（与 fault_flags 同名位对齐，另加临界欠压） */
#define XF_CAUSE_STALL              0x01u
#define XF_CAUSE_OVERCURRENT        0x02u
#define XF_CAUSE_LOW_BATTERY_CRIT   0x04u
#define XF_CAUSE_DRIVER_FAULT       0x40u

typedef struct {
    xf_chassis_state_t state;
    uint8_t fault_flags;
    uint16_t aux_flags;
    uint8_t estop_state;          /* bit0=物理触发锁存源, bit1=软件触发锁存源（遥测 0/1/2/3） */
    bool physical_estop_active;   /* 物理急停输入当前是否处于触发（未复位） */
    uint8_t fault_cause_mask;     /* 当前仍存在的故障条件（CLEAR_ESTOP 要求其为 0） */
    uint8_t fault_latch_bits;     /* 当前锁存并在 fault_flags 中保持的故障位 */

    uint32_t last_valid_rx_ms;    /* 最近一次被接受的 HEARTBEAT / SET_VELOCITY 时间 */
    bool comm_lost;

    uint16_t max_linear_mm_s;
    uint16_t max_angular_ddeg_s;

    int16_t cmd_linear_mm_s;
    int16_t cmd_angular_ddeg_s;
    int16_t actual_linear_mm_s;
    int16_t actual_angular_ddeg_s;

    /* 单次动作预算 */
    bool action_active;
    bool action_stop_latched;     /* BRAKING 由动作上限触发；需先收到零速指令解除 */
    uint32_t action_elapsed_ms;
    uint32_t action_distance_mm;
    uint32_t action_dist_frac;    /* 0..999，mm*ms 余数 */
    uint8_t brake_source;
    uint8_t prev_state_before_brake;

    bool allow_remote_clear_estop; /* 本地配置，默认 false（B8：默认不允许远程清除） */

    /* 非法指令与干净窗口 */
    uint8_t invalid_count;
    uint32_t invalid_window_start_ms;
    uint32_t last_invalid_ms;
    bool clean_window_active;
    bool clean_window_has_valid;

    /* 电池占位 */
    uint16_t low_battery_warn_mv;
    uint16_t low_battery_crit_mv;
    uint16_t battery_mv;
    bool low_battery_warn_active;
    bool low_battery_crit_active;

    /* 避障输入 */
    int16_t front_mm[XF_OBSTACLE_MAX_SENSORS];
    uint8_t front_sensor_count;
    bool obstacle_sensor_fault;
    bool cliff_detected;
    bool gimbal_estop_indicator;

    /* 堵转/过流阈值占位（0=未标定/未启用；选型后实机标定，B14） */
    uint16_t stall_current_ma;
    uint16_t stall_time_ms;
    uint16_t overcurrent_ma;

    /* 遥测/事件输出 */
    uint16_t current_left_ma;
    uint16_t current_right_ma;
    uint8_t tele_seq;
    uint32_t last_tick_ms;
    uint32_t last_event_ms;
    xf_event_t last_event;        /* 最近一条事件（兼容单槽读取） */
    xf_event_t event_queue[XF_EVENT_QUEUE_LEN]; /* 事件环形队列（按发生顺序） */
    uint8_t event_head;
    uint8_t event_count;
    uint32_t event_dropped;       /* 队列满时丢弃的最旧事件计数 */
    bool has_event;

    /* OTA（仅 SAFE 状态允许） */
    bool ota_busy;
    uint8_t boot_slot;
    uint8_t reset_reason;
    xf_ota_t *ota;
} xf_safety_t;

/* ---------- 生命周期 ---------- */
void xf_safety_init(xf_safety_t *s, uint32_t now_ms);
void xf_safety_boot_complete(xf_safety_t *s, uint32_t now_ms);
void xf_safety_set_allow_remote_clear(xf_safety_t *s, bool allow);
/* 设置低电量阈值（mV；0=禁用）。若 warn_mv>0 且 crit_mv>0，须满足 crit_mv <= warn_mv，否则忽略本次设置。 */
void xf_safety_set_battery_thresholds(xf_safety_t *s, uint16_t warn_mv, uint16_t crit_mv);
void xf_safety_attach_ota(xf_safety_t *s, xf_ota_t *ota);

/* ---------- 周期/事件输入 ---------- */
void xf_safety_tick(xf_safety_t *s, uint32_t now_ms);
void xf_safety_update_physical_estop(xf_safety_t *s, bool active, uint32_t now_ms);
void xf_safety_set_actual_feedback(xf_safety_t *s, int16_t linear_mm_s, int16_t angular_ddeg_s);
/* 前向 1~3 路距离（mm，<=0 视为无效读数）；sensor_fault=true 表示超时/无数据/故障 */
void xf_safety_set_obstacles(xf_safety_t *s, const int16_t *front_mm, uint8_t count,
                             bool sensor_fault, bool cliff, uint32_t now_ms);
void xf_safety_report_stall(xf_safety_t *s, uint8_t motor, uint16_t current_ma, uint32_t now_ms);
void xf_safety_report_overcurrent(xf_safety_t *s, uint8_t motor, uint16_t current_ma, uint32_t now_ms);
void xf_safety_report_driver_fault(xf_safety_t *s, uint8_t driver, uint16_t code, uint32_t now_ms);
/* 故障条件已消除（如电流回落/冷却/驱动恢复），仅清条件，不清锁存指示 */
void xf_safety_clear_fault_cause(xf_safety_t *s, uint8_t cause_bit);
void xf_safety_report_battery(xf_safety_t *s, uint16_t battery_mv, uint32_t now_ms);

/* ---------- 帧处理 ---------- */
/*
 * 处理一帧已通过 UART CRC/CAN 校验并解码的帧（语义校验在本函数内完成）。
 * 返回值：需应答请求返回 ACK 结果码；无需应答返回 XF_RES_OK 或拒绝码（见 ack.expect_ack）。
 * 注意：本函数不负责 UART SEQ 去重（ESTOP 始终接受）与 CAN/UART 发送，由集成层负责。
 */
xf_result_t xf_safety_handle_frame(xf_safety_t *s, const xf_frame_t *f, uint32_t now_ms, xf_ack_reply_t *ack);

/* 协议结构错误（SOF/LEN/CRC/VER 错、未知命令等）上报：detail 同 EVENT INVALID_CMD_REJECTED */
void xf_safety_on_rx_error(xf_safety_t *s, uint32_t now_ms, uint8_t detail, uint16_t arg);

/* 本地维护清除急停/故障锁存（B8：默认只允许本地清除；物理复位为必须条件） */
xf_result_t xf_safety_local_clear_estop(xf_safety_t *s, uint8_t confirm, uint32_t now_ms);

/* 取出最早一条未读事件（环形队列）；返回 false 表示队列为空 */
bool xf_safety_pop_event(xf_safety_t *s, xf_event_t *out);

/* ---------- 查询/遥测 ---------- */
bool xf_safety_get_config_value(const xf_safety_t *s, uint8_t param_id, xf_config_value_t *out);
void xf_safety_get_version_info(const xf_safety_t *s, xf_version_info_t *out);
void xf_safety_build_telemetry1(xf_safety_t *s, xf_telemetry1_t *out); /* 每次调用递增 seq */
void xf_safety_build_telemetry2(const xf_safety_t *s, xf_telemetry2_t *out);
void xf_safety_build_heartbeat(const xf_safety_t *s, uint32_t uptime_ms, xf_heartbeat_telem_t *out);

/* 判断当前是否允许开始 OTA（SAFE 且未升级中且物理急停未触发） */
bool xf_safety_can_start_ota(const xf_safety_t *s);

#ifdef __cplusplus
}
#endif

#endif /* XF_SAFETY_H */
