/*
 * 小药固件 —— 宿主机单元测试：CRC、UART/CAN 帧编解码、消息载荷、示例帧向量
 * 示例帧与 firmware/docs/interfaces.md v0.2 第 3.7 / 4.7 / 10 节保持一致。
 */
#include "test_framework.h"
#include "protocol.h"
#include "crc16.h"

static int hex_val(char c)
{
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if (c >= 'A' && c <= 'F') {
        return c - 'A' + 10;
    }
    if (c >= 'a' && c <= 'f') {
        return c - 'a' + 10;
    }
    return -1;
}

/* 解析以空格分隔的十六进制串，返回字节数；-1 表示格式错误 */
static int parse_hex(const char *hex, uint8_t *out, int cap)
{
    int n = 0;
    int hi = -1;
    while (*hex != '\0') {
        int v = hex_val(*hex);
        if (v >= 0) {
            if (hi < 0) {
                hi = v;
            } else {
                if (n >= cap) {
                    return -1;
                }
                out[n++] = (uint8_t)((hi << 4) | v);
                hi = -1;
            }
        } else if (*hex != ' ') {
            return -2;
        }
        hex++;
    }
    return (hi >= 0) ? -3 : n;
}

typedef struct {
    const char *name;
    uint8_t cmd;
    uint8_t seq;
    const char *payload_hex;
    const char *frame_hex;
} uart_vector_t;

static const uart_vector_t k_uart_vectors[] = {
    { "HEARTBEAT", 0x01, 0x29, "40 E2 01 00", "AA 55 02 01 29 04 40 E2 01 00 61 E9" },
    { "SET_VELOCITY", 0x02, 0x2A, "C8 00 00 00 00 00", "AA 55 02 02 2A 06 C8 00 00 00 00 00 01 97" },
    { "BRAKE", 0x03, 0x2B, "", "AA 55 02 03 2B 00 EA E4" },
    { "ESTOP", 0x04, 0x2C, "00", "AA 55 02 04 2C 01 00 5F E8" },
    { "CLEAR_ESTOP", 0x05, 0x2D, "A5", "AA 55 02 05 2D 01 A5 FB 23" },
    { "ARM", 0x08, 0x2E, "A5", "AA 55 02 08 2E 01 A5 9B F5" },
    { "QUERY_STATUS", 0x06, 0x2F, "", "AA 55 02 06 2F 00 CD D0" },
    { "SET_CONFIG", 0x07, 0x30, "01 C8 00 00 00", "AA 55 02 07 30 05 01 C8 00 00 00 9F B7" },
    { "GET_CONFIG", 0x09, 0x31, "01", "AA 55 02 09 31 01 01 77 7D" },
    { "QUERY_VERSION", 0x0E, 0x32, "", "AA 55 02 0E 32 00 11 5E" },
    { "OTA_BEGIN", 0x0A, 0x33, "00 00 04 00 78 56 34 12", "AA 55 02 0A 33 08 00 00 04 00 78 56 34 12 63 DE" },
    { "OTA_DATA", 0x0B, 0x34, "00 00 00 00 DE AD BE EF", "AA 55 02 0B 34 08 00 00 00 00 DE AD BE EF B5 61" },
    { "OTA_END", 0x0C, 0x35, "00 00 02 00", "AA 55 02 0C 35 04 00 00 02 00 6F 1A" },
    { "OTA_ABORT", 0x0D, 0x36, "00", "AA 55 02 0D 36 01 00 28 3D" },
    { "TELEMETRY_1", 0x81, 0x01, "01 C8 00 00 00 03 00 00", "AA 55 02 81 01 08 01 C8 00 00 00 03 00 00 6E 71" },
    { "TELEMETRY_2", 0x82, 0x02, "C2 01 CC 01 E0 2E 00 00", "AA 55 02 82 02 08 C2 01 CC 01 E0 2E 00 00 66 46" },
    { "EVENT_STALL", 0x83, 0x03, "03 01 34 12 40 42 0F 00", "AA 55 02 83 03 08 03 01 34 12 40 42 0F 00 FF FC" },
    { "EVENT_ACTION_LIMIT", 0x83, 0x09, "0F 01 B8 0B 88 13 00 00", "AA 55 02 83 09 08 0F 01 B8 0B 88 13 00 00 46 C8" },
    { "HEARTBEAT_TELEM", 0x84, 0x04, "40 E2 01 00 01 00 00 00", "AA 55 02 84 04 08 40 E2 01 00 01 00 00 00 63 F0" },
    { "ACK", 0x85, 0x05, "08 00 00 00", "AA 55 02 85 05 04 08 00 00 00 23 02" },
    { "CONFIG_VALUE", 0x86, 0x06, "01 00 C8 00 00 00", "AA 55 02 86 06 06 01 00 C8 00 00 00 88 A0" },
    { "OTA_STATUS", 0x8A, 0x07, "01 19 00 00 00 00 01 00", "AA 55 02 8A 07 08 01 19 00 00 00 00 01 00 54 D4" },
    { "VERSION_INFO", 0x8B, 0x08, "01 02 00 02 00 FF 00 00", "AA 55 02 8B 08 08 01 02 00 02 00 FF 00 00 1E A9" },
    { "GIMBAL_SET_ANGLE", 0x11, 0x40, "64 00 C8 00 58 02 00", "AA 55 02 11 40 07 64 00 C8 00 58 02 00 C5 EA" },
    { "GIMBAL_HOME", 0x12, 0x41, "", "AA 55 02 12 41 00 7A 56" },
    { "GIMBAL_STOP", 0x13, 0x42, "", "AA 55 02 13 42 00 18 35" },
    { "GIMBAL_TELEMETRY", 0x91, 0x04, "64 00 C8 00 03 00 1E 00", "AA 55 02 91 04 08 64 00 C8 00 03 00 1E 00 88 00" },
    { "GIMBAL_ACK_HOME", 0x93, 0x42, "12 00 00 00", "AA 55 02 93 42 04 12 00 00 00 64 01" },
    { "GIMBAL_ACK_ESTOP", 0x93, 0x43, "04 00 00 00", "AA 55 02 93 43 04 04 00 00 00 1D 9F" },
    { "GIMBAL_VERSION_INFO", 0x9B, 0x44, "02 02 00 02 00 FF 00 00", "AA 55 02 9B 44 08 02 02 00 02 00 FF 00 00 16 85" },
    { "GIMBAL_OTA_STATUS", 0x9A, 0x45, "01 19 00 00 00 00 01 00", "AA 55 02 9A 45 08 01 19 00 00 00 00 01 00 AD 79" },
    { "GIMBAL_OTA_BEGIN", 0x1A, 0x46, "00 00 04 00 78 56 34 12", "AA 55 02 1A 46 08 00 00 04 00 78 56 34 12 2B 12" },
    { "GIMBAL_OTA_DATA", 0x1B, 0x47, "00 00 00 00 5A A5 00 FF", "AA 55 02 1B 47 08 00 00 00 00 5A A5 00 FF 1F 49" },
    { "GIMBAL_OTA_END", 0x1C, 0x48, "00 00 02 00", "AA 55 02 1C 48 04 00 00 02 00 53 BE" },
    { "GIMBAL_OTA_ABORT", 0x1D, 0x49, "00", "AA 55 02 1D 49 01 00 C7 A3" },
    { "GIMBAL_QUERY_VERSION", 0x1E, 0x4A, "", "AA 55 02 1E 4A 00 D3 CD" }
};

