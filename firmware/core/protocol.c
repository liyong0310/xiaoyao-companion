/*
 * 小药机器人固件 —— 平台无关 C 核心：协议编解码实现
 */
#include "protocol.h"
#include "crc16.h"

/* ---------- 字节序辅助 ---------- */
uint16_t xf_get_u16_le(const uint8_t *p)
{
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

int16_t xf_get_i16_le(const uint8_t *p)
{
    uint16_t u = xf_get_u16_le(p);
    /* 不依赖实现定义的 unsigned->signed 转换：按二进制补码显式组装 */
    if (u <= 0x7FFFu) {
        return (int16_t)u;
    }
    return (int16_t)(-(int32_t)(uint16_t)(~u) - 1);
}

uint32_t xf_get_u32_le(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

int32_t xf_get_i32_le(const uint8_t *p)
{
    uint32_t u = xf_get_u32_le(p);
    /* 不依赖实现定义的 unsigned->signed 转换：按二进制补码显式组装 */
    if (u <= 0x7FFFFFFFu) {
        return (int32_t)u;
    }
    return -(int32_t)(~u) - 1;
}

void xf_put_u16_le(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
}

void xf_put_i16_le(uint8_t *p, int16_t v)
{
    xf_put_u16_le(p, (uint16_t)v);
}

void xf_put_u32_le(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v & 0xFFu);
    p[1] = (uint8_t)((v >> 8) & 0xFFu);
    p[2] = (uint8_t)((v >> 16) & 0xFFu);
    p[3] = (uint8_t)((v >> 24) & 0xFFu);
}

void xf_put_i32_le(uint8_t *p, int32_t v)
{
    xf_put_u32_le(p, (uint32_t)v);
}

uint16_t xf_u16_sentinel(int32_t value)
{
    if (value >= 0 && value <= 65534) {
        return (uint16_t)value;
    }
    return 0xFFFFu;
}

static void xf_copy(uint8_t *dst, const uint8_t *src, size_t n)
{
    size_t i;
    for (i = 0; i < n; ++i) {
        dst[i] = src[i];
    }
}

/* ---------- 命令表 ---------- */
typedef struct {
    uint8_t cmd;
    uint32_t can_id;
    uint8_t min_len; /* CAN 长度下限（UART 同值；OTA_DATA 的 UART 上限另计 64） */
    uint8_t max_len;
} xf_cmd_entry_t;

static const xf_cmd_entry_t k_cmd_table[] = {
    /* 底盘 Jetson -> MCU */
    { XF_CMD_HEARTBEAT,            0x100u, 4u, 4u },
    { XF_CMD_SET_VELOCITY,         0x101u, 6u, 6u },
    { XF_CMD_BRAKE,                0x102u, 0u, 0u },
    { XF_CMD_ESTOP,                0x103u, 1u, 1u },
    { XF_CMD_CLEAR_ESTOP,          0x104u, 1u, 1u },
    { XF_CMD_QUERY_STATUS,         0x105u, 0u, 0u },
    { XF_CMD_SET_CONFIG,           0x106u, 5u, 5u },
    { XF_CMD_ARM,                  0x107u, 1u, 1u },
    { XF_CMD_GET_CONFIG,           0x108u, 1u, 1u },
    { XF_CMD_OTA_BEGIN,            0x110u, 8u, 8u },
    { XF_CMD_OTA_DATA,             0x111u, 5u, 8u },
    { XF_CMD_OTA_END,              0x112u, 4u, 4u },
    { XF_CMD_OTA_ABORT,            0x113u, 1u, 1u },
    { XF_CMD_QUERY_VERSION,        0x114u, 0u, 0u },
    /* 底盘 MCU -> Jetson */
    { XF_CMD_TELEMETRY_1,          0x200u, 8u, 8u },
    { XF_CMD_TELEMETRY_2,          0x201u, 8u, 8u },
    { XF_CMD_EVENT,                0x202u, 8u, 8u },
    { XF_CMD_HEARTBEAT_TELEM,      0x203u, 8u, 8u },
    { XF_CMD_ACK,                  0x204u, 4u, 4u },
    { XF_CMD_CONFIG_VALUE,         0x205u, 6u, 6u },
    { XF_CMD_OTA_STATUS,           0x210u, 8u, 8u },
    { XF_CMD_VERSION_INFO,         0x211u, 8u, 8u },
    /* 云台 Jetson -> MCU */
    { XF_CMD_GIMBAL_SET_ANGLE,     0x300u, 7u, 7u },
    { XF_CMD_GIMBAL_HOME,          0x301u, 0u, 0u },
    { XF_CMD_GIMBAL_STOP,          0x302u, 0u, 0u },
    { XF_CMD_GIMBAL_OTA_BEGIN,     0x310u, 8u, 8u },
    { XF_CMD_GIMBAL_OTA_DATA,      0x311u, 5u, 8u },
    { XF_CMD_GIMBAL_OTA_END,       0x312u, 4u, 4u },
    { XF_CMD_GIMBAL_OTA_ABORT,     0x313u, 1u, 1u },
    { XF_CMD_GIMBAL_QUERY_VERSION, 0x314u, 0u, 0u },
    /* 云台 -> Jetson */
    { XF_CMD_GIMBAL_TELEMETRY,     0x400u, 8u, 8u },
    { XF_CMD_GIMBAL_EVENT,         0x401u, 8u, 8u },
    { XF_CMD_GIMBAL_ACK,           0x402u, 4u, 4u },
    { XF_CMD_GIMBAL_OTA_STATUS,    0x410u, 8u, 8u },
    { XF_CMD_GIMBAL_VERSION_INFO,  0x411u, 8u, 8u }
};

#define XF_CMD_TABLE_COUNT (sizeof(k_cmd_table) / sizeof(k_cmd_table[0]))

static const xf_cmd_entry_t *xf_cmd_find(uint8_t cmd)
{
    size_t i;
    for (i = 0; i < XF_CMD_TABLE_COUNT; ++i) {
        if (k_cmd_table[i].cmd == cmd) {
            return &k_cmd_table[i];
        }
    }
    return 0;
}

static const xf_cmd_entry_t *xf_can_id_find(uint32_t can_id)
{
    size_t i;
    for (i = 0; i < XF_CMD_TABLE_COUNT; ++i) {
        if (k_cmd_table[i].can_id == can_id) {
            return &k_cmd_table[i];
        }
    }
    return 0;
}

bool xf_cmd_is_known(uint8_t cmd)
{
    return xf_cmd_find(cmd) != 0;
}

bool xf_cmd_len_range(uint8_t cmd, bool is_can, uint8_t *min_len, uint8_t *max_len)
{
    const xf_cmd_entry_t *e = xf_cmd_find(cmd);
    if (e == 0) {
        return false;
    }
    if (min_len != 0) {
        *min_len = e->min_len;
    }
    if (max_len != 0) {
        uint8_t hi = e->max_len;
        if (!is_can && (cmd == XF_CMD_OTA_DATA || cmd == XF_CMD_GIMBAL_OTA_DATA)) {
            hi = (uint8_t)XF_UART_MAX_PAYLOAD;
        }
        *max_len = hi;
    }
    return true;
}

bool xf_cmd_to_can_id(uint8_t cmd, uint32_t *can_id)
{
    const xf_cmd_entry_t *e = xf_cmd_find(cmd);
    if (e == 0) {
        return false;
    }
    if (can_id != 0) {
        *can_id = e->can_id;
    }
    return true;
}

bool xf_can_id_to_cmd(uint32_t can_id, uint8_t *cmd)
{
    const xf_cmd_entry_t *e = xf_can_id_find(can_id);
    if (e == 0) {
        return false;
    }
    if (cmd != 0) {
        *cmd = e->cmd;
    }
    return true;
}

/* ---------- UART 帧 ---------- */
bool xf_uart_encode(const xf_frame_t *f, uint8_t *out, size_t out_cap, size_t *out_len)
{
    size_t total;
    uint16_t crc;

    if (f == 0 || out == 0 || out_len == 0) {
        return false;
    }
    if (f->len > XF_UART_MAX_PAYLOAD) {
        return false;
    }
    {
        uint8_t min_len = 0;
        uint8_t max_len = 0;
        if (!xf_cmd_len_range(f->cmd, false, &min_len, &max_len)) {
            return false;
        }
        if (f->len < min_len || f->len > max_len) {
            return false;
        }
    }
    total = (size_t)XF_UART_OVERHEAD + (size_t)f->len;
    if (out_cap < total) {
        return false;
    }
    out[0] = XF_UART_SOF0;
    out[1] = XF_UART_SOF1;
    out[2] = XF_PROTO_VERSION;
    out[3] = f->cmd;
    out[4] = f->seq;
    out[5] = f->len;
    xf_copy(&out[6], f->payload, f->len);
    /* CRC 覆盖 VER..PAYLOAD，高字节在前 */
    crc = xf_crc16_ccitt_false(&out[2], (size_t)4 + (size_t)f->len);
    out[6 + f->len] = (uint8_t)((crc >> 8) & 0xFFu);
    out[7 + f->len] = (uint8_t)(crc & 0xFFu);
    *out_len = total;
    return true;
}

xf_dec_status_t xf_uart_decode(const uint8_t *buf, size_t len, xf_frame_t *out, size_t *consumed)
{
    size_t sof = 0;
    bool found = false;
    size_t i;
    uint8_t ver;
    uint8_t cmd;
    uint8_t seq;
    uint8_t plen;
    size_t total;
    uint16_t crc_calc;
    uint16_t crc_wire;

    if (consumed != 0) {
        *consumed = 0;
    }
    if (buf == 0 || out == 0 || consumed == 0) {
        return XF_DEC_BAD_ARG;
    }
    if (len == 0) {
        return XF_DEC_INCOMPLETE;
    }

    for (i = 0; i + 1 < len; ++i) {
        if (buf[i] == XF_UART_SOF0 && buf[i + 1] == XF_UART_SOF1) {
            sof = i;
            found = true;
            break;
        }
    }
    if (!found) {
        /* 若末尾是 0xAA，保留它以便与下一次的 0x55 拼成 SOF */
        *consumed = (buf[len - 1] == XF_UART_SOF0) ? (len - 1) : len;
        return XF_DEC_INCOMPLETE;
    }
    if (sof > 0) {
        /* 先丢弃前导垃圾，再由调用方用剩余数据重试 */
        *consumed = sof;
        return XF_DEC_INCOMPLETE;
    }
    if (len < XF_UART_HEADER_LEN) {
        return XF_DEC_INCOMPLETE;
    }

    ver = buf[2];
    cmd = buf[3];
    seq = buf[4];
    plen = buf[5];

    if (ver != XF_PROTO_VERSION) {
        *consumed = 1;
        return XF_DEC_BAD_VER;
    }
    if (plen > XF_UART_MAX_PAYLOAD) {
        *consumed = 1;
        return XF_DEC_BAD_LEN;
    }
    /* L-R2：已知命令的 LEN 与命令表不符时立即以 BAD_LEN 拒绝（只跳 1 字节重同步），
     * 不等待不可信 LEN 声明的长载荷，避免滞留/吞掉后续真实帧；未知命令走 CRC 后由上层 UNSUPPORTED */
    if (xf_cmd_is_known(cmd)) {
        uint8_t min_len = 0;
        uint8_t max_len = 0;
        if (xf_cmd_len_range(cmd, false, &min_len, &max_len) &&
            (plen < min_len || plen > max_len)) {
            *consumed = 1;
            return XF_DEC_BAD_LEN;
        }
    }
    total = (size_t)XF_UART_OVERHEAD + (size_t)plen;
    if (len < total) {
        return XF_DEC_INCOMPLETE;
    }

    crc_calc = xf_crc16_ccitt_false(&buf[2], (size_t)4 + (size_t)plen);
    crc_wire = (uint16_t)(((uint16_t)buf[6 + plen] << 8) | (uint16_t)buf[7 + plen]);
    if (crc_calc != crc_wire) {
        /* 不可信 LEN 可能来自假帧头：只跳过 1 字节重新同步，避免吞掉后续真实帧（如 ESTOP） */
        *consumed = 1;
        return XF_DEC_BAD_CRC;
    }

    out->ver = ver;
    out->cmd = cmd;
    out->seq = seq;
    out->len = plen;
    xf_copy(out->payload, &buf[6], plen);
    *consumed = total;
    return XF_DEC_OK;
}

/* ---------- CAN 帧 ---------- */
bool xf_can_encode(const xf_frame_t *f, uint32_t *can_id_out, uint8_t *dlc_out, uint8_t data[8])
{
    const xf_cmd_entry_t *e;
    uint8_t i;

    if (f == 0 || can_id_out == 0 || dlc_out == 0 || data == 0) {
        return false;
    }
    e = xf_cmd_find(f->cmd);
    if (e == 0) {
        return false;
    }
    if (f->len < e->min_len || f->len > e->max_len || f->len > XF_CAN_MAX_PAYLOAD) {
        return false;
    }
    /* 剩余字节清零，避免栈上残留数据进入 CAN 数据场 */
    for (i = 0; i < XF_CAN_MAX_PAYLOAD; ++i) {
        data[i] = 0;
    }
    *can_id_out = e->can_id;
    *dlc_out = f->len;
    for (i = 0; i < f->len; ++i) {
        data[i] = f->payload[i];
    }
    return true;
}

xf_dec_status_t xf_can_decode(uint32_t can_id, const uint8_t *data, uint8_t dlc, xf_frame_t *out)
{
    const xf_cmd_entry_t *e;
    uint8_t i;

    if (out == 0 || (dlc > 0 && data == 0)) {
        return XF_DEC_BAD_ARG;
    }
    e = xf_can_id_find(can_id);
    if (e == 0) {
        return XF_DEC_BAD_ID;
    }
    if (dlc < e->min_len || dlc > e->max_len || dlc > XF_CAN_MAX_PAYLOAD) {
        return XF_DEC_BAD_LEN;
    }
    out->ver = XF_PROTO_VERSION;
    out->cmd = e->cmd;
    out->seq = 0;
    out->len = dlc;
    for (i = 0; i < dlc; ++i) {
        out->payload[i] = data[i];
    }
    return XF_DEC_OK;
}

/* ---------- 消息载荷编解码 ---------- */
bool xf_enc_heartbeat_req(const xf_heartbeat_req_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 4u) {
        return false;
    }
    xf_put_u32_le(out, m->jetson_uptime_ms);
    return true;
}

