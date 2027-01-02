/*
 * 小药机器人固件 —— 平台无关 C 核心：协议编解码
 *
 * 契约：firmware/docs/interfaces.md v0.2（已冻结）
 *  - UART（原型/调试等效映射，115200 8N1 3.3V TTL）：AA 55 | VER | CMD | SEQ | LEN | PAYLOAD | CRC16
 *  - CAN（正式，标准帧 2.0A 500 kbit/s）：11-bit ID + DLC 0..8，载荷布局与 UART 完全一致
 *  - 多字节整数小端序（little-endian），有符号数为二进制补码；CRC16 高字节在前
 *  - 协议版本 VER = 0x02（随契约 v0.2 递增）
 *
 * 标准 C99，不依赖第三方库、不依赖硬件、不调用 libc。
 */
#ifndef XF_PROTOCOL_H
#define XF_PROTOCOL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ---------- 版本与帧常量 ---------- */
#define XF_PROTO_VERSION            0x02u

#define XF_FW_VERSION_MAJOR         0u
#define XF_FW_VERSION_MINOR         2u
#define XF_FW_VERSION_PATCH         0u
/* 固件版本码：按字节直观为 MAJOR MINOR PATCH 0x00（0.2.0 -> 0x00020000） */
#define XF_FW_VERSION_CODE          ((uint32_t)(((uint32_t)XF_FW_VERSION_MAJOR << 24) | \
                                               ((uint32_t)XF_FW_VERSION_MINOR << 16) | \
                                               ((uint32_t)XF_FW_VERSION_PATCH << 8)))

#define XF_UART_SOF0                0xAAu
#define XF_UART_SOF1                0x55u
#define XF_UART_HEADER_LEN          6u   /* SOF(2) + VER + CMD + SEQ + LEN */
#define XF_UART_OVERHEAD            8u   /* header + CRC16(2) */
#define XF_UART_MAX_PAYLOAD         64u
#define XF_CAN_MAX_PAYLOAD          8u

/* ---------- UART CMD 定义（与 CAN ID 一一对应，见 3.3 / 4.4） ---------- */
/* Jetson -> 底盘 MCU（CAN 0x100~0x17F） */
#define XF_CMD_HEARTBEAT            0x01u
#define XF_CMD_SET_VELOCITY         0x02u
#define XF_CMD_BRAKE                0x03u
#define XF_CMD_ESTOP                0x04u
#define XF_CMD_CLEAR_ESTOP          0x05u
#define XF_CMD_QUERY_STATUS         0x06u
#define XF_CMD_SET_CONFIG           0x07u
#define XF_CMD_ARM                  0x08u
#define XF_CMD_GET_CONFIG           0x09u
#define XF_CMD_OTA_BEGIN            0x0Au
#define XF_CMD_OTA_DATA             0x0Bu
#define XF_CMD_OTA_END              0x0Cu
#define XF_CMD_OTA_ABORT            0x0Du
#define XF_CMD_QUERY_VERSION        0x0Eu

/* 底盘 MCU -> Jetson（CAN 0x200~0x27F） */
#define XF_CMD_TELEMETRY_1          0x81u
#define XF_CMD_TELEMETRY_2          0x82u
#define XF_CMD_EVENT                0x83u
#define XF_CMD_HEARTBEAT_TELEM      0x84u
#define XF_CMD_ACK                  0x85u
#define XF_CMD_CONFIG_VALUE         0x86u
#define XF_CMD_OTA_STATUS           0x8Au
#define XF_CMD_VERSION_INFO         0x8Bu

/* Jetson -> 云台（CAN 0x300~0x37F；全局急停复用 0x103/0x104 + CMD 0x04/0x05） */
#define XF_CMD_GIMBAL_SET_ANGLE     0x11u
#define XF_CMD_GIMBAL_HOME          0x12u
#define XF_CMD_GIMBAL_STOP          0x13u
#define XF_CMD_GIMBAL_OTA_BEGIN     0x1Au
#define XF_CMD_GIMBAL_OTA_DATA      0x1Bu
#define XF_CMD_GIMBAL_OTA_END       0x1Cu
#define XF_CMD_GIMBAL_OTA_ABORT     0x1Du
#define XF_CMD_GIMBAL_QUERY_VERSION 0x1Eu