#define UART_VECTOR_COUNT ((int)(sizeof(k_uart_vectors) / sizeof(k_uart_vectors[0])))
/* 编译期断言（不计入运行时断言数）：契约至少 36 条 UART 示例向量，含 12 条以上短帧 */
typedef char xf_uart_vector_count_check[(UART_VECTOR_COUNT >= 36) ? 1 : -1];

void test_crc_and_uart_frames(void)
{
    static const uint8_t check[] = { '1', '2', '3', '4', '5', '6', '7', '8', '9' };
    int i;

    /* CRC 标准校验向量 */
    XF_CHECK(xf_crc16_ccitt_false(check, sizeof(check)) == 0x29B1u);
    XF_CHECK(xf_crc32(check, sizeof(check)) == 0xCBF43926u);
    /* 分块更新与一次性计算一致 */
    {
        uint32_t state = xf_crc32_init();
        state = xf_crc32_update(state, check, 4);
        state = xf_crc32_update(state, check + 4, 5);
        XF_CHECK(xf_crc32_final(state) == 0xCBF43926u);
    }
    /* CRC-16 空输入 = init */
    XF_CHECK(xf_crc16_ccitt_false(check, 0) == 0xFFFFu);

    /* 所有 UART 示例帧：编码逐字节匹配 + 解码往返 */
    for (i = 0; i < UART_VECTOR_COUNT; ++i) {
        const uart_vector_t *v = &k_uart_vectors[i];
        uint8_t payload[64];
        uint8_t expected[96];
        uint8_t encoded[96];
        int plen;
        int elen;
        size_t out_len = 0;
        size_t consumed = 0;
        xf_frame_t f;
        xf_frame_t d;
        xf_dec_status_t st;
        int j;
        int same;

        plen = parse_hex(v->payload_hex, payload, (int)sizeof(payload));
        elen = parse_hex(v->frame_hex, expected, (int)sizeof(expected));
        XF_CHECK(plen >= 0);
        XF_CHECK(elen > 0);

        f.ver = XF_PROTO_VERSION;
        f.cmd = v->cmd;
        f.seq = v->seq;
        f.len = (uint8_t)plen;
        for (j = 0; j < 64; ++j) {
            f.payload[j] = 0;
        }
        for (j = 0; j < plen; ++j) {
            f.payload[j] = payload[j];
        }
        XF_CHECK(xf_uart_encode(&f, encoded, sizeof(encoded), &out_len));
        XF_CHECK((int)out_len == elen);
        same = ((int)out_len == elen);
        for (j = 0; same && j < elen; ++j) {
            if (encoded[j] != expected[j]) {
                same = 0;
            }
        }
        XF_CHECK_MSG(same, v->name);

        st = xf_uart_decode(expected, (size_t)elen, &d, &consumed);
        XF_CHECK(st == XF_DEC_OK);
        XF_CHECK(consumed == (size_t)elen);
        XF_CHECK(d.ver == XF_PROTO_VERSION);
        XF_CHECK(d.cmd == v->cmd);
        XF_CHECK(d.seq == v->seq);
        XF_CHECK(d.len == (uint8_t)plen);
        for (j = 0; j < plen; ++j) {
            XF_CHECK(d.payload[j] == payload[j]);
        }
    }
}