bool xf_dec_heartbeat_req(const uint8_t *in, size_t len, xf_heartbeat_req_t *m)
{
    if (in == 0 || m == 0 || len != 4u) {
        return false;
    }
    m->jetson_uptime_ms = xf_get_u32_le(in);
    return true;
}

bool xf_enc_set_velocity(const xf_set_velocity_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 6u) {
        return false;
    }
    xf_put_i16_le(&out[0], m->linear_mm_s);
    xf_put_i16_le(&out[2], m->angular_ddeg_s);
    out[4] = m->flags;
    out[5] = m->reserved;
    return true;
}

bool xf_dec_set_velocity(const uint8_t *in, size_t len, xf_set_velocity_t *m)
{
    if (in == 0 || m == 0 || len != 6u) {
        return false;
    }
    m->linear_mm_s = xf_get_i16_le(&in[0]);
    m->angular_ddeg_s = xf_get_i16_le(&in[2]);
    m->flags = in[4];
    m->reserved = in[5];
    return true;
}

bool xf_enc_estop(const xf_estop_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 1u) {
        return false;
    }
    out[0] = m->reason;
    return true;
}

bool xf_dec_estop(const uint8_t *in, size_t len, xf_estop_t *m)
{
    if (in == 0 || m == 0 || len != 1u) {
        return false;
    }
    m->reason = in[0];
    return true;
}