/* 云台 -> Jetson（CAN 0x400~0x47F） */
#define XF_CMD_GIMBAL_TELEMETRY     0x91u
#define XF_CMD_GIMBAL_EVENT         0x92u
#define XF_CMD_GIMBAL_ACK           0x93u
#define XF_CMD_GIMBAL_OTA_STATUS    0x9Au
#define XF_CMD_GIMBAL_VERSION_INFO  0x9Bu

/* ---------- 枚举 ---------- */
typedef enum {
    XF_STATE_BOOT = 0x00,
    XF_STATE_SAFE = 0x01,
    XF_STATE_READY = 0x02,
    XF_STATE_RUNNING = 0x03,
    XF_STATE_BRAKING = 0x04,
    XF_STATE_ESTOP_LATCHED = 0x05,
    XF_STATE_FAULT_LATCHED = 0x06
} xf_chassis_state_t;

typedef enum {
    XF_RES_OK = 0x00,
    XF_RES_REJECTED_RANGE = 0x01,
    XF_RES_REJECTED_STATE = 0x02,
    XF_RES_REJECTED_CONFIRM = 0x03,
    XF_RES_UNSUPPORTED = 0x04,
    XF_RES_BUSY = 0x05,
    XF_RES_FAILED = 0x06,
    /* 以下为内部 API 错误码，不编码到线上帧（不得写入 ACK/OTA_STATUS） */
    XF_RES_INVALID_ARG = 0x7F
} xf_result_t;

/* ACK.detail 通用细节码（CLEAR_ESTOP / ARM 等拒绝原因，v0.2 新增） */
#define XF_DETAIL_NONE                  0x0000u
#define XF_DETAIL_REMOTE_CLEAR_DISABLED 0x0001u
#define XF_DETAIL_PHYSICAL_ESTOP_ACTIVE 0x0002u
#define XF_DETAIL_FAULT_ACTIVE          0x0003u
#define XF_DETAIL_NOT_LATCHED           0x0004u
#define XF_DETAIL_NO_RECENT_HEARTBEAT   0x0005u
#define XF_DETAIL_OTA_BUSY              0x0006u

/* estop_state 触发源位（与遥测取值 0/1/2/3 一致；底盘与云台共用） */
#define XF_ESTOP_SRC_PHYSICAL           0x01u
#define XF_ESTOP_SRC_SOFTWARE           0x02u

/* fault_flags 位域（TELEMETRY_1） */
#define XF_FAULT_STALL         0x01u
#define XF_FAULT_OVERCURRENT   0x02u
#define XF_FAULT_LOW_BATTERY   0x04u
#define XF_FAULT_COMM_LOST     0x08u
#define XF_FAULT_INVALID_CMD   0x10u
#define XF_FAULT_SENSOR        0x20u
#define XF_FAULT_DRIVER        0x40u

/* aux_flags 位域（TELEMETRY_2） */
#define XF_AUX_LOW_BATTERY_WARN      0x0001u
#define XF_AUX_LOW_BATTERY_CRITICAL  0x0002u
#define XF_AUX_OBSTACLE_STOP         0x0004u
#define XF_AUX_OBSTACLE_SLOW         0x0008u
#define XF_AUX_GIMBAL_ESTOP          0x0010u
#define XF_AUX_MOTOR_OUTPUT_ENABLED  0x0020u