typedef struct {
    const char *name;
    uint32_t can_id;
    uint8_t dlc;
    const char *data_hex;
    uint8_t expected_cmd;
} can_vector_t;

static const can_vector_t k_can_vectors[] = {
    { "HEARTBEAT", 0x100u, 4, "40 E2 01 00", 0x01 },
    { "SET_VELOCITY", 0x101u, 6, "C8 00 00 00 00 00", 0x02 },
    { "BRAKE", 0x102u, 0, "", 0x03 },
    { "ESTOP", 0x103u, 1, "00", 0x04 },
    { "CLEAR_ESTOP", 0x104u, 1, "A5", 0x05 },
    { "QUERY_STATUS", 0x105u, 0, "", 0x06 },
    { "SET_CONFIG", 0x106u, 5, "01 C8 00 00 00", 0x07 },
    { "ARM", 0x107u, 1, "A5", 0x08 },
    { "GET_CONFIG", 0x108u, 1, "01", 0x09 },
    { "OTA_BEGIN", 0x110u, 8, "00 00 04 00 78 56 34 12", 0x0A },
    { "OTA_DATA", 0x111u, 8, "00 00 00 00 DE AD BE EF", 0x0B },
    { "OTA_END", 0x112u, 4, "00 00 02 00", 0x0C },
    { "OTA_ABORT", 0x113u, 1, "00", 0x0D },
    { "QUERY_VERSION", 0x114u, 0, "", 0x0E },
    { "TELEMETRY_1", 0x200u, 8, "01 C8 00 00 00 03 00 00", 0x81 },
    { "TELEMETRY_2", 0x201u, 8, "C2 01 CC 01 E0 2E 00 00", 0x82 },
    { "EVENT_STALL", 0x202u, 8, "03 01 34 12 40 42 0F 00", 0x83 },
    { "EVENT_ACTION_LIMIT", 0x202u, 8, "0F 01 B8 0B 88 13 00 00", 0x83 },
    { "HEARTBEAT_TELEM", 0x203u, 8, "40 E2 01 00 01 00 00 00", 0x84 },
    { "ACK", 0x204u, 4, "08 00 00 00", 0x85 },
    { "CONFIG_VALUE", 0x205u, 6, "01 00 C8 00 00 00", 0x86 },
    { "OTA_STATUS", 0x210u, 8, "01 19 00 00 00 00 01 00", 0x8A },
    { "VERSION_INFO", 0x211u, 8, "01 02 00 02 00 FF 00 00", 0x8B },
    { "GIMBAL_SET_ANGLE", 0x300u, 7, "64 00 C8 00 58 02 00", 0x11 },
    { "GIMBAL_HOME", 0x301u, 0, "", 0x12 },
    { "GIMBAL_STOP", 0x302u, 0, "", 0x13 },
    { "GIMBAL_OTA_BEGIN", 0x310u, 8, "00 00 04 00 78 56 34 12", 0x1A },
    { "GIMBAL_OTA_DATA", 0x311u, 8, "00 00 00 00 5A A5 00 FF", 0x1B },
    { "GIMBAL_OTA_END", 0x312u, 4, "00 00 02 00", 0x1C },
    { "GIMBAL_OTA_ABORT", 0x313u, 1, "00", 0x1D },
    { "GIMBAL_QUERY_VERSION", 0x314u, 0, "", 0x1E },
    { "GIMBAL_TELEMETRY", 0x400u, 8, "64 00 C8 00 03 00 1E 00", 0x91 },
    { "GIMBAL_EVENT", 0x401u, 8, "20 01 00 00 00 00 00 00", 0x92 },
    { "GIMBAL_ACK", 0x402u, 4, "12 00 00 00", 0x93 },
    { "GIMBAL_OTA_STATUS", 0x410u, 8, "01 19 00 00 00 00 01 00", 0x9A },
    { "GIMBAL_VERSION_INFO", 0x411u, 8, "02 02 00 02 00 FF 00 00", 0x9B }
};