bool xf_enc_confirm(const xf_confirm_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 1u) {
        return false;
    }
    out[0] = m->confirm;
    return true;
}

bool xf_dec_confirm(const uint8_t *in, size_t len, xf_confirm_t *m)
{
    if (in == 0 || m == 0 || len != 1u) {
        return false;
    }
    m->confirm = in[0];
    return true;
}

bool xf_enc_set_config(const xf_set_config_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 5u) {
        return false;
    }
    out[0] = m->param_id;
    xf_put_i32_le(&out[1], m->value);
    return true;
}

bool xf_dec_set_config(const uint8_t *in, size_t len, xf_set_config_t *m)
{
    if (in == 0 || m == 0 || len != 5u) {
        return false;
    }
    m->param_id = in[0];
    m->value = xf_get_i32_le(&in[1]);
    return true;
}

bool xf_enc_config_value(const xf_config_value_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 6u) {
        return false;
    }
    out[0] = m->param_id;
    out[1] = m->result;
    xf_put_i32_le(&out[2], m->value);
    return true;
}

bool xf_dec_config_value(const uint8_t *in, size_t len, xf_config_value_t *m)
{
    if (in == 0 || m == 0 || len != 6u) {
        return false;
    }
    m->param_id = in[0];
    m->result = in[1];
    m->value = xf_get_i32_le(&in[2]);
    return true;
}