/* 底盘事件码（EVENT.event_code） */
#define XF_EVT_ESTOP_TRIGGERED       0x01u
#define XF_EVT_WATCHDOG_BRAKE        0x02u
#define XF_EVT_STALL_FAULT           0x03u
#define XF_EVT_OVERCURRENT_FAULT     0x04u
#define XF_EVT_LOW_BATTERY_WARN      0x05u
#define XF_EVT_LOW_BATTERY_CRITICAL  0x06u
#define XF_EVT_INVALID_CMD_REJECTED  0x07u
#define XF_EVT_ESTOP_CLEARED         0x08u
#define XF_EVT_CONFIG_APPLIED        0x09u
#define XF_EVT_SENSOR_FAULT          0x0Au
#define XF_EVT_OBSTACLE_STOP         0x0Bu
#define XF_EVT_DRIVER_FAULT          0x0Cu
#define XF_EVT_BRAKE_APPLIED         0x0Du
#define XF_EVT_ACTION_LIMIT_STOP     0x0Fu  /* v0.2 新增：单次动作 3s / 50cm 自动停 */
#define XF_EVT_OTA_RESULT            0x10u  /* v0.2 新增：OTA 结果（detail=OTA result code） */

/* 云台事件码（GIMBAL_EVENT.event_code） */
#define XF_GEVT_ESTOP                0x20u
#define XF_GEVT_BLOCKED              0x21u
#define XF_GEVT_LIMIT_REJECTED       0x22u
#define XF_GEVT_HOME_DONE            0x23u
#define XF_GEVT_COMM_TIMEOUT         0x24u
#define XF_GEVT_SERVO_FAULT          0x25u
#define XF_GEVT_HOMING_FAILED        0x26u
#define XF_GEVT_OTA_RESULT           0x27u  /* v0.2 新增 */
#define XF_GEVT_ESTOP_CLEARED        0x28u  /* v0.2 新增 */

/* 云台状态枚举 */
typedef enum {
    XF_GSTATE_BOOT = 0x00,
    XF_GSTATE_IDLE_HOLD = 0x01,
    XF_GSTATE_HOMING = 0x02,
    XF_GSTATE_MOVING = 0x03,
    XF_GSTATE_BLOCKED_LIMIT = 0x04,
    XF_GSTATE_ESTOP_LATCHED = 0x05,
    XF_GSTATE_FAULT_LATCHED = 0x06,
    XF_GSTATE_LOST_HOLD = 0x07
} xf_gimbal_state_t;

/* 云台 fault_flags */
#define XF_GFAULT_BLOCKED     0x01u
#define XF_GFAULT_LIMIT       0x02u
#define XF_GFAULT_SERVO       0x04u
#define XF_GFAULT_COMM_LOST   0x08u
#define XF_GFAULT_HOME_FAILED 0x10u

/* OTA 状态与结果码（OTA_STATUS / EVENT OTA_RESULT） */
typedef enum {
    XF_OTA_STATE_IDLE = 0,
    XF_OTA_STATE_RECEIVING = 1,
    XF_OTA_STATE_VERIFYING = 2,
    XF_OTA_STATE_READY_TO_APPLY = 3,
    XF_OTA_STATE_APPLYING = 4,
    XF_OTA_STATE_REBOOTING = 5,
    XF_OTA_STATE_DONE = 6,
    XF_OTA_STATE_FAILED = 7,
    XF_OTA_STATE_ROLLBACK = 8
} xf_ota_state_t;

typedef enum {
    XF_OTA_RES_OK = 0,
    XF_OTA_RES_ERR_SIZE = 1,
    XF_OTA_RES_ERR_CRC = 2,
    XF_OTA_RES_ERR_SIGNATURE = 3,
    XF_OTA_RES_ERR_FLASH = 4,
    XF_OTA_RES_ERR_TIMEOUT = 5,
    XF_OTA_RES_ERR_VERSION = 6,
    XF_OTA_RES_ERR_BUSY = 7,
    XF_OTA_RES_ERR_UNSUPPORTED = 8,
    XF_OTA_RES_ERR_ABORTED = 9,
    XF_OTA_RES_ERR_OFFSET = 10,
    XF_OTA_RES_ERR_STATE = 11,
    XF_OTA_RES_ROLLED_BACK = 12
} xf_ota_result_t;

#define XF_HW_NODE_CHASSIS_MCU  1u
#define XF_HW_NODE_GIMBAL_MCU   2u