void test_can_and_messages(void)
{
    int i;

    /* 每个 CAN 示例：解码 -> 编码往返逐字节一致 */
    for (i = 0; i < (int)(sizeof(k_can_vectors) / sizeof(k_can_vectors[0])); ++i) {
        const can_vector_t *v = &k_can_vectors[i];
        uint8_t data[8];
        uint8_t enc[8];
        int dlen = parse_hex(v->data_hex, data, 8);
        xf_frame_t f;
        xf_dec_status_t st;
        uint32_t id2 = 0;
        uint8_t dlc2 = 0;
        int j;
        int same = 1;

        XF_CHECK(dlen == (int)v->dlc);
        for (j = 0; j < 8; ++j) {
            if (j >= dlen) {
                data[j] = 0;
            }
            enc[j] = 0;
        }
        st = xf_can_decode(v->can_id, data, v->dlc, &f);
        XF_CHECK(st == XF_DEC_OK);
        XF_CHECK(f.cmd == v->expected_cmd);
        XF_CHECK(f.len == v->dlc);
        XF_CHECK(f.ver == XF_PROTO_VERSION);
        for (j = 0; j < v->dlc; ++j) {
            XF_CHECK(f.payload[j] == data[j]);
        }
        XF_CHECK(xf_can_encode(&f, &id2, &dlc2, enc));
        XF_CHECK(id2 == v->can_id);
        XF_CHECK(dlc2 == v->dlc);
        for (j = 0; j < v->dlc; ++j) {
            if (enc[j] != data[j]) {
                same = 0;
            }
        }
        XF_CHECK_MSG(same, v->name);
    }

    /* 命令映射双向一致 */
    {
        static const struct { uint8_t cmd; uint32_t id; } map[] = {
            { 0x01, 0x100 }, { 0x02, 0x101 }, { 0x03, 0x102 }, { 0x04, 0x103 }, { 0x05, 0x104 },
            { 0x06, 0x105 }, { 0x07, 0x106 }, { 0x08, 0x107 }, { 0x09, 0x108 }, { 0x0A, 0x110 },
            { 0x0B, 0x111 }, { 0x0C, 0x112 }, { 0x0D, 0x113 }, { 0x0E, 0x114 }, { 0x81, 0x200 },
            { 0x82, 0x201 }, { 0x83, 0x202 }, { 0x84, 0x203 }, { 0x85, 0x204 }, { 0x86, 0x205 },
            { 0x8A, 0x210 }, { 0x8B, 0x211 }, { 0x11, 0x300 }, { 0x12, 0x301 }, { 0x13, 0x302 },
            { 0x1A, 0x310 }, { 0x1B, 0x311 }, { 0x1C, 0x312 }, { 0x1D, 0x313 }, { 0x1E, 0x314 },
            { 0x91, 0x400 }, { 0x92, 0x401 }, { 0x93, 0x402 }, { 0x9A, 0x410 }, { 0x9B, 0x411 }
        };
        int k;
        for (k = 0; k < (int)(sizeof(map) / sizeof(map[0])); ++k) {
            uint32_t id = 0;
            uint8_t cmd = 0;
            XF_CHECK(xf_cmd_is_known(map[k].cmd));
            XF_CHECK(xf_cmd_to_can_id(map[k].cmd, &id));
            XF_CHECK(id == map[k].id);
            XF_CHECK(xf_can_id_to_cmd(map[k].id, &cmd));
            XF_CHECK(cmd == map[k].cmd);
        }
        XF_CHECK(!xf_cmd_is_known(0x0F));
        XF_CHECK(!xf_cmd_is_known(0x00));
        {
            uint32_t id = 0;
            uint8_t cmd = 0;
            XF_CHECK(!xf_cmd_to_can_id(0x0F, &id));
            XF_CHECK(!xf_can_id_to_cmd(0x109u, &cmd));
            XF_CHECK(xf_can_id_to_cmd(0x204u, &cmd) && cmd == XF_CMD_ACK);
        }
    }

    /* 消息结构体编码/解码往返 */
    {
        uint8_t b[64];
        xf_heartbeat_req_t hb = { 123456u };
        xf_heartbeat_req_t hb2;
        xf_set_velocity_t sv = { 200, -300, 0, 0 };
        xf_set_velocity_t sv2;
        xf_estop_t es = { 0 };
        xf_estop_t es2;
        xf_confirm_t cf = { 0xA5 };
        xf_confirm_t cf2;
        xf_set_config_t sc = { 0x01, 500 };
        xf_set_config_t sc2;
        xf_config_value_t cv = { 0x02, 0, 900 };
        xf_config_value_t cv2;
        xf_telemetry1_t t1 = { 7, -120, 300, 3, 0x08, 2 };
        xf_telemetry1_t t1b;
        xf_telemetry2_t t2 = { 450, 460, 12000, 0x0025 };
        xf_telemetry2_t t2b;
        xf_event_t ev = { 0x0F, 1, 3000, 5000 };
        xf_event_t ev2;
        xf_heartbeat_telem_t hbt = { 123456u, 1, 0, 0 };
        xf_heartbeat_telem_t hbt2;
        xf_ack_t ack = { 0x08, 0, 0 };
        xf_ack_t ack2;
        xf_ota_begin_t ob = { 0x00040000u, 0x12345678u };
        xf_ota_begin_t ob2;
        xf_ota_end_t oe = { 0x00020000u };
        xf_ota_end_t oe2;
        xf_ota_abort_t oa = { 1 };
        xf_ota_abort_t oa2;
        xf_ota_status_t os = { 1, 25, 0, 0, 65536u };
        xf_ota_status_t os2;
        xf_version_info_t vi = { 1, 2, 0, 2, 0, 0xFF, 0, 0 };
        xf_version_info_t vi2;
        xf_gimbal_set_angle_t ga = { 100, 200, 600, 1 };
        xf_gimbal_set_angle_t ga2;
        xf_gimbal_telemetry_t gt = { 100, 200, 3, 0, 30, 0 };
        xf_gimbal_telemetry_t gt2;

        XF_CHECK(xf_enc_heartbeat_req(&hb, b, 4) && xf_dec_heartbeat_req(b, 4, &hb2) && hb2.jetson_uptime_ms == 123456u);
        XF_CHECK(xf_enc_set_velocity(&sv, b, 6) && xf_dec_set_velocity(b, 6, &sv2) &&
                 sv2.linear_mm_s == 200 && sv2.angular_ddeg_s == -300 && sv2.flags == 0 && sv2.reserved == 0);
        XF_CHECK(xf_enc_estop(&es, b, 1) && xf_dec_estop(b, 1, &es2) && es2.reason == 0);
        XF_CHECK(xf_enc_confirm(&cf, b, 1) && xf_dec_confirm(b, 1, &cf2) && cf2.confirm == 0xA5);
        XF_CHECK(xf_enc_set_config(&sc, b, 5) && xf_dec_set_config(b, 5, &sc2) && sc2.param_id == 1 && sc2.value == 500);
        XF_CHECK(xf_enc_config_value(&cv, b, 6) && xf_dec_config_value(b, 6, &cv2) &&
                 cv2.param_id == 2 && cv2.result == 0 && cv2.value == 900);
        XF_CHECK(xf_enc_telemetry1(&t1, b, 8) && xf_dec_telemetry1(b, 8, &t1b) &&
                 t1b.seq == 7 && t1b.actual_linear_mm_s == -120 && t1b.actual_angular_ddeg_s == 300 &&
                 t1b.state == 3 && t1b.fault_flags == 0x08 && t1b.estop_state == 2);
        XF_CHECK(xf_enc_telemetry2(&t2, b, 8) && xf_dec_telemetry2(b, 8, &t2b) &&
                 t2b.current_left_ma == 450 && t2b.current_right_ma == 460 &&
                 t2b.battery_mv == 12000 && t2b.aux_flags == 0x0025);
        XF_CHECK(xf_enc_event(&ev, b, 8) && xf_dec_event(b, 8, &ev2) &&
                 ev2.event_code == 0x0F && ev2.detail == 1 && ev2.arg == 3000 && ev2.timestamp_ms == 5000);
        XF_CHECK(xf_enc_heartbeat_telem(&hbt, b, 8) && xf_dec_heartbeat_telem(b, 8, &hbt2) &&
                 hbt2.mcu_uptime_ms == 123456u && hbt2.state == 1 && hbt2.estop_state == 0);
        XF_CHECK(xf_enc_ack(&ack, b, 4) && xf_dec_ack(b, 4, &ack2) &&
                 ack2.ack_cmd == 0x08 && ack2.result == 0 && ack2.detail == 0);
        XF_CHECK(xf_enc_ota_begin(&ob, b, 8) && xf_dec_ota_begin(b, 8, &ob2) &&
                 ob2.image_size == 0x00040000u && ob2.image_crc32 == 0x12345678u);
        XF_CHECK(xf_enc_ota_end(&oe, b, 4) && xf_dec_ota_end(b, 4, &oe2) && oe2.fw_version_code == 0x00020000u);
        XF_CHECK(xf_enc_ota_abort(&oa, b, 1) && xf_dec_ota_abort(b, 1, &oa2) && oa2.reason == 1);
        XF_CHECK(xf_enc_ota_status(&os, b, 8) && xf_dec_ota_status(b, 8, &os2) &&
                 os2.state == 1 && os2.progress_pct == 25 && os2.result == 0 && os2.bytes_received == 65536u);
        XF_CHECK(xf_enc_version_info(&vi, b, 8) && xf_dec_version_info(b, 8, &vi2) &&
                 vi2.hw_node == 1 && vi2.protocol_ver == 2 && vi2.fw_minor == 2 && vi2.boot_slot == 0xFF);
        XF_CHECK(xf_enc_gimbal_set_angle(&ga, b, 7) && xf_dec_gimbal_set_angle(b, 7, &ga2) &&
                 ga2.pan_ddeg == 100 && ga2.tilt_ddeg == 200 && ga2.speed_ddeg_s == 600 && ga2.flags == 1);
        XF_CHECK(xf_enc_gimbal_telemetry(&gt, b, 8) && xf_dec_gimbal_telemetry(b, 8, &gt2) &&
                 gt2.actual_pan_ddeg == 100 && gt2.actual_tilt_ddeg == 200 && gt2.state == 3 &&
                 gt2.fault_flags == 0 && gt2.servo_temp_c == 30 && gt2.reserved == 0);

        /* OTA_DATA 可变长度 */
        {
            static const uint8_t data[4] = { 0xDE, 0xAD, 0xBE, 0xEF };
            uint8_t obuf[64];
            uint32_t offset = 0;
            const uint8_t *chunk = 0;
            uint8_t clen = 0;
            XF_CHECK(xf_enc_ota_data(0x00000010u, data, 4, obuf, 8));
            XF_CHECK(obuf[0] == 0x10 && obuf[4] == 0xDE && obuf[7] == 0xEF);
            XF_CHECK(xf_dec_ota_data(obuf, 8, &offset, &chunk, &clen));
            XF_CHECK(offset == 0x10 && clen == 4 && chunk[0] == 0xDE && chunk[3] == 0xEF);
            XF_CHECK(!xf_enc_ota_data(0, data, 0, obuf, 4));
            XF_CHECK(!xf_enc_ota_data(0, data, 4, obuf, 7));
            XF_CHECK(!xf_dec_ota_data(obuf, 4, &offset, &chunk, &clen));
        }

        /* 长度不匹配一律拒绝 */
        XF_CHECK(!xf_enc_set_velocity(&sv, b, 5));
        XF_CHECK(!xf_dec_set_velocity(b, 5, &sv2));
        XF_CHECK(!xf_dec_telemetry1(b, 7, &t1b));
        XF_CHECK(!xf_enc_ack(&ack, b, 3));
    }
}