bool xf_enc_telemetry1(const xf_telemetry1_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 8u) {
        return false;
    }
    out[0] = m->seq;
    xf_put_i16_le(&out[1], m->actual_linear_mm_s);
    xf_put_i16_le(&out[3], m->actual_angular_ddeg_s);
    out[5] = m->state;
    out[6] = m->fault_flags;
    out[7] = m->estop_state;
    return true;
}

bool xf_dec_telemetry1(const uint8_t *in, size_t len, xf_telemetry1_t *m)
{
    if (in == 0 || m == 0 || len != 8u) {
        return false;
    }
    m->seq = in[0];
    m->actual_linear_mm_s = xf_get_i16_le(&in[1]);
    m->actual_angular_ddeg_s = xf_get_i16_le(&in[3]);
    m->state = in[5];
    m->fault_flags = in[6];
    m->estop_state = in[7];
    return true;
}

bool xf_enc_telemetry2(const xf_telemetry2_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 8u) {
        return false;
    }
    xf_put_u16_le(&out[0], m->current_left_ma);
    xf_put_u16_le(&out[2], m->current_right_ma);
    xf_put_u16_le(&out[4], m->battery_mv);
    xf_put_u16_le(&out[6], m->aux_flags);
    return true;
}

bool xf_dec_telemetry2(const uint8_t *in, size_t len, xf_telemetry2_t *m)
{
    if (in == 0 || m == 0 || len != 8u) {
        return false;
    }
    m->current_left_ma = xf_get_u16_le(&in[0]);
    m->current_right_ma = xf_get_u16_le(&in[2]);
    m->battery_mv = xf_get_u16_le(&in[4]);
    m->aux_flags = xf_get_u16_le(&in[6]);
    return true;
}