/* ---------- 字节序辅助（小端） ---------- */
uint16_t xf_get_u16_le(const uint8_t *p);
int16_t xf_get_i16_le(const uint8_t *p);
uint32_t xf_get_u32_le(const uint8_t *p);
int32_t xf_get_i32_le(const uint8_t *p);
void xf_put_u16_le(uint8_t *p, uint16_t v);
void xf_put_i16_le(uint8_t *p, int16_t v);
void xf_put_u32_le(uint8_t *p, uint32_t v);
void xf_put_i32_le(uint8_t *p, int32_t v);

/*
 * uint16 哨兵转换（ACK.detail / CONFIG_APPLIED.arg 统一规则）：
 *   value ∈ [0, 65534] -> 原值；否则（含负值或 >= 65535）-> 0xFFFF（不截断）。
 * 完整 int32 值须通过 GET_CONFIG / CONFIG_VALUE 查询。
 */
uint16_t xf_u16_sentinel(int32_t value);

/* ---------- 帧结构 ---------- */
typedef struct {
    uint8_t ver;
    uint8_t cmd;
    uint8_t seq;
    uint8_t len;
    uint8_t payload[XF_UART_MAX_PAYLOAD];
} xf_frame_t;

typedef enum {
    XF_DEC_OK = 0,
    XF_DEC_INCOMPLETE,   /* 数据不足；*consumed 为可安全丢弃的前导垃圾字节数 */
    XF_DEC_BAD_VER,
    XF_DEC_BAD_LEN,
    XF_DEC_BAD_CRC,
    XF_DEC_BAD_ID,
    XF_DEC_BAD_ARG      /* 空指针等 API 参数错误（consumed=0） */
} xf_dec_status_t;

/* ---------- 命令表（UART CMD <-> CAN ID / 长度范围） ---------- */
bool xf_cmd_is_known(uint8_t cmd);
/* 读取 UART 长度范围（is_can=false，OTA_DATA 最长 64）或 CAN 长度范围（is_can=true，最长 8） */
bool xf_cmd_len_range(uint8_t cmd, bool is_can, uint8_t *min_len, uint8_t *max_len);
bool xf_cmd_to_can_id(uint8_t cmd, uint32_t *can_id);
bool xf_can_id_to_cmd(uint32_t can_id, uint8_t *cmd);

/* ---------- UART 帧编解码 ---------- */
/*
 * 编码：始终写入 XF_PROTO_VERSION（0x02），payload 为 f->payload[0..len)。
 * 校验：cmd 必须在命令表中，len 必须满足该命令 UART 长度范围（OTA_DATA 5..64，其余精确）；
 * out_cap 必须 >= 8 + f->len；成功时 *out_len = 8 + f->len；参数/命令/长度非法返回 false。
 */
bool xf_uart_encode(const xf_frame_t *f, uint8_t *out, size_t out_cap, size_t *out_len);

/*
 * 解码（支持前导垃圾清理与重同步）：
 *  - 在 buf 中查找 SOF(AA 55)，跳过前导垃圾（通过 *consumed 报告）；
 *  - 成功：*consumed = 前导垃圾 + 整帧字节数（8 + LEN），返回 XF_DEC_OK；
 *  - XF_DEC_INCOMPLETE：*consumed 为可安全丢弃的字节数（通常 0 或前导垃圾），需追加数据后重试；
 *  - XF_DEC_BAD_VER / XF_DEC_BAD_LEN / XF_DEC_BAD_CRC：*consumed = 1（只跳过 1 字节重新同步，
 *    不按不可信 LEN 整帧丢弃，避免假帧头吞掉紧随其后的 ESTOP 等关键帧）；
 *  - XF_DEC_BAD_ARG：空指针等 API 参数错误，*consumed = 0。
 * 调用方循环：consumed > 0 则丢弃并重试；consumed == 0 且 INCOMPLETE 则等待更多数据。
 */
xf_dec_status_t xf_uart_decode(const uint8_t *buf, size_t len, xf_frame_t *out, size_t *consumed);

/* ---------- CAN 帧编解码（经典 CAN 2.0A 标准帧） ---------- */
/* 编码：按 f->cmd 查 CAN ID；长度必须落在该命令 CAN 长度范围内（OTA_DATA 为 5..8）；
 * 成功时 data[0..7] 先清零再写入 DLC 字节（剩余字节恒为 0）。 */