void test_protocol_errors(void)
{
    xf_frame_t f;
    xf_frame_t d;
    size_t consumed = 0;
    uint8_t buf[128] = { 0 };
    uint8_t frame_bytes[32] = { 0 };
    uint8_t valid_bytes[32] = { 0 };
    size_t flen = 0;
    size_t vlen = 0;

    /* 准备一个合法帧：GET_CONFIG param 0x01, seq 0x31 */
    f.ver = XF_PROTO_VERSION;
    f.cmd = 0x09;
    f.seq = 0x31;
    f.len = 1;
    f.payload[0] = 0x01;
    XF_CHECK(xf_uart_encode(&f, valid_bytes, sizeof(valid_bytes), &vlen));
    if (vlen == 0u) {
        vlen = 1u; /* 防御：编码失败时避免后续 vlen-1 下溢（断言已会失败） */
    }

    /* 截断帧 -> INCOMPLETE，consumed=0 */
    XF_CHECK(xf_uart_decode(valid_bytes, 5, &d, &consumed) == XF_DEC_INCOMPLETE);
    XF_CHECK(consumed == 0);
    /* 末尾单独 0xAA 保留 */
    buf[0] = 0x00;
    buf[1] = 0xAA;
    XF_CHECK(xf_uart_decode(buf, 2, &d, &consumed) == XF_DEC_INCOMPLETE);
    XF_CHECK(consumed == 1);
    /* 纯垃圾丢弃 */
    buf[0] = 0x11;
    buf[1] = 0x22;
    buf[2] = 0x33;
    XF_CHECK(xf_uart_decode(buf, 3, &d, &consumed) == XF_DEC_INCOMPLETE);
    XF_CHECK(consumed == 3);

    /* 坏 CRC：只跳过 1 字节重新同步（不按不可信 LEN 整帧丢弃），后接合法帧可恢复 */
    for (size_t i = 0; i < vlen; ++i) {
        frame_bytes[i] = valid_bytes[i];
    }
    frame_bytes[vlen - 1] ^= 0xFFu;
    for (size_t i = 0; i < vlen; ++i) {
        buf[i] = frame_bytes[i];
    }
    for (size_t i = 0; i < vlen; ++i) {
        buf[vlen + i] = valid_bytes[i];
    }
    XF_CHECK(xf_uart_decode(buf, vlen * 2, &d, &consumed) == XF_DEC_BAD_CRC);
    XF_CHECK(consumed == 1);
    {
        const uint8_t *p = buf;
        size_t remain = vlen * 2;
        int got = 0;
        while (remain > 0) {
            xf_dec_status_t st = xf_uart_decode(p, remain, &d, &consumed);
            if (st == XF_DEC_OK) {
                got = 1;
                break;
            }
            if (consumed == 0) {
                break;
            }
            p += consumed;
            remain -= consumed;
        }
        XF_CHECK(got);
        XF_CHECK(d.cmd == 0x09 && d.seq == 0x31 && d.payload[0] == 0x01);
    }

    /* M8：假帧头声明超长 LEN 但 CRC 错，其后紧跟真实 ESTOP 帧，不得吞掉 ESTOP */
    {
        uint8_t estop_frame[16];
        size_t estop_len = 0;
        xf_frame_t ef;
        uint8_t stream[96];
        size_t pos = 0;
        int got_estop = 0;
        ef.ver = XF_PROTO_VERSION;
        ef.cmd = XF_CMD_ESTOP;
        ef.seq = 0x77;
        ef.len = 1;
        ef.payload[0] = 0x00;
        XF_CHECK(xf_uart_encode(&ef, estop_frame, sizeof(estop_frame), &estop_len));
        /* L-R1：伪造 6 字节假帧头（未知 CMD=0x0F，LEN=64，需 72 字节，走 CRC 失败路径），
         * 真实 ESTOP 紧接在假帧头之后（偏移 6）；若旧实现按不可信 LEN 丢弃整帧（72B）会吞掉 ESTOP */
        stream[pos++] = 0xAA;
        stream[pos++] = 0x55;
        stream[pos++] = 0x02;
        stream[pos++] = 0x0F;
        stream[pos++] = 0x01;
        stream[pos++] = 0x40;
        for (size_t i = 0; i < estop_len; ++i) {
            stream[pos++] = estop_frame[i];
        }
        while (pos < 72) {
            stream[pos++] = 0x00;
        }
        {
            const uint8_t *p = stream;
            size_t remain = pos;
            int bad = 0;
            while (remain > 0) {
                xf_dec_status_t st = xf_uart_decode(p, remain, &d, &consumed);
                if (st == XF_DEC_BAD_CRC) {
                    bad = 1;
                } else if (st == XF_DEC_OK) {
                    if (d.cmd == XF_CMD_ESTOP && d.seq == 0x77) {
                        got_estop = 1;
                        break;
                    }
                }
                if (consumed == 0) {
                    break;
                }
                p += consumed;
                remain -= consumed;
            }
            XF_CHECK(bad);
            XF_CHECK(got_estop);
        }
    }

    /* L-R2：已知短命令（ESTOP，允许 LEN=1）声明 LEN=64 的假帧头应立即 BAD_LEN（只跳 1 字节），
     * 不等 72 字节也不吞掉紧接其后的真实 ESTOP */
    {
        uint8_t estop_frame[16];
        size_t estop_len = 0;
        xf_frame_t ef;
        uint8_t stream[32];
        size_t pos = 0;
        int saw_bad_len = 0;
        int got_estop = 0;
        ef.ver = XF_PROTO_VERSION;
        ef.cmd = XF_CMD_ESTOP;
        ef.seq = 0x55;
        ef.len = 1;
        ef.payload[0] = 0x00;
        XF_CHECK(xf_uart_encode(&ef, estop_frame, sizeof(estop_frame), &estop_len));
        stream[pos++] = 0xAA;
        stream[pos++] = 0x55;
        stream[pos++] = 0x02;
        stream[pos++] = XF_CMD_ESTOP;
        stream[pos++] = 0x01;
        stream[pos++] = 64; /* 已知 ESTOP 只允许 LEN=1 */
        for (size_t i = 0; i < estop_len; ++i) {
            stream[pos++] = estop_frame[i];
        }
        /* 仅 6 字节假帧头就应立刻 BAD_LEN，而不是 INCOMPLETE 等待 72 字节 */
        XF_CHECK(xf_uart_decode(stream, 6, &d, &consumed) == XF_DEC_BAD_LEN);
        XF_CHECK(consumed == 1);
        {
            const uint8_t *p = stream;
            size_t remain = pos;
            while (remain > 0) {
                xf_dec_status_t st = xf_uart_decode(p, remain, &d, &consumed);
                if (st == XF_DEC_BAD_LEN) {
                    saw_bad_len = 1;
                } else if (st == XF_DEC_OK) {
                    if (d.cmd == XF_CMD_ESTOP && d.seq == 0x55) {
                        got_estop = 1;
                        break;
                    }
                }
                if (consumed == 0) {
                    break;
                }
                p += consumed;
                remain -= consumed;
            }
            XF_CHECK(saw_bad_len);
            XF_CHECK(got_estop);
        }
    }

    /* 前导垃圾 + 合法帧：先丢弃垃圾，再解出 */
    buf[0] = 0x00;
    buf[1] = 0xFF;
    for (size_t i = 0; i < vlen; ++i) {
        buf[2 + i] = valid_bytes[i];
    }
    XF_CHECK(xf_uart_decode(buf, vlen + 2, &d, &consumed) == XF_DEC_INCOMPLETE);
    XF_CHECK(consumed == 2);
    XF_CHECK(xf_uart_decode(buf + consumed, vlen, &d, &consumed) == XF_DEC_OK);

    /* 错误 VER（0x01）-> BAD_VER 并跳过 1 字节重同步，最终解出后续合法帧 */
    for (size_t i = 0; i < vlen; ++i) {
        frame_bytes[i] = valid_bytes[i];
    }
    frame_bytes[2] = 0x01;
    {
        uint16_t crc = xf_crc16_ccitt_false(&frame_bytes[2], 4u + frame_bytes[5]);
        frame_bytes[6 + frame_bytes[5]] = (uint8_t)(crc >> 8);
        frame_bytes[7 + frame_bytes[5]] = (uint8_t)(crc & 0xFFu);
    }
    for (size_t i = 0; i < vlen; ++i) {
        buf[i] = frame_bytes[i];
    }
    for (size_t i = 0; i < vlen; ++i) {
        buf[vlen + i] = valid_bytes[i];
    }
    {
        const uint8_t *p = buf;
        size_t remain = vlen * 2;
        int saw_bad_ver = 0;
        int got_valid = 0;
        while (remain > 0) {
            xf_dec_status_t st = xf_uart_decode(p, remain, &d, &consumed);
            if (st == XF_DEC_BAD_VER) {
                saw_bad_ver = 1;
            } else if (st == XF_DEC_OK) {
                got_valid = 1;
                break;
            }
            if (consumed > 0) {
                p += consumed;
                remain -= consumed;
            } else {
                break;
            }
        }
        XF_CHECK(saw_bad_ver);
        XF_CHECK(got_valid);
    }

    /* LEN 超限（>64）-> BAD_LEN */
    buf[0] = 0xAA;
    buf[1] = 0x55;
    buf[2] = XF_PROTO_VERSION;
    buf[3] = 0x02;
    buf[4] = 0x01;
    buf[5] = 65;
    XF_CHECK(xf_uart_decode(buf, sizeof(buf), &d, &consumed) == XF_DEC_BAD_LEN);
    XF_CHECK(consumed == 1);

    /* 编码容量不足 / 超长载荷 */
    f.len = 65;
    XF_CHECK(!xf_uart_encode(&f, frame_bytes, sizeof(frame_bytes), &flen));

    /* CAN：未知 ID、DLC 不符、OTA_DATA 可变长度 */
    {
        uint8_t data[8] = { 0 };
        XF_CHECK(xf_can_decode(0x109u, data, 0, &d) == XF_DEC_BAD_ID);
        XF_CHECK(xf_can_decode(0x101u, data, 5, &d) == XF_DEC_BAD_LEN);
        XF_CHECK(xf_can_decode(0x111u, data, 4, &d) == XF_DEC_BAD_LEN);
        data[0] = 0x00;
        data[4] = 0x42;
        XF_CHECK(xf_can_decode(0x111u, data, 5, &d) == XF_DEC_OK);
        XF_CHECK(d.cmd == 0x0B && d.len == 5 && d.payload[4] == 0x42);
        XF_CHECK(!xf_can_encode(&f, 0, 0, 0));
        /* xf_uart_encode 校验命令与长度 */
        {
            xf_frame_t badf;
            uint8_t outb[80];
            size_t olen = 0;
            badf.ver = XF_PROTO_VERSION;
            badf.cmd = 0x0F; /* 未知命令 */
            badf.seq = 0;
            badf.len = 0;
            XF_CHECK(!xf_uart_encode(&badf, outb, sizeof(outb), &olen));
            badf.cmd = XF_CMD_HEARTBEAT;
            badf.len = 3; /* 长度错误 */
            XF_CHECK(!xf_uart_encode(&badf, outb, sizeof(outb), &olen));
            badf.cmd = XF_CMD_OTA_DATA;
            badf.len = 64; /* 合法：offset(4)+60 */
            XF_CHECK(xf_uart_encode(&badf, outb, sizeof(outb), &olen));
            XF_CHECK(olen == 72);
        }
        /* CAN 编码清零剩余字节 */
        {
            xf_frame_t cf;
            uint32_t cid = 0;
            uint8_t cdlc = 0;
            uint8_t cdata[8];
            uint8_t u;
            for (u = 0; u < 8; ++u) {
                cdata[u] = 0xEE;
            }
            cf.ver = XF_PROTO_VERSION;
            cf.cmd = XF_CMD_ESTOP;
            cf.seq = 0;
            cf.len = 1;
            cf.payload[0] = 0x00;
            XF_CHECK(xf_can_encode(&cf, &cid, &cdlc, cdata));
            XF_CHECK(cid == 0x103u && cdlc == 1 && cdata[0] == 0x00);
            for (u = 1; u < 8; ++u) {
                XF_CHECK(cdata[u] == 0x00);
            }
        }
        /* 空指针返回独立错误码，不混用业务状态码 */
        {
            uint8_t ob[8];
            size_t cons = 123;
            XF_CHECK(xf_uart_decode(0, 0, &d, &cons) == XF_DEC_BAD_ARG && cons == 0);
            XF_CHECK(xf_uart_decode(valid_bytes, vlen, 0, &cons) == XF_DEC_BAD_ARG);
            XF_CHECK(xf_uart_decode(valid_bytes, vlen, &d, 0) == XF_DEC_BAD_ARG);
            XF_CHECK(xf_can_decode(0x103u, 0, 1, &d) == XF_DEC_BAD_ARG);
            XF_CHECK(xf_can_decode(0x103u, ob, 1, 0) == XF_DEC_BAD_ARG);
        }
        /* CRC 空指针防御 */
        XF_CHECK(xf_crc16_ccitt_false(0, 0) == 0xFFFFu);
        XF_CHECK(xf_crc16_ccitt_false(0, 5) == 0xFFFFu);
        XF_CHECK(xf_crc32_update(0x12345678u, 0, 0) == 0x12345678u);
        XF_CHECK(xf_crc32_update(0x12345678u, 0, 5) == 0x12345678u);
        XF_CHECK(xf_crc32(0, 0) == 0x00000000u);
        /* 有符号读取与原值一致（补码极值） */
        {
            uint8_t tb[4];
            tb[0] = 0x00;
            tb[1] = 0x80;
            XF_CHECK(xf_get_i16_le(tb) == -32768);
            tb[0] = 0xFF;
            tb[1] = 0x7F;
            XF_CHECK(xf_get_i16_le(tb) == 32767);
            tb[0] = 0xFF;
            tb[1] = 0xFF;
            XF_CHECK(xf_get_i16_le(tb) == -1);
            tb[0] = 0x00;
            tb[1] = 0x00;
            tb[2] = 0x00;
            tb[3] = 0x80;
            XF_CHECK(xf_get_i32_le(tb) == (-2147483647 - 1));
            tb[0] = 0xFF;
            tb[1] = 0xFF;
            tb[2] = 0xFF;
            tb[3] = 0xFF;
            XF_CHECK(xf_get_i32_le(tb) == -1);
            tb[0] = 0xFF;
            tb[1] = 0xFF;
            tb[2] = 0xFF;
            tb[3] = 0x7F;
            XF_CHECK(xf_get_i32_le(tb) == 2147483647);
        }
        /* M3 哨兵转换：0..65534 原值；负值或 >=65535 -> 0xFFFF */
        XF_CHECK(xf_u16_sentinel(0) == 0u);
        XF_CHECK(xf_u16_sentinel(300) == 300u);
        XF_CHECK(xf_u16_sentinel(65534) == 65534u);
        XF_CHECK(xf_u16_sentinel(65535) == 0xFFFFu);
        XF_CHECK(xf_u16_sentinel(70000) == 0xFFFFu);
        XF_CHECK(xf_u16_sentinel(-1) == 0xFFFFu);
        XF_CHECK(xf_u16_sentinel(-2147483647 - 1) == 0xFFFFu);
        f.cmd = 0x02;
        f.len = 7;
        {
            uint32_t id = 0;
            uint8_t dlc = 0;
            uint8_t out[8];
            XF_CHECK(!xf_can_encode(&f, &id, &dlc, out));
        }
        f.cmd = 0x0F; /* 未知 CMD */
        f.len = 0;
        {
            uint32_t id = 0;
            uint8_t dlc = 0;
            uint8_t out[8];
            XF_CHECK(!xf_can_encode(&f, &id, &dlc, out));
        }
    }
}