bool xf_enc_event(const xf_event_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 8u) {
        return false;
    }
    out[0] = m->event_code;
    out[1] = m->detail;
    xf_put_u16_le(&out[2], m->arg);
    xf_put_u32_le(&out[4], m->timestamp_ms);
    return true;
}

bool xf_dec_event(const uint8_t *in, size_t len, xf_event_t *m)
{
    if (in == 0 || m == 0 || len != 8u) {
        return false;
    }
    m->event_code = in[0];
    m->detail = in[1];
    m->arg = xf_get_u16_le(&in[2]);
    m->timestamp_ms = xf_get_u32_le(&in[4]);
    return true;
}

bool xf_enc_heartbeat_telem(const xf_heartbeat_telem_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 8u) {
        return false;
    }
    xf_put_u32_le(&out[0], m->mcu_uptime_ms);
    out[4] = m->state;
    out[5] = m->estop_state;
    xf_put_u16_le(&out[6], m->reserved);
    return true;
}

bool xf_dec_heartbeat_telem(const uint8_t *in, size_t len, xf_heartbeat_telem_t *m)
{
    if (in == 0 || m == 0 || len != 8u) {
        return false;
    }
    m->mcu_uptime_ms = xf_get_u32_le(&in[0]);
    m->state = in[4];
    m->estop_state = in[5];
    m->reserved = xf_get_u16_le(&in[6]);
    return true;
}