bool xf_can_encode(const xf_frame_t *f, uint32_t *can_id_out, uint8_t *dlc_out, uint8_t data[8]);
/* 解码：未知 ID -> XF_DEC_BAD_ID；DLC 不匹配 -> XF_DEC_BAD_LEN；空指针 -> XF_DEC_BAD_ARG；
 * 成功时 ver=0x02、seq=0。 */
xf_dec_status_t xf_can_decode(uint32_t can_id, const uint8_t *data, uint8_t dlc, xf_frame_t *out);

/* ---------- 消息载荷结构（与 3.4 / 3.5 / 4.4 / 第 10 节一致） ---------- */
typedef struct {
    uint32_t jetson_uptime_ms;
} xf_heartbeat_req_t;

typedef struct {
    int16_t linear_mm_s;
    int16_t angular_ddeg_s;
    uint8_t flags;
    uint8_t reserved;
} xf_set_velocity_t;

typedef struct {
    uint8_t reason;
} xf_estop_t;

typedef struct {
    uint8_t confirm;
} xf_confirm_t;

typedef struct {
    uint8_t param_id;
    int32_t value;
} xf_set_config_t;

typedef struct {
    uint8_t param_id;
    uint8_t result;
    int32_t value;
} xf_config_value_t;

typedef struct {
    uint8_t seq;
    int16_t actual_linear_mm_s;
    int16_t actual_angular_ddeg_s;
    uint8_t state;
    uint8_t fault_flags;
    uint8_t estop_state;
} xf_telemetry1_t;

typedef struct {
    uint16_t current_left_ma;
    uint16_t current_right_ma;
    uint16_t battery_mv;
    uint16_t aux_flags;
} xf_telemetry2_t;

typedef struct {
    uint8_t event_code;
    uint8_t detail;
    uint16_t arg;
    uint32_t timestamp_ms;
} xf_event_t;

typedef struct {
    uint32_t mcu_uptime_ms;
    uint8_t state;
    uint8_t estop_state;
    uint16_t reserved;
} xf_heartbeat_telem_t;

typedef struct {
    uint8_t ack_cmd;
    uint8_t result;
    uint16_t detail;
} xf_ack_t;

/* 命令处理器的 ACK 输出：expect_ack=true 时调用方应按节点发送 xf_ack_t 帧 */
typedef struct {
    bool expect_ack;
    xf_ack_t ack;
} xf_ack_reply_t;

typedef struct {
    uint32_t image_size;
    uint32_t image_crc32;
} xf_ota_begin_t;

typedef struct {
    uint32_t fw_version_code;
} xf_ota_end_t;

typedef struct {
    uint8_t reason;
} xf_ota_abort_t;

typedef struct {
    uint8_t state;
    uint8_t progress_pct;
    uint8_t result;
    uint8_t reserved;
    uint32_t bytes_received;
} xf_ota_status_t;

typedef struct {
    uint8_t hw_node;
    uint8_t protocol_ver;
    uint8_t fw_major;
    uint8_t fw_minor;
    uint8_t fw_patch;
    uint8_t boot_slot;
    uint8_t reset_reason;
    uint8_t reserved;
} xf_version_info_t;

typedef struct {
    int16_t pan_ddeg;
    int16_t tilt_ddeg;
    uint16_t speed_ddeg_s;
    uint8_t flags;
} xf_gimbal_set_angle_t;

typedef struct {
    int16_t actual_pan_ddeg;
    int16_t actual_tilt_ddeg;
    uint8_t state;
    uint8_t fault_flags;
    uint8_t servo_temp_c;
    uint8_t reserved;
} xf_gimbal_telemetry_t;

/* ---------- 消息编解码（长度严格校验） ---------- */
bool xf_enc_heartbeat_req(const xf_heartbeat_req_t *m, uint8_t *out, size_t out_len);
bool xf_dec_heartbeat_req(const uint8_t *in, size_t len, xf_heartbeat_req_t *m);