bool xf_enc_ack(const xf_ack_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 4u) {
        return false;
    }
    out[0] = m->ack_cmd;
    out[1] = m->result;
    xf_put_u16_le(&out[2], m->detail);
    return true;
}

bool xf_dec_ack(const uint8_t *in, size_t len, xf_ack_t *m)
{
    if (in == 0 || m == 0 || len != 4u) {
        return false;
    }
    m->ack_cmd = in[0];
    m->result = in[1];
    m->detail = xf_get_u16_le(&in[2]);
    return true;
}

bool xf_enc_ota_begin(const xf_ota_begin_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 8u) {
        return false;
    }
    xf_put_u32_le(&out[0], m->image_size);
    xf_put_u32_le(&out[4], m->image_crc32);
    return true;
}

bool xf_dec_ota_begin(const uint8_t *in, size_t len, xf_ota_begin_t *m)
{
    if (in == 0 || m == 0 || len != 8u) {
        return false;
    }
    m->image_size = xf_get_u32_le(&in[0]);
    m->image_crc32 = xf_get_u32_le(&in[4]);
    return true;
}

bool xf_enc_ota_data(uint32_t offset, const uint8_t *data, uint8_t data_len, uint8_t *out, size_t out_len)
{
    if (out == 0 || data == 0) {
        return false;
    }
    if (data_len < 1u || data_len > (uint8_t)(XF_UART_MAX_PAYLOAD - 4u)) {
        return false;
    }
    if (out_len != (size_t)4 + (size_t)data_len) {
        return false;
    }
    xf_put_u32_le(&out[0], offset);
    xf_copy(&out[4], data, data_len);
    return true;
}

bool xf_dec_ota_data(const uint8_t *in, size_t len, uint32_t *offset, const uint8_t **data, uint8_t *data_len)
{
    if (in == 0 || offset == 0 || data == 0 || data_len == 0) {
        return false;
    }
    if (len < 5u || len > XF_UART_MAX_PAYLOAD) {
        return false;
    }
    *offset = xf_get_u32_le(&in[0]);
    *data = &in[4];
    *data_len = (uint8_t)(len - 4u);
    return true;
}

bool xf_enc_ota_end(const xf_ota_end_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 4u) {
        return false;
    }
    xf_put_u32_le(&out[0], m->fw_version_code);
    return true;
}

bool xf_dec_ota_end(const uint8_t *in, size_t len, xf_ota_end_t *m)
{
    if (in == 0 || m == 0 || len != 4u) {
        return false;
    }
    m->fw_version_code = xf_get_u32_le(&in[0]);
    return true;
}

bool xf_enc_ota_abort(const xf_ota_abort_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 1u) {
        return false;
    }
    out[0] = m->reason;
    return true;
}

bool xf_dec_ota_abort(const uint8_t *in, size_t len, xf_ota_abort_t *m)
{
    if (in == 0 || m == 0 || len != 1u) {
        return false;
    }
    m->reason = in[0];
    return true;
}

bool xf_enc_ota_status(const xf_ota_status_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 8u) {
        return false;
    }
    out[0] = m->state;
    out[1] = m->progress_pct;
    out[2] = m->result;
    out[3] = m->reserved;
    xf_put_u32_le(&out[4], m->bytes_received);
    return true;
}

bool xf_dec_ota_status(const uint8_t *in, size_t len, xf_ota_status_t *m)
{
    if (in == 0 || m == 0 || len != 8u) {
        return false;
    }
    m->state = in[0];
    m->progress_pct = in[1];
    m->result = in[2];
    m->reserved = in[3];
    m->bytes_received = xf_get_u32_le(&in[4]);
    return true;
}

bool xf_enc_version_info(const xf_version_info_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 8u) {
        return false;
    }
    out[0] = m->hw_node;
    out[1] = m->protocol_ver;
    out[2] = m->fw_major;
    out[3] = m->fw_minor;
    out[4] = m->fw_patch;
    out[5] = m->boot_slot;
    out[6] = m->reset_reason;
    out[7] = m->reserved;
    return true;
}

bool xf_dec_version_info(const uint8_t *in, size_t len, xf_version_info_t *m)
{
    uint8_t i;
    uint8_t *fields[8];
    if (in == 0 || m == 0 || len != 8u) {
        return false;
    }
    fields[0] = &m->hw_node;
    fields[1] = &m->protocol_ver;
    fields[2] = &m->fw_major;
    fields[3] = &m->fw_minor;
    fields[4] = &m->fw_patch;
    fields[5] = &m->boot_slot;
    fields[6] = &m->reset_reason;
    fields[7] = &m->reserved;
    for (i = 0; i < 8u; ++i) {
        *fields[i] = in[i];
    }
    return true;
}

bool xf_enc_gimbal_set_angle(const xf_gimbal_set_angle_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 7u) {
        return false;
    }
    xf_put_i16_le(&out[0], m->pan_ddeg);
    xf_put_i16_le(&out[2], m->tilt_ddeg);
    xf_put_u16_le(&out[4], m->speed_ddeg_s);
    out[6] = m->flags;
    return true;
}

bool xf_dec_gimbal_set_angle(const uint8_t *in, size_t len, xf_gimbal_set_angle_t *m)
{
    if (in == 0 || m == 0 || len != 7u) {
        return false;
    }
    m->pan_ddeg = xf_get_i16_le(&in[0]);
    m->tilt_ddeg = xf_get_i16_le(&in[2]);
    m->speed_ddeg_s = xf_get_u16_le(&in[4]);
    m->flags = in[6];
    return true;
}

bool xf_enc_gimbal_telemetry(const xf_gimbal_telemetry_t *m, uint8_t *out, size_t out_len)
{
    if (m == 0 || out == 0 || out_len != 8u) {
        return false;
    }
    xf_put_i16_le(&out[0], m->actual_pan_ddeg);
    xf_put_i16_le(&out[2], m->actual_tilt_ddeg);
    out[4] = m->state;
    out[5] = m->fault_flags;
    out[6] = m->servo_temp_c;
    out[7] = m->reserved;
    return true;
}

bool xf_dec_gimbal_telemetry(const uint8_t *in, size_t len, xf_gimbal_telemetry_t *m)
{
    if (in == 0 || m == 0 || len != 8u) {
        return false;
    }
    m->actual_pan_ddeg = xf_get_i16_le(&in[0]);
    m->actual_tilt_ddeg = xf_get_i16_le(&in[2]);
    m->state = in[4];
    m->fault_flags = in[5];
    m->servo_temp_c = in[6];
    m->reserved = in[7];
    return true;
}