bool xf_enc_set_velocity(const xf_set_velocity_t *m, uint8_t *out, size_t out_len);
bool xf_dec_set_velocity(const uint8_t *in, size_t len, xf_set_velocity_t *m);

bool xf_enc_estop(const xf_estop_t *m, uint8_t *out, size_t out_len);
bool xf_dec_estop(const uint8_t *in, size_t len, xf_estop_t *m);

bool xf_enc_confirm(const xf_confirm_t *m, uint8_t *out, size_t out_len);
bool xf_dec_confirm(const uint8_t *in, size_t len, xf_confirm_t *m);

bool xf_enc_set_config(const xf_set_config_t *m, uint8_t *out, size_t out_len);
bool xf_dec_set_config(const uint8_t *in, size_t len, xf_set_config_t *m);

bool xf_enc_config_value(const xf_config_value_t *m, uint8_t *out, size_t out_len);
bool xf_dec_config_value(const uint8_t *in, size_t len, xf_config_value_t *m);

bool xf_enc_telemetry1(const xf_telemetry1_t *m, uint8_t *out, size_t out_len);
bool xf_dec_telemetry1(const uint8_t *in, size_t len, xf_telemetry1_t *m);

bool xf_enc_telemetry2(const xf_telemetry2_t *m, uint8_t *out, size_t out_len);
bool xf_dec_telemetry2(const uint8_t *in, size_t len, xf_telemetry2_t *m);

bool xf_enc_event(const xf_event_t *m, uint8_t *out, size_t out_len);
bool xf_dec_event(const uint8_t *in, size_t len, xf_event_t *m);

bool xf_enc_heartbeat_telem(const xf_heartbeat_telem_t *m, uint8_t *out, size_t out_len);
bool xf_dec_heartbeat_telem(const uint8_t *in, size_t len, xf_heartbeat_telem_t *m);

bool xf_enc_ack(const xf_ack_t *m, uint8_t *out, size_t out_len);
bool xf_dec_ack(const uint8_t *in, size_t len, xf_ack_t *m);

bool xf_enc_ota_begin(const xf_ota_begin_t *m, uint8_t *out, size_t out_len);
bool xf_dec_ota_begin(const uint8_t *in, size_t len, xf_ota_begin_t *m);

/* OTA_DATA：offset(4, LE) + data(1..60)，UART LEN 5..64；CAN 仅 5..8（data 1..4） */
bool xf_enc_ota_data(uint32_t offset, const uint8_t *data, uint8_t data_len, uint8_t *out, size_t out_len);
bool xf_dec_ota_data(const uint8_t *in, size_t len, uint32_t *offset, const uint8_t **data, uint8_t *data_len);

bool xf_enc_ota_end(const xf_ota_end_t *m, uint8_t *out, size_t out_len);
bool xf_dec_ota_end(const uint8_t *in, size_t len, xf_ota_end_t *m);

bool xf_enc_ota_abort(const xf_ota_abort_t *m, uint8_t *out, size_t out_len);
bool xf_dec_ota_abort(const uint8_t *in, size_t len, xf_ota_abort_t *m);

bool xf_enc_ota_status(const xf_ota_status_t *m, uint8_t *out, size_t out_len);
bool xf_dec_ota_status(const uint8_t *in, size_t len, xf_ota_status_t *m);

bool xf_enc_version_info(const xf_version_info_t *m, uint8_t *out, size_t out_len);
bool xf_dec_version_info(const uint8_t *in, size_t len, xf_version_info_t *m);

bool xf_enc_gimbal_set_angle(const xf_gimbal_set_angle_t *m, uint8_t *out, size_t out_len);
bool xf_dec_gimbal_set_angle(const uint8_t *in, size_t len, xf_gimbal_set_angle_t *m);

bool xf_enc_gimbal_telemetry(const xf_gimbal_telemetry_t *m, uint8_t *out, size_t out_len);
bool xf_dec_gimbal_telemetry(const uint8_t *in, size_t len, xf_gimbal_telemetry_t *m);

#ifdef __cplusplus
}
#endif

#endif /* XF_PROTOCOL_H */
