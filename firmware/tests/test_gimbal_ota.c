/*
 * 小药固件 —— 宿主机单元测试：云台状态机、失联/急停（不卸力）、受阻/归零、OTA 协议
 */
#include "test_framework.h"
#include "protocol.h"
#include "gimbal.h"
#include "ota.h"
#include "crc16.h"

static xf_result_t gsend(xf_gimbal_t *g, uint8_t cmd, uint8_t seq, const uint8_t *pl, uint8_t len,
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
    return xf_gimbal_handle_frame(g, &f, now_ms, ack);
}

static xf_result_t gset_angle(xf_gimbal_t *g, int16_t pan, int16_t tilt, uint16_t speed, uint8_t flags,
                              uint32_t now_ms, xf_ack_reply_t *ack)
{
    uint8_t pl[7];
    xf_put_i16_le(&pl[0], pan);
    xf_put_i16_le(&pl[2], tilt);
    xf_put_u16_le(&pl[4], speed);
    pl[6] = flags;
    return gsend(g, XF_CMD_GIMBAL_SET_ANGLE, 0, pl, 7, now_ms, ack);
}


/* -------------------- OTA 测试辅助（fail-closed 默认下的显式配置） -------------------- */

static bool ota_apply_ok(const uint8_t *image, uint32_t size, void *ctx)
{
    (void)image;
    (void)size;
    (void)ctx;
    return true;
}

static bool apply_fail(const uint8_t *image, uint32_t size, void *ctx)
{
    (void)image;
    (void)size;
    (void)ctx;
    return false;
}

static void ota_init_relaxed(xf_ota_t *o, uint32_t now_ms, uint32_t current_version_code,
                             uint8_t *storage, uint32_t storage_cap, uint32_t max_image_size)
{
    xf_ota_init(o, now_ms, current_version_code, storage, storage_cap, max_image_size);
    /* 显式降级：仅用于流程/状态机测试；默认 fail-closed 的测试见 test_ota_pr21_fixes */
    xf_ota_set_sha256(o, false, 0, 0);
    xf_ota_set_signature(o, false, 0, 0);
    xf_ota_set_apply_hook(o, ota_apply_ok, 0);
}

/* 测试用确定性摘要（非真实 SHA-256，仅用于验证钩子调用/比对逻辑） */
static void test_digest(const uint8_t *payload, uint32_t size, uint8_t out[XF_OTA_SHA256_SIZE])
{
    uint32_t h = 0x811C9DC5u;
    uint32_t i;
    for (i = 0; i < size; ++i) {
        h ^= (uint32_t)payload[i];
        h *= 16777619u;
    }
    for (i = 0; i < XF_OTA_SHA256_SIZE; ++i) {
        h ^= h << 13;
        h ^= h >> 17;
        h ^= h << 5;
        out[i] = (uint8_t)(h >> ((i % 4u) * 8u));
    }
}

static bool sha_hook_ok(const uint8_t *payload, uint32_t payload_size,
                        const uint8_t expected[XF_OTA_SHA256_SIZE], void *ctx)
{
    uint8_t calc[XF_OTA_SHA256_SIZE];
    uint32_t i;
    if (ctx == 0) {
        return false;
    }
    test_digest(payload, payload_size, calc);
    for (i = 0; i < XF_OTA_SHA256_SIZE; ++i) {
        if (calc[i] != expected[i]) {
            return false;
        }
    }
    return true;
}

static bool sig_hook_ok(const uint8_t *payload, uint32_t payload_size,
                        const uint8_t trailer[XF_OTA_TRAILER_SIZE],
                        uint32_t fw_version_code, uint8_t sig_alg, void *ctx)
{
    (void)payload;
    (void)payload_size;
    if (ctx == 0) {
        return false;
    }
    if (sig_alg != XF_OTA_SIG_ALG_ED25519) {
        return false;
    }
    /* M-R2：签名校验覆盖完整清单头（magic/版本/长度/摘要），且需与 OTA_END 版本一致 */
    if (xf_get_u32_le(&trailer[XF_OTA_TRAILER_OFF_MAGIC]) != XF_OTA_TRAILER_MAGIC) {
        return false;
    }
    if (xf_get_u32_le(&trailer[XF_OTA_TRAILER_OFF_FW_VER]) != fw_version_code) {
        return false;
    }
    if (fw_version_code != 0x00030000u) {
        return false; /* 本测试签名覆盖 0.3.0；被改成其他版本视为签名无效 */
    }
    if (trailer[XF_OTA_TRAILER_OFF_SIGNATURE] != 0x42u ||
        trailer[XF_OTA_TRAILER_OFF_SIGNATURE + XF_OTA_SIGNATURE_SIZE - 1u] != 0x24u) {
        return false;
    }
    return true;
}

/* 构造 112 字节清单尾部（magic/version/hash_alg/sig_alg/fw_version/payload_size/sha256/signature） */
static void make_trailer(uint8_t trailer[XF_OTA_TRAILER_SIZE], const uint8_t *payload, uint32_t payload_size,
                         uint32_t version_code, uint8_t sig_alg, bool corrupt_hash)
{
    uint32_t i;
    for (i = 0; i < XF_OTA_TRAILER_SIZE; ++i) {
        trailer[i] = 0u;
    }
    xf_put_u32_le(&trailer[XF_OTA_TRAILER_OFF_MAGIC], XF_OTA_TRAILER_MAGIC);
    trailer[XF_OTA_TRAILER_OFF_VERSION] = (uint8_t)XF_OTA_TRAILER_VERSION;
    trailer[XF_OTA_TRAILER_OFF_HASH_ALG] = (uint8_t)XF_OTA_HASH_ALG_SHA256;
    trailer[XF_OTA_TRAILER_OFF_SIG_ALG] = sig_alg;
    trailer[XF_OTA_TRAILER_OFF_RESERVED] = 0u;
    xf_put_u32_le(&trailer[XF_OTA_TRAILER_OFF_FW_VER], version_code);
    xf_put_u32_le(&trailer[XF_OTA_TRAILER_OFF_PAYLOAD], payload_size);
    test_digest(payload, payload_size, &trailer[XF_OTA_TRAILER_OFF_SHA256]);
    if (corrupt_hash) {
        trailer[XF_OTA_TRAILER_OFF_SHA256] ^= 0xFFu;
    }
    if (sig_alg == XF_OTA_SIG_ALG_ED25519) {
        trailer[XF_OTA_TRAILER_OFF_SIGNATURE] = 0x42u;
        trailer[XF_OTA_TRAILER_OFF_SIGNATURE + XF_OTA_SIGNATURE_SIZE - 1u] = 0x24u;
    }
}

/* 将 payload + trailer 拼成完整 OTA 镜像包，返回包总长度 */
static uint32_t make_pkg(uint8_t *pkg, const uint8_t *payload, uint32_t payload_size,
                         uint32_t version_code, uint8_t sig_alg, bool corrupt_hash)
{
    uint32_t i;
    for (i = 0; i < payload_size; ++i) {
        pkg[i] = payload[i];
    }
    make_trailer(&pkg[payload_size], payload, payload_size, version_code, sig_alg, corrupt_hash);
    return payload_size + XF_OTA_TRAILER_SIZE;
}

static void setup_gimbal(xf_gimbal_t *g)
{
    xf_gimbal_init(g, 0);
    xf_gimbal_boot_complete(g, 0);
}

void test_gimbal_state_machine(void)
{
    xf_gimbal_t g;
    xf_ack_reply_t ack;
    xf_result_t r;
    uint32_t t;

    xf_gimbal_init(&g, 0);
    XF_CHECK(g.state == XF_GSTATE_BOOT);
    XF_CHECK(g.torque_enabled);
    XF_CHECK(g.actual_pan_ddeg == 0 && g.actual_tilt_ddeg == 0);

    /* BOOT 状态不接受角度指令 */
    r = gset_angle(&g, 100, 0, 0, 0, 5, &ack);
    XF_CHECK(r == XF_RES_REJECTED_STATE);
    XF_CHECK(ack.ack.result == XF_RES_REJECTED_STATE);

    xf_gimbal_boot_complete(&g, 0);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);

    /* 合法目标角度：ACK OK -> MOVING，按速度上限推进 */
    r = gset_angle(&g, 100, 200, 600, 0, 10, &ack);
    XF_CHECK(r == XF_RES_OK);
    XF_CHECK(ack.expect_ack && ack.ack.ack_cmd == XF_CMD_GIMBAL_SET_ANGLE && ack.ack.result == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_MOVING);
    XF_CHECK(g.target_pan_ddeg == 100 && g.target_tilt_ddeg == 200);
    XF_CHECK(g.cmd_speed_ddeg_s == 600);

    xf_gimbal_tick(&g, 20); /* dt=20ms，600 ddeg/s -> 12 ddeg */
    XF_CHECK(g.actual_pan_ddeg == 12);
    XF_CHECK(g.actual_tilt_ddeg == 12);
    xf_gimbal_tick(&g, 30); /* dt=10ms -> +6 ddeg */
    XF_CHECK(g.actual_pan_ddeg == 18);
    XF_CHECK(g.actual_tilt_ddeg == 18);

    /* 持续给链路活跃（保持不失联），推进到目标 */
    for (t = 100; t <= 1000; t += 10) {
        if (t % 100 == 0) {
            xf_gimbal_note_link_activity(&g, t);
        }
        xf_gimbal_tick(&g, t);
    }
    XF_CHECK(g.actual_pan_ddeg == 100 && g.actual_tilt_ddeg == 200);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);
    XF_CHECK(g.torque_enabled);

    /* flags bit0 允许（平滑插值），其余位必须 0 */
    XF_CHECK(gset_angle(&g, 0, 0, 0, 1, 1100, &ack) == XF_RES_OK);
    XF_CHECK(gset_angle(&g, 0, 0, 0, 0x02, 1110, &ack) == XF_RES_REJECTED_RANGE);
    XF_CHECK(g.state == XF_GSTATE_MOVING);

    /* 软件限位：pan ±900、tilt -200..+600 */
    setup_gimbal(&g);
    r = gset_angle(&g, 901, 0, 0, 0, 10, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE && ack.ack.result == XF_RES_REJECTED_RANGE);
    XF_CHECK(g.last_event.event_code == XF_GEVT_LIMIT_REJECTED &&
             g.last_event.detail == 1 && g.last_event.arg == 901);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);
    r = gset_angle(&g, -901, 0, 0, 0, 11, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);
    r = gset_angle(&g, 0, 601, 0, 0, 12, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);
    XF_CHECK(g.last_event.detail == 2 && g.last_event.arg == 601);
    r = gset_angle(&g, 0, -201, 0, 0, 13, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);
    XF_CHECK(g.last_event.detail == 2);

    /* 速度超上限拒绝（默认 600 ddeg/s）；speed=0 使用默认上限 */
    r = gset_angle(&g, 0, 0, 601, 0, 14, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);
    XF_CHECK(g.last_event.event_code == XF_GEVT_LIMIT_REJECTED && g.last_event.detail == 3);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);
    r = gset_angle(&g, 900, 0, 900, 0, 15, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE);
    xf_gimbal_tick(&g, 16); /* 对齐 tick 基准（IDLE_HOLD，不产生位移） */
    r = gset_angle(&g, 900, 0, 0, 0, 16, &ack);
    XF_CHECK(r == XF_RES_OK && g.cmd_speed_ddeg_s == 600);
    xf_gimbal_tick(&g, 26); /* 10ms -> 6 ddeg */
    XF_CHECK(g.actual_pan_ddeg == 6);

    /* GIMBAL_STOP：立即停止并保持当前位置 */
    r = gsend(&g, XF_CMD_GIMBAL_STOP, 0, 0, 0, 30, &ack);
    XF_CHECK(r == XF_RES_OK && ack.ack.ack_cmd == XF_CMD_GIMBAL_STOP);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);
    XF_CHECK(g.target_pan_ddeg == g.actual_pan_ddeg);
    xf_gimbal_tick(&g, 40);
    XF_CHECK(g.actual_pan_ddeg == 6);
    XF_CHECK(g.torque_enabled);

    /* GIMBAL_HOME：低速回中到 HOME，完成后 IDLE_HOLD + GIMBAL_HOME_DONE */
    r = gsend(&g, XF_CMD_GIMBAL_HOME, 0, 0, 0, 50, &ack);
    XF_CHECK(r == XF_RES_OK && ack.ack.ack_cmd == XF_CMD_GIMBAL_HOME);
    XF_CHECK(g.state == XF_GSTATE_HOMING);
    for (t = 60; t <= 1200; t += 10) {
        if (t % 100 == 0) {
            xf_gimbal_note_link_activity(&g, t);
        }
        xf_gimbal_tick(&g, t);
    }
    XF_CHECK(g.actual_pan_ddeg == 0 && g.actual_tilt_ddeg == 0);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);
    XF_CHECK(g.last_event.event_code == XF_GEVT_HOME_DONE);

    /* 长度错误拒绝 */
    {
        uint8_t pl[6] = { 0 };
        XF_CHECK(gsend(&g, XF_CMD_GIMBAL_HOME, 0, pl, 1, 1300, &ack) == XF_RES_REJECTED_RANGE);
        XF_CHECK(gsend(&g, XF_CMD_GIMBAL_SET_ANGLE, 0, pl, 6, 1301, &ack) == XF_RES_REJECTED_RANGE);
        XF_CHECK(gsend(&g, XF_CMD_GIMBAL_STOP, 0, pl, 1, 1302, &ack) == XF_RES_REJECTED_RANGE);
    }

    /* 版本查询与遥测构建 */
    r = gsend(&g, XF_CMD_GIMBAL_QUERY_VERSION, 0, 0, 0, 1310, &ack);
    XF_CHECK(r == XF_RES_OK && ack.ack.ack_cmd == XF_CMD_GIMBAL_QUERY_VERSION);
    {
        xf_version_info_t vi;
        xf_gimbal_telemetry_t tm;
        xf_gimbal_get_version_info(&g, &vi);
        XF_CHECK(vi.hw_node == XF_HW_NODE_GIMBAL_MCU);
        XF_CHECK(vi.protocol_ver == XF_PROTO_VERSION);
        XF_CHECK(vi.fw_major == 0 && vi.fw_minor == 2 && vi.fw_patch == 0);
        xf_gimbal_build_telemetry(&g, &tm);
        XF_CHECK(tm.state == (uint8_t)XF_GSTATE_IDLE_HOLD);
        XF_CHECK(tm.servo_temp_c == 0xFF);
        XF_CHECK(tm.reserved == 0);
    }
}

void test_gimbal_lost_and_estop(void)
{
    xf_gimbal_t g;
    xf_ack_reply_t ack;
    xf_result_t r;
    int16_t pan_at_lost;
    int16_t tilt_at_lost;

    /* 失联 300ms：停止并保持当前位置，不卸力 */
    setup_gimbal(&g);
    XF_CHECK(gset_angle(&g, 900, 600, 600, 0, 10, &ack) == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_MOVING);
    xf_gimbal_tick(&g, 20);
    XF_CHECK(g.actual_pan_ddeg > 0);
    pan_at_lost = g.actual_pan_ddeg;
    tilt_at_lost = g.actual_tilt_ddeg;
    xf_gimbal_tick(&g, 311); /* 301ms 无有效指令 -> LOST_HOLD */
    XF_CHECK(g.state == XF_GSTATE_LOST_HOLD);
    XF_CHECK((g.fault_flags & XF_GFAULT_COMM_LOST) != 0);
    XF_CHECK(g.last_event.event_code == XF_GEVT_COMM_TIMEOUT);
    XF_CHECK(g.last_event.arg == 301);
    XF_CHECK(g.torque_enabled); /* B5：不卸力 */
    XF_CHECK(g.actual_pan_ddeg == pan_at_lost && g.actual_tilt_ddeg == tilt_at_lost);
    /* LOST_HOLD 下不再运动 */
    xf_gimbal_tick(&g, 1000);
    XF_CHECK(g.actual_pan_ddeg == pan_at_lost && g.actual_tilt_ddeg == tilt_at_lost);
    /* 仅链路活跃不自动恢复运动 */
    xf_gimbal_note_link_activity(&g, 1100);
    XF_CHECK(g.state == XF_GSTATE_LOST_HOLD);
    xf_gimbal_tick(&g, 1110);
    XF_CHECK(g.actual_pan_ddeg == pan_at_lost);
    XF_CHECK((g.fault_flags & XF_GFAULT_COMM_LOST) != 0);
    /* 新的有效目标角度指令才恢复 MOVING 并清除 COMM_LOST */
    XF_CHECK(gset_angle(&g, 0, 0, 300, 0, 1200, &ack) == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_MOVING);
    XF_CHECK((g.fault_flags & XF_GFAULT_COMM_LOST) == 0);

    /* 全局 ESTOP（0x04）在任意状态锁存；云台用 GIMBAL_ACK 应答 */
    {
        uint8_t reason = 0x00;
        r = gsend(&g, XF_CMD_ESTOP, 0, &reason, 1, 1210, &ack);
        XF_CHECK(r == XF_RES_OK);
        XF_CHECK(ack.expect_ack && ack.ack.ack_cmd == XF_CMD_ESTOP && ack.ack.result == XF_RES_OK);
        XF_CHECK(g.state == XF_GSTATE_ESTOP_LATCHED);
        XF_CHECK(g.estop_state == 2);
        XF_CHECK(g.last_event.event_code == XF_GEVT_ESTOP && g.last_event.detail == 2);
        XF_CHECK(g.torque_enabled);
    }
    pan_at_lost = g.actual_pan_ddeg;
    tilt_at_lost = g.actual_tilt_ddeg;
    xf_gimbal_tick(&g, 1300);
    XF_CHECK(g.actual_pan_ddeg == pan_at_lost && g.actual_tilt_ddeg == tilt_at_lost);
    XF_CHECK(gset_angle(&g, 0, 0, 0, 0, 1310, &ack) == XF_RES_REJECTED_STATE);
    XF_CHECK(g.state == XF_GSTATE_ESTOP_LATCHED);

    /* 默认禁止远程 CLEAR_ESTOP */
    {
        uint8_t confirm = 0xA5;
        r = gsend(&g, XF_CMD_CLEAR_ESTOP, 0, &confirm, 1, 1320, &ack);
        XF_CHECK(r == XF_RES_REJECTED_STATE && ack.ack.detail == XF_DETAIL_REMOTE_CLEAR_DISABLED);
        XF_CHECK(g.state == XF_GSTATE_ESTOP_LATCHED);
        confirm = 0x00;
        XF_CHECK(gsend(&g, XF_CMD_CLEAR_ESTOP, 0, &confirm, 1, 1321, &ack) == XF_RES_REJECTED_CONFIRM);
    }

    /* 物理急停：与软件急停并存 estop_state=3；物理复位前本地也无法清除 */
    xf_gimbal_update_physical_estop(&g, true, 1330);
    XF_CHECK(g.estop_state == 3);
    XF_CHECK(g.last_event.event_code == XF_GEVT_ESTOP && g.last_event.detail == 1);
    XF_CHECK(xf_gimbal_local_clear_estop(&g, 0xA5, 1340) == XF_RES_REJECTED_CONFIRM);
    XF_CHECK(g.state == XF_GSTATE_ESTOP_LATCHED);
    xf_gimbal_update_physical_estop(&g, false, 1350);
    XF_CHECK(g.state == XF_GSTATE_ESTOP_LATCHED);
    XF_CHECK(xf_gimbal_local_clear_estop(&g, 0x00, 1351) == XF_RES_REJECTED_CONFIRM);
    XF_CHECK(xf_gimbal_local_clear_estop(&g, 0xA5, 1360) == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);
    XF_CHECK(g.estop_state == 0);
    XF_CHECK(g.last_event.event_code == XF_GEVT_ESTOP_CLEARED && g.last_event.detail == 1);
    XF_CHECK(g.torque_enabled);
    /* 清除后不自动运动，需新的角度指令 */
    xf_gimbal_tick(&g, 2000);
    XF_CHECK(g.actual_pan_ddeg == pan_at_lost);
    XF_CHECK(gset_angle(&g, 300, 0, 300, 0, 2010, &ack) == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_MOVING);

    /* 运动中的物理急停：立即停止并保持，不卸力 */
    xf_gimbal_tick(&g, 2020);
    pan_at_lost = g.actual_pan_ddeg;
    xf_gimbal_update_physical_estop(&g, true, 2030);
    XF_CHECK(g.state == XF_GSTATE_ESTOP_LATCHED);
    XF_CHECK(g.estop_state == 1);
    XF_CHECK(g.torque_enabled);
    xf_gimbal_tick(&g, 2040);
    XF_CHECK(g.actual_pan_ddeg == pan_at_lost);
    xf_gimbal_update_physical_estop(&g, false, 2050);

    /* 允许远程清除时：物理复位后远程 CLEAR_ESTOP 生效 */
    xf_gimbal_set_allow_remote_clear(&g, true);
    xf_gimbal_update_physical_estop(&g, true, 2060);
    {
        uint8_t confirm = 0xA5;
        r = gsend(&g, XF_CMD_CLEAR_ESTOP, 0, &confirm, 1, 2061, &ack);
        XF_CHECK(r == XF_RES_REJECTED_CONFIRM && ack.ack.detail == XF_DETAIL_PHYSICAL_ESTOP_ACTIVE);
    }
    xf_gimbal_update_physical_estop(&g, false, 2070);
    {
        uint8_t confirm = 0xA5;
        r = gsend(&g, XF_CMD_CLEAR_ESTOP, 0, &confirm, 1, 2071, &ack);
        XF_CHECK(r == XF_RES_OK && ack.ack.ack_cmd == XF_CMD_CLEAR_ESTOP);
        XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD && g.estop_state == 0);
        XF_CHECK(g.last_event.event_code == XF_GEVT_ESTOP_CLEARED && g.last_event.detail == 2);
    }

    /* 非法 reason=0xFF 拒绝，不锁存 */
    {
        uint8_t reason = 0xFF;
        r = gsend(&g, XF_CMD_ESTOP, 0, &reason, 1, 2080, &ack);
        XF_CHECK(r == XF_RES_REJECTED_RANGE);
        XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);
    }
}

void test_gimbal_faults_and_ota(void)
{
    xf_gimbal_t g;
    xf_ack_reply_t ack;
    xf_result_t r;
    xf_ota_t ota;
    uint8_t storage[128];
    uint8_t image[32];
    uint32_t crc;
    uint32_t i;

    /* 受阻 -> BLOCKED_LIMIT：停止输出、需清除障碍后新指令 */
    setup_gimbal(&g);
    XF_CHECK(gset_angle(&g, 900, 0, 600, 0, 10, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 20);
    xf_gimbal_report_blocked(&g, 1, 1500, 30);
    XF_CHECK(g.state == XF_GSTATE_BLOCKED_LIMIT);
    XF_CHECK((g.fault_flags & XF_GFAULT_BLOCKED) != 0);
    XF_CHECK(g.last_event.event_code == XF_GEVT_BLOCKED && g.last_event.detail == 1 && g.last_event.arg == 1500);
    XF_CHECK(g.torque_enabled);
    XF_CHECK(gset_angle(&g, 0, 0, 0, 0, 40, &ack) == XF_RES_REJECTED_STATE);
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_HOME, 0, 0, 0, 41, &ack) == XF_RES_REJECTED_STATE);
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_STOP, 0, 0, 0, 42, &ack) == XF_RES_REJECTED_STATE);
    xf_gimbal_tick(&g, 50);
    XF_CHECK(g.actual_pan_ddeg == g.target_pan_ddeg);
    xf_gimbal_clear_fault_cause(&g, XF_GCAUSE_BLOCKED);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);
    XF_CHECK((g.fault_flags & XF_GFAULT_BLOCKED) == 0);
    XF_CHECK(gset_angle(&g, 100, 0, 300, 0, 60, &ack) == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_MOVING);

    /* 归零受阻 -> FAULT_LATCHED + HOMING_FAILED；清除原因 + 本地清除 */
    xf_gimbal_tick(&g, 70);
    xf_gimbal_note_link_activity(&g, 100);
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_HOME, 0, 0, 0, 100, &ack) == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_HOMING);
    xf_gimbal_report_blocked(&g, 2, 900, 110);
    XF_CHECK(g.state == XF_GSTATE_FAULT_LATCHED);
    XF_CHECK((g.fault_flags & XF_GFAULT_HOME_FAILED) != 0);
    XF_CHECK(g.last_event.event_code == XF_GEVT_HOMING_FAILED && g.last_event.detail == 2);
    XF_CHECK(xf_gimbal_local_clear_estop(&g, 0xA5, 120) == XF_RES_REJECTED_CONFIRM);
    xf_gimbal_clear_fault_cause(&g, XF_GCAUSE_HOME_FAILED);
    XF_CHECK(xf_gimbal_local_clear_estop(&g, 0xA5, 130) == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);
    XF_CHECK(g.torque_enabled);

    /* 归零超时 -> FAULT_LATCHED + HOMING_FAILED（arg=1） */
    setup_gimbal(&g);
    g.home_timeout_ms = 100;
    XF_CHECK(gset_angle(&g, 900, 0, 600, 0, 10, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 20);
    XF_CHECK(g.cmd_speed_ddeg_s == 600);
    /* 用低速目标让归零不立刻到达 */
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_HOME, 0, 0, 0, 30, &ack) == XF_RES_OK);
    xf_gimbal_note_link_activity(&g, 40);
    xf_gimbal_tick(&g, 60);
    XF_CHECK(g.state == XF_GSTATE_HOMING);
    xf_gimbal_note_link_activity(&g, 140);
    xf_gimbal_tick(&g, 150); /* homing 150-30=120 > 100 */
    XF_CHECK(g.state == XF_GSTATE_FAULT_LATCHED);
    XF_CHECK(g.last_event.event_code == XF_GEVT_HOMING_FAILED && g.last_event.arg == 1);

    /* 舵机故障 */
    setup_gimbal(&g);
    xf_gimbal_report_servo_fault(&g, 1, 0x12, 10);
    XF_CHECK(g.state == XF_GSTATE_FAULT_LATCHED);
    XF_CHECK((g.fault_flags & XF_GFAULT_SERVO) != 0);
    XF_CHECK(g.last_event.event_code == XF_GEVT_SERVO_FAULT && g.last_event.detail == 1 && g.last_event.arg == 0x12);
    XF_CHECK(xf_gimbal_local_clear_estop(&g, 0xA5, 20) == XF_RES_REJECTED_CONFIRM);
    xf_gimbal_clear_fault_cause(&g, XF_GCAUSE_SERVO);
    XF_CHECK(xf_gimbal_local_clear_estop(&g, 0xA5, 30) == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);

    /* 云台 OTA：仅 IDLE_HOLD 允许；使用 0x1A..0x1D 帧，ACK 保留原 CMD */
    for (i = 0; i < 32; ++i) {
        image[i] = (uint8_t)(0xA5u ^ (uint8_t)i);
    }
    crc = xf_crc32(image, 32);
    setup_gimbal(&g);
    ota_init_relaxed(&ota, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_gimbal_attach_ota(&g, &ota);
    XF_CHECK(xf_gimbal_can_start_ota(&g));

    /* MOVING 状态禁止 OTA_BEGIN */
    XF_CHECK(gset_angle(&g, 500, 0, 600, 0, 5, &ack) == XF_RES_OK);
    {
        uint8_t pl[8];
        xf_put_u32_le(&pl[0], 32);
        xf_put_u32_le(&pl[4], crc);
        r = gsend(&g, XF_CMD_GIMBAL_OTA_BEGIN, 0x01, pl, 8, 6, &ack);
        XF_CHECK(r == XF_RES_REJECTED_STATE);
        XF_CHECK(ota.state == XF_OTA_STATE_IDLE);
    }
    /* IDLE_HOLD 下开始 OTA */
    setup_gimbal(&g);
    ota_init_relaxed(&ota, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_gimbal_attach_ota(&g, &ota);
    {
        uint8_t pl[64] = { 0 };
        uint8_t chunk[8] = { 0 };
        xf_put_u32_le(&pl[0], 32);
        xf_put_u32_le(&pl[4], crc);
        r = gsend(&g, XF_CMD_GIMBAL_OTA_BEGIN, 0x01, pl, 8, 10, &ack);
        XF_CHECK(r == XF_RES_OK);
        XF_CHECK(ack.expect_ack && ack.ack.ack_cmd == XF_CMD_GIMBAL_OTA_BEGIN);
        XF_CHECK(ota.state == XF_OTA_STATE_RECEIVING);
        /* OTA 期间拒绝新的角度指令 */
        XF_CHECK(gset_angle(&g, 100, 0, 0, 0, 11, &ack) == XF_RES_BUSY);
        /* 4 块 x 8 字节 */
        for (i = 0; i < 4; ++i) {
            uint8_t j;
            for (j = 0; j < 8; ++j) {
                chunk[j] = image[i * 8 + j];
            }
            XF_CHECK(xf_enc_ota_data(i * 8, chunk, 8, pl, 12));
            r = gsend(&g, XF_CMD_GIMBAL_OTA_DATA, (uint8_t)(0x10 + i), pl, 12, 20 + i * 5, &ack);
            XF_CHECK(r == XF_RES_OK && !ack.expect_ack);
        }
        XF_CHECK(ota.bytes_received == 32);
        xf_put_u32_le(pl, 0x00030000u);
        r = gsend(&g, XF_CMD_GIMBAL_OTA_END, 0x20, pl, 4, 50, &ack);
        XF_CHECK(r == XF_RES_OK && ack.ack.ack_cmd == XF_CMD_GIMBAL_OTA_END);
        XF_CHECK(ota.state == XF_OTA_STATE_REBOOTING);
        XF_CHECK(xf_ota_confirm_reboot(&ota, true, 60));
        XF_CHECK(ota.state == XF_OTA_STATE_DONE && ota.current_version_code == 0x00030000u);
        XF_CHECK(gset_angle(&g, 100, 0, 300, 0, 70, &ack) == XF_RES_OK);
    }

    /* 云台 OTA_ABORT 与查询状态帧 */
    setup_gimbal(&g);
    ota_init_relaxed(&ota, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_gimbal_attach_ota(&g, &ota);
    {
        uint8_t pl[8];
        uint8_t abort_reason = 0;
        xf_put_u32_le(&pl[0], 32);
        xf_put_u32_le(&pl[4], crc);
        XF_CHECK(gsend(&g, XF_CMD_GIMBAL_OTA_BEGIN, 1, pl, 8, 10, &ack) == XF_RES_OK);
        r = gsend(&g, XF_CMD_GIMBAL_OTA_ABORT, 2, &abort_reason, 1, 20, &ack);
        XF_CHECK(r == XF_RES_OK && ack.ack.ack_cmd == XF_CMD_GIMBAL_OTA_ABORT);
        XF_CHECK(ota.state == XF_OTA_STATE_FAILED && ota.result == XF_OTA_RES_ERR_ABORTED);
        XF_CHECK(!xf_ota_is_busy(&ota));
    }
    /* 未挂接 OTA 模块时 UNSUPPORTED */
    setup_gimbal(&g);
    r = gsend(&g, XF_CMD_GIMBAL_OTA_BEGIN, 1, 0, 0, 10, &ack);
    XF_CHECK(r == XF_RES_UNSUPPORTED);
}

/* -------------------- OTA 协议状态机（直接测试） -------------------- */

static xf_result_t ota_send(xf_ota_t *o, uint8_t cmd, const uint8_t *pl, uint8_t len, uint32_t now, xf_ack_reply_t *ack)
{
    xf_frame_t f;
    uint8_t i;
    f.ver = XF_PROTO_VERSION;
    f.cmd = cmd;
    f.seq = 0;
    f.len = len;
    for (i = 0; i < XF_UART_MAX_PAYLOAD; ++i) {
        f.payload[i] = (i < len && pl != 0) ? pl[i] : 0;
    }
    return xf_ota_handle_frame(o, &f, now, ack);
}

static void ota_upload(xf_ota_t *o, const uint8_t *image, uint32_t size, uint32_t version_code,
                       uint32_t crc, uint32_t now, xf_result_t *end_result, xf_ack_reply_t *end_ack)
{
    uint8_t pl[64];
    uint32_t offset = 0;
    xf_ack_reply_t ack;

    xf_put_u32_le(&pl[0], size);
    xf_put_u32_le(&pl[4], crc);
    (void)ota_send(o, XF_CMD_OTA_BEGIN, pl, 8, now, &ack);
    while (offset < size) {
        uint32_t n = size - offset;
        if (n > 60u) {
            n = 60u;
        }
        if (xf_enc_ota_data(offset, image + offset, (uint8_t)n, pl, (size_t)4 + n)) {
            (void)ota_send(o, XF_CMD_OTA_DATA, pl, (uint8_t)(4 + n), now + 1 + offset / 4, &ack);
        }
        offset += n;
    }
    xf_put_u32_le(pl, version_code);
    *end_result = ota_send(o, XF_CMD_OTA_END, pl, 4, now + 1000, end_ack);
}

void test_ota_protocol(void)
{
    xf_ota_t o;
    uint8_t storage[128];
    uint8_t image[40];
    uint32_t crc;
    uint32_t i;
    xf_ack_reply_t ack;
    xf_result_t r;
    uint8_t pl[64];
    xf_ota_status_t st;

    for (i = 0; i < 40; ++i) {
        image[i] = (uint8_t)(0x5Au ^ (uint8_t)(i * 7u));
    }
    crc = xf_crc32(image, 40);

    /* 正常升级：IDLE -> RECEIVING -> VERIFYING -> READY_TO_APPLY -> APPLYING -> REBOOTING -> DONE */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    XF_CHECK(o.state == XF_OTA_STATE_IDLE && !xf_ota_is_busy(&o));
    ota_upload(&o, image, 40, 0x00030000u, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_OK && ack.expect_ack && ack.ack.result == XF_RES_OK);
    XF_CHECK(o.state == XF_OTA_STATE_REBOOTING);
    XF_CHECK(o.pending_reboot);
    XF_CHECK(o.target_version_code == 0x00030000u);
    XF_CHECK(xf_ota_confirm_reboot(&o, true, 2000));
    XF_CHECK(o.state == XF_OTA_STATE_DONE && o.result == XF_OTA_RES_OK);
    XF_CHECK(o.current_version_code == 0x00030000u);
    xf_ota_build_status(&o, &st);
    XF_CHECK(st.state == XF_OTA_STATE_DONE && st.progress_pct == 100 && st.result == XF_OTA_RES_OK && st.bytes_received == 40);

    /* 回滚：新固件自检失败 -> ROLLBACK，版本保持旧版本 */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    ota_upload(&o, image, 40, 0x00040000u, crc, 0, &r, &ack);
    XF_CHECK(o.state == XF_OTA_STATE_REBOOTING);
    XF_CHECK(!xf_ota_confirm_reboot(&o, false, 3000));
    XF_CHECK(o.state == XF_OTA_STATE_ROLLBACK);
    XF_CHECK(o.result == XF_OTA_RES_ROLLED_BACK);
    XF_CHECK(o.current_version_code == XF_FW_VERSION_CODE);
    XF_CHECK(!xf_ota_confirm_reboot(&o, true, 3010)); /* 非 REBOOTING 状态不可再确认 */

    /* CRC 错误 -> FAILED ERR_CRC，不应用；可重新开始 */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    ota_upload(&o, image, 40, 0x00030000u, crc ^ 0xDEADBEEFu, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.result == XF_RES_FAILED);
    XF_CHECK(ack.ack.detail == XF_OTA_RES_ERR_CRC);
    XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_CRC);
    XF_CHECK(!xf_ota_is_busy(&o));
    XF_CHECK(xf_ota_confirm_reboot(&o, true, 100) == false);

    /* 防回滚：低于当前版本 -> FAILED ERR_VERSION */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    ota_upload(&o, image, 40, 0x00010000u, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_VERSION);
    XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_VERSION);
    XF_CHECK(o.current_version_code == XF_FW_VERSION_CODE);

    /* 同版本允许（>= 当前） */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    ota_upload(&o, image, 40, XF_FW_VERSION_CODE, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_OK && o.state == XF_OTA_STATE_REBOOTING);

    /* 写入被动槽失败 -> ERR_FLASH */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_ota_set_apply_hook(&o, apply_fail, 0);
    ota_upload(&o, image, 40, 0x00030000u, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_FLASH);
    XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_FLASH);

    /* OTA_BEGIN 参数校验：size=0 / 超上限 / 存储不足 -> REJECTED_RANGE ERR_SIZE */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_put_u32_le(&pl[0], 0);
    xf_put_u32_le(&pl[4], crc);
    r = ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 10, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE && ack.ack.detail == XF_OTA_RES_ERR_SIZE);
    xf_put_u32_le(&pl[0], 129);
    r = ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 11, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE && ack.ack.detail == XF_OTA_RES_ERR_SIZE);
    xf_put_u32_le(&pl[0], 40);
    r = ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 12, &ack);
    XF_CHECK(r == XF_RES_OK && o.state == XF_OTA_STATE_RECEIVING);

    /* 进行中再次 BEGIN -> BUSY */
    r = ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 13, &ack);
    XF_CHECK(r == XF_RES_BUSY && ack.ack.result == XF_RES_BUSY && ack.ack.detail == XF_OTA_RES_ERR_BUSY);

    /* 偏移错乱 -> REJECTED_RANGE ERR_OFFSET，会话继续；超长 -> ERR_SIZE */
    {
        uint8_t chunk[4] = { 1, 2, 3, 4 };
        XF_CHECK(xf_enc_ota_data(4, chunk, 4, pl, 8));
        r = ota_send(&o, XF_CMD_OTA_DATA, pl, 8, 14, &ack);
        XF_CHECK(r == XF_RES_REJECTED_RANGE && ack.expect_ack && ack.ack.detail == XF_OTA_RES_ERR_OFFSET);
        XF_CHECK(o.state == XF_OTA_STATE_RECEIVING && o.bytes_received == 0);
        /* 错误偏移仍不移动 bytes_received；正确偏移继续 */
        XF_CHECK(xf_enc_ota_data(0, image, 40, pl, 44));
        r = ota_send(&o, XF_CMD_OTA_DATA, pl, 44, 15, &ack);
        XF_CHECK(r == XF_RES_OK && !ack.expect_ack && o.bytes_received == 40);
        /* 已收满后再发数据 -> ERR_SIZE */
        XF_CHECK(xf_enc_ota_data(40, chunk, 4, pl, 8));
        r = ota_send(&o, XF_CMD_OTA_DATA, pl, 8, 16, &ack);
        XF_CHECK(r == XF_RES_REJECTED_RANGE && ack.ack.detail == XF_OTA_RES_ERR_SIZE);
        /* 未发 END 时收到非预期命令 */
        r = ota_send(&o, XF_CMD_SET_CONFIG, pl, 5, 17, &ack);
        XF_CHECK(r == XF_RES_UNSUPPORTED);
    }

    /* 超时：OTA_DATA 间隔 > 5000ms -> FAILED ERR_TIMEOUT */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_put_u32_le(&pl[0], 40);
    xf_put_u32_le(&pl[4], crc);
    XF_CHECK(ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 100, &ack) == XF_RES_OK);
    xf_ota_tick(&o, 5100);
    XF_CHECK(o.state == XF_OTA_STATE_RECEIVING); /* 恰好 5000ms 不超时 */
    xf_ota_tick(&o, 5101);
    XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_TIMEOUT);

    /* ABORT：接收中受理；非活动状态拒绝 */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_put_u32_le(&pl[0], 40);
    xf_put_u32_le(&pl[4], crc);
    XF_CHECK(ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 10, &ack) == XF_RES_OK);
    {
        uint8_t reason = 0;
        XF_CHECK(xf_enc_ota_data(0, image, 10, pl, 14));
        XF_CHECK(ota_send(&o, XF_CMD_OTA_DATA, pl, 14, 15, &ack) == XF_RES_OK);
        XF_CHECK(o.progress_pct == 25 && o.bytes_received == 10);
        r = ota_send(&o, XF_CMD_OTA_ABORT, &reason, 1, 20, &ack);
        XF_CHECK(r == XF_RES_OK && ack.ack.ack_cmd == XF_CMD_OTA_ABORT);
        XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_ABORTED);
        XF_CHECK(o.progress_pct == 0 && o.bytes_received == 0); /* abort 后进度重置 */
        r = ota_send(&o, XF_CMD_OTA_ABORT, &reason, 1, 30, &ack);
        XF_CHECK(r == XF_RES_REJECTED_STATE && ack.ack.detail == XF_OTA_RES_ERR_STATE);
    }

    /* END 在非接收态拒绝 */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_put_u32_le(pl, 0x00030000u);
    r = ota_send(&o, XF_CMD_OTA_END, pl, 4, 10, &ack);
    XF_CHECK(r == XF_RES_REJECTED_STATE && ack.ack.detail == XF_OTA_RES_ERR_STATE);

    /* 未收完就 END -> FAILED ERR_SIZE */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_put_u32_le(&pl[0], 40);
    xf_put_u32_le(&pl[4], crc);
    XF_CHECK(ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 10, &ack) == XF_RES_OK);
    xf_put_u32_le(pl, 0x00030000u);
    r = ota_send(&o, XF_CMD_OTA_END, pl, 4, 20, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIZE);
    XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_SIZE);

    /* 断电保护：传输中途重新上电（重新 init）仍运行旧版本，被动槽不生效 */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_put_u32_le(&pl[0], 40);
    xf_put_u32_le(&pl[4], crc);
    XF_CHECK(ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 10, &ack) == XF_RES_OK);
    XF_CHECK(xf_enc_ota_data(0, image, 20, pl, 24));
    XF_CHECK(ota_send(&o, XF_CMD_OTA_DATA, pl, 24, 20, &ack) == XF_RES_OK);
    xf_ota_init(&o, 30, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    XF_CHECK(o.state == XF_OTA_STATE_IDLE && !xf_ota_is_busy(&o));
    XF_CHECK(o.current_version_code == XF_FW_VERSION_CODE);
    XF_CHECK(o.result == XF_OTA_RES_OK);
}

void test_gimbal_pr21_fixes(void)
{
    xf_gimbal_t g;
    xf_ack_reply_t ack;
    xf_result_t r;
    uint32_t t;
    int16_t pan_hold;

    /* ---------- M4：1ms 高频 tick 下小数余数累积（不丢步、不误触归零超时） ---------- */
    xf_gimbal_init(&g, 0);
    xf_gimbal_boot_complete(&g, 0);
    xf_gimbal_tick(&g, 1);
    XF_CHECK(gset_angle(&g, 100, 0, 200, 0, 1, &ack) == XF_RES_OK);
    for (t = 2; t <= 6; ++t) {
        xf_gimbal_tick(&g, t);
    }
    /* 5ms × 200 ddeg/s = 1 ddeg（旧实现 max_step=0 会一直不动） */
    XF_CHECK(g.actual_pan_ddeg == 1);
    for (t = 7; t <= 600; ++t) {
        if (t % 100 == 0) {
            xf_gimbal_note_link_activity(&g, t);
        }
        xf_gimbal_tick(&g, t);
    }
    XF_CHECK(g.actual_pan_ddeg == 100);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);

    /* 归零在 1ms tick + 低速（200 ddeg/s）下应正常到达，而不是超时 */
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_HOME, 0, 0, 0, 601, &ack) == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_HOMING);
    for (t = 602; t <= 1200; ++t) {
        if (t % 100 == 0) {
            xf_gimbal_note_link_activity(&g, t);
        }
        xf_gimbal_tick(&g, t);
    }
    XF_CHECK(g.actual_pan_ddeg == 0);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);
    XF_CHECK(g.last_event.event_code == XF_GEVT_HOME_DONE);

    /* ---------- M5：clear_fault_cause 按位清除；FAULT_LATCHED 下保留 fault_flags 直到 CLEAR_ESTOP ---------- */
    setup_gimbal(&g);
    XF_CHECK(gset_angle(&g, 900, 0, 600, 0, 10, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 20);
    xf_gimbal_report_blocked(&g, 1, 1500, 30);
    XF_CHECK(g.state == XF_GSTATE_BLOCKED_LIMIT);
    /* 一次传入多个原因位 */
    xf_gimbal_clear_fault_cause(&g, (uint8_t)(XF_GCAUSE_BLOCKED | XF_GCAUSE_LIMIT));
    XF_CHECK(g.fault_cause_mask == 0u);
    XF_CHECK((g.fault_flags & (XF_GFAULT_BLOCKED | XF_GFAULT_LIMIT)) == 0u);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);

    setup_gimbal(&g);
    xf_gimbal_report_servo_fault(&g, 1, 0x12, 10);
    XF_CHECK(g.state == XF_GSTATE_FAULT_LATCHED);
    XF_CHECK((g.fault_flags & XF_GFAULT_SERVO) != 0u);
    xf_gimbal_clear_fault_cause(&g, XF_GCAUSE_SERVO);
    XF_CHECK(g.fault_cause_mask == 0u);
    XF_CHECK(g.state == XF_GSTATE_FAULT_LATCHED);
    XF_CHECK((g.fault_flags & XF_GFAULT_SERVO) != 0u); /* 锁存指示保留 */
    XF_CHECK((g.fault_latch_bits & XF_GFAULT_SERVO) != 0u);
    XF_CHECK(xf_gimbal_local_clear_estop(&g, 0xA5, 20) == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);
    XF_CHECK((g.fault_flags & XF_GFAULT_SERVO) == 0u);
    XF_CHECK(g.fault_latch_bits == 0u);

    /* ---------- M10：300ms 失联边界（恰好 300 不触发，301 触发） ---------- */
    setup_gimbal(&g);
    XF_CHECK(gset_angle(&g, 900, 0, 600, 0, 10, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 20);
    xf_gimbal_tick(&g, 310); /* 300ms */
    XF_CHECK(g.state == XF_GSTATE_MOVING);
    XF_CHECK((g.fault_flags & XF_GFAULT_COMM_LOST) == 0u);
    xf_gimbal_tick(&g, 311); /* 301ms */
    XF_CHECK(g.state == XF_GSTATE_LOST_HOLD);
    XF_CHECK(g.last_event.event_code == XF_GEVT_COMM_TIMEOUT && g.last_event.arg == 301);
    XF_CHECK(g.torque_enabled);

    /* ---------- M10：HOMING 中失联 -> LOST_HOLD（不卸力） ---------- */
    setup_gimbal(&g);
    XF_CHECK(gset_angle(&g, 900, 0, 600, 0, 10, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 20);
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_HOME, 0, 0, 0, 30, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 40);
    pan_hold = g.actual_pan_ddeg;
    XF_CHECK(pan_hold > 0);
    xf_gimbal_tick(&g, 331); /* 301ms 无有效指令 */
    XF_CHECK(g.state == XF_GSTATE_LOST_HOLD);
    XF_CHECK(g.actual_pan_ddeg == pan_hold);
    XF_CHECK(g.torque_enabled);
    XF_CHECK(g.last_event.event_code == XF_GEVT_COMM_TIMEOUT && g.last_event.arg == 301);

    /* ---------- 低危：失联超时跨 uint32 回绕 + boot_complete 时间基准 ---------- */
    xf_gimbal_init(&g, 0xFFFFFF00u);
    xf_gimbal_boot_complete(&g, 0xFFFFFF00u);
    XF_CHECK(gset_angle(&g, 900, 0, 600, 0, 0xFFFFFFF0u, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 0x0000011Cu); /* 恰好 300ms */
    XF_CHECK(g.state == XF_GSTATE_MOVING);
    xf_gimbal_tick(&g, 0x0000011Du); /* 301ms */
    XF_CHECK(g.state == XF_GSTATE_LOST_HOLD);
    XF_CHECK(g.last_event.event_code == XF_GEVT_COMM_TIMEOUT && g.last_event.arg == 301);

    xf_gimbal_init(&g, 0);
    xf_gimbal_boot_complete(&g, 5000);
    XF_CHECK(g.last_valid_rx_ms == 5000 && g.last_tick_ms == 5000);
    XF_CHECK(gset_angle(&g, 100, 0, 600, 0, 5000, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 5001);
    XF_CHECK(g.state == XF_GSTATE_MOVING);
    XF_CHECK(g.actual_pan_ddeg == 0); /* 600*1/1000=0，但余数已累积 */
    XF_CHECK(g.pan_step_frac == 600u);
    (void)r;
}

void test_ota_pr21_fixes(void)
{
    xf_ota_t o;
    uint8_t storage[512];
    uint8_t payload[40];
    uint8_t pkg[512];
    uint32_t pkg_len;
    uint32_t crc;
    uint32_t i;
    uint32_t total;
    uint32_t trailer_off;
    xf_ack_reply_t ack;
    xf_result_t r;
    uint8_t pl[64];
    const uint32_t ver300 = 0x00030000u;

    for (i = 0; i < 40; ++i) {
        payload[i] = (uint8_t)(0x5Au ^ (uint8_t)(i * 7u));
    }

    /* ---------- H1：默认 fail-closed（require_sha256/require_signature 均为 true） ---------- */
    pkg_len = make_pkg(pkg, payload, 40, ver300, XF_OTA_SIG_ALG_ED25519, false);
    crc = xf_crc32(pkg, pkg_len);
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    XF_CHECK(o.require_sha256);
    XF_CHECK(o.require_signature);
    XF_CHECK(o.sha256_verify == 0 && o.sig_verify == 0 && o.flash_apply == 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIGNATURE);
    XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_SIGNATURE);

    /* 仅配置 SHA-256 钩子、未配置签名钩子：仍 fail-closed */
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIGNATURE);

    /* 校验通过但 flash_apply==NULL：不得静默放行 */
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_FLASH);
    XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_FLASH);

    /* 完整安全配置：SHA-256 + 签名 + apply 钩子通过 -> REBOOTING */
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_OK && ack.ack.result == XF_RES_OK);
    XF_CHECK(o.state == XF_OTA_STATE_REBOOTING);
    XF_CHECK(xf_ota_confirm_reboot(&o, true, 2000));

    /* SHA-256 校验钩子失败（ctx=0）/ 签名钩子失败（ctx=0） */
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)0);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIGNATURE);

    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)0);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIGNATURE);

    /* 显式仅关闭 SHA-256（测试/原型降级），签名仍必需且通过 */
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, false, 0, 0);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_OK && o.state == XF_OTA_STATE_REBOOTING);

    /* 清单（trailer）格式校验：magic / payload_size / 版本不一致 / sig_alg=NONE */
    trailer_off = pkg_len - XF_OTA_TRAILER_SIZE;

    /* magic 错误 */
    pkg[trailer_off + XF_OTA_TRAILER_OFF_MAGIC] ^= 0xFFu;
    crc = xf_crc32(pkg, pkg_len);
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIGNATURE);

    /* payload_size 错误 */
    pkg_len = make_pkg(pkg, payload, 40, ver300, XF_OTA_SIG_ALG_ED25519, false);
    trailer_off = pkg_len - XF_OTA_TRAILER_SIZE;
    pkg[trailer_off + XF_OTA_TRAILER_OFF_PAYLOAD] ^= 0x01u;
    crc = xf_crc32(pkg, pkg_len);
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIGNATURE);

    /* 清单版本与 OTA_END 提交版本不一致 -> ERR_VERSION */
    pkg_len = make_pkg(pkg, payload, 40, 0x00040000u, XF_OTA_SIG_ALG_ED25519, false);
    crc = xf_crc32(pkg, pkg_len);
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_VERSION);
    XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_VERSION);

    /* sig_alg=NONE 且 require_signature=true -> ERR_SIGNATURE */
    pkg_len = make_pkg(pkg, payload, 40, ver300, XF_OTA_SIG_ALG_NONE, false);
    crc = xf_crc32(pkg, pkg_len);
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIGNATURE);

    /* 摘要被篡改（清单 SHA-256 不匹配） -> ERR_SIGNATURE */
    pkg_len = make_pkg(pkg, payload, 40, ver300, XF_OTA_SIG_ALG_ED25519, true);
    crc = xf_crc32(pkg, pkg_len);
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIGNATURE);

    /* payload 被篡改（CRC 随之重算但摘要不符） -> ERR_SIGNATURE */
    pkg_len = make_pkg(pkg, payload, 40, ver300, XF_OTA_SIG_ALG_ED25519, false);
    pkg[5] ^= 0xFFu;
    crc = xf_crc32(pkg, pkg_len);
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, ver300, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIGNATURE);

    /* 校验开启时镜像长度不足 trailer -> BEGIN 拒收 */
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_put_u32_le(&pl[0], 40);
    xf_put_u32_le(&pl[4], 0);
    r = ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 10, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE && ack.ack.detail == XF_OTA_RES_ERR_SIZE);
    XF_CHECK(o.state == XF_OTA_STATE_IDLE);

    /* ---------- M6：storage==NULL 时 BEGIN 拒收且不置 busy ---------- */
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, 0, 0, 512);
    xf_put_u32_le(&pl[0], 160);
    xf_put_u32_le(&pl[4], 0);
    r = ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 10, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_FLASH);
    XF_CHECK(o.state == XF_OTA_STATE_IDLE && !xf_ota_is_busy(&o));

    /* ---------- H5：image_size=0xFFFFFFFF 与 offset+len 溢出/越界防护 ---------- */
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 0); /* 默认 2MiB */
    xf_put_u32_le(&pl[0], 0xFFFFFFFFu);
    xf_put_u32_le(&pl[4], 0);
    r = ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 10, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE && ack.ack.detail == XF_OTA_RES_ERR_SIZE);
    /* 即使 max_image_size 放宽到 0xFFFFFFFF，仍受被动槽容量约束 */
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 0xFFFFFFFFu);
    r = ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 11, &ack);
    XF_CHECK(r == XF_RES_REJECTED_RANGE && ack.ack.detail == XF_OTA_RES_ERR_SIZE);

    /* 手工构造异常字段：大 offset + 小 storage_cap -> 必须拒绝且不越界写 */
    {
        uint8_t small[32] = { 0 };
        uint8_t chunk[16] = { 0xA5, 0xA5, 0xA5, 0xA5, 0xA5, 0xA5, 0xA5, 0xA5,
                              0xA5, 0xA5, 0xA5, 0xA5, 0xA5, 0xA5, 0xA5, 0xA5 };
        xf_ota_init(&o, 0, XF_FW_VERSION_CODE, small, sizeof(small), 0xFFFFFFFFu);
        xf_ota_set_sha256(&o, false, 0, 0);
        xf_ota_set_signature(&o, false, 0, 0);
        xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
        o.state = XF_OTA_STATE_RECEIVING;
        o.image_size = 0xFFFFFFFFu;
        o.image_crc32 = 0u;
        o.bytes_received = 0xFFFFFFF0u;
        o.running_crc = xf_crc32_init();
        o.storage_cap = 0x10u;
        XF_CHECK(xf_enc_ota_data(0xFFFFFFF0u, chunk, 8, pl, 12));
        r = ota_send(&o, XF_CMD_OTA_DATA, pl, 12, 10, &ack);
        XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_FLASH);
        XF_CHECK(o.state == XF_OTA_STATE_FAILED);
        for (i = 0; i < sizeof(small); ++i) {
            XF_CHECK(small[i] == 0u); /* 未发生越界写 */
        }

        /* chunk_len 超过剩余声明长度（16 > 0xFFFFFFFF-0xFFFFFFF8=7） */
        xf_ota_init(&o, 0, XF_FW_VERSION_CODE, small, sizeof(small), 0xFFFFFFFFu);
        o.state = XF_OTA_STATE_RECEIVING;
        o.image_size = 0xFFFFFFFFu;
        o.bytes_received = 0xFFFFFFF8u;
        o.storage_cap = 0xFFFFFFFFu;
        o.progress_pct = 100u;
        XF_CHECK(xf_enc_ota_data(0xFFFFFFF8u, chunk, 16, pl, 20));
        r = ota_send(&o, XF_CMD_OTA_DATA, pl, 20, 11, &ack);
        XF_CHECK(r == XF_RES_REJECTED_RANGE && ack.ack.detail == XF_OTA_RES_ERR_SIZE);
        XF_CHECK(o.bytes_received == 0xFFFFFFF8u); /* 失败不推进 */
        XF_CHECK(o.progress_pct == 100u);          /* 失败帧不刷新进度/超时 */
        for (i = 0; i < sizeof(small); ++i) {
            XF_CHECK(small[i] == 0u);
        }
    }

    /* ---------- H5：OTA 超时跨 uint32 回绕 ---------- */
    ota_init_relaxed(&o, 0xFFFFFF00u, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_put_u32_le(&pl[0], 40);
    xf_put_u32_le(&pl[4], 0);
    XF_CHECK(ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 0xFFFFFF00u, &ack) == XF_RES_OK);
    total = 0xFFFFFF00u + 5000u; /* 回绕到 0x00001288 */
    xf_ota_tick(&o, total);
    XF_CHECK(o.state == XF_OTA_STATE_RECEIVING); /* 恰好 5000ms */
    xf_ota_tick(&o, total + 1u);
    XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_TIMEOUT);

    /* ---------- API 空指针与错误码 ---------- */
    {
        xf_frame_t f;
        f.ver = XF_PROTO_VERSION;
        f.cmd = XF_CMD_OTA_ABORT;
        f.seq = 0;
        f.len = 1;
        f.payload[0] = 0;
        XF_CHECK(xf_ota_handle_frame(0, &f, 0, &ack) == XF_RES_INVALID_ARG);
        XF_CHECK(xf_ota_handle_frame(&o, 0, 0, &ack) == XF_RES_INVALID_ARG);
        XF_CHECK(!xf_ota_is_busy(0));
        XF_CHECK(!xf_ota_confirm_reboot(0, true, 0));
        xf_ota_tick(0, 10);
        xf_ota_build_status(0, 0);
        xf_ota_init(0, 0, 0, 0, 0, 0);
        xf_ota_set_sha256(0, true, 0, 0);
        xf_ota_set_signature(0, true, 0, 0);
        xf_ota_set_apply_hook(0, 0, 0);
    }
}

void test_gimbal_r2_fixes(void)
{
    xf_gimbal_t g;
    xf_ota_t ota;
    uint8_t storage[128];
    uint8_t pl[64] = { 0 };
    uint8_t chunk[8] = { 1, 2, 3, 4, 5, 6, 7, 8 };
    xf_ack_reply_t ack;
    xf_event_t ev;
    int n_events;
    int saw_ota_result;
    int saw_primary;

    /* ---------- M-R3：BLOCKED 与 LIMIT 独立按位清除 ---------- */
    setup_gimbal(&g);
    XF_CHECK(gset_angle(&g, 900, 0, 600, 0, 10, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 20);
    xf_gimbal_report_blocked(&g, 1, 1500, 30);
    XF_CHECK(g.state == XF_GSTATE_BLOCKED_LIMIT);
    /* 同时置 BLOCKED + LIMIT 两个原因 */
    g.fault_cause_mask |= XF_GCAUSE_LIMIT;
    g.fault_latch_bits |= XF_GFAULT_LIMIT;
    g.fault_flags |= XF_GFAULT_LIMIT;
    /* 先只清 BLOCKED：LIMIT 必须保留，状态仍为 BLOCKED_LIMIT */
    xf_gimbal_clear_fault_cause(&g, XF_GCAUSE_BLOCKED);
    XF_CHECK(g.fault_cause_mask == XF_GCAUSE_LIMIT);
    XF_CHECK((g.fault_flags & XF_GFAULT_BLOCKED) == 0u);
    XF_CHECK((g.fault_flags & XF_GFAULT_LIMIT) != 0u);
    XF_CHECK((g.fault_latch_bits & XF_GFAULT_LIMIT) != 0u);
    XF_CHECK(g.state == XF_GSTATE_BLOCKED_LIMIT);
    /* 再清 LIMIT：全部清除并回到 IDLE_HOLD */
    xf_gimbal_clear_fault_cause(&g, XF_GCAUSE_LIMIT);
    XF_CHECK(g.fault_cause_mask == 0u);
    XF_CHECK((g.fault_flags & (XF_GFAULT_BLOCKED | XF_GFAULT_LIMIT)) == 0u);
    XF_CHECK((g.fault_latch_bits & (XF_GFAULT_BLOCKED | XF_GFAULT_LIMIT)) == 0u);
    XF_CHECK(g.state == XF_GSTATE_IDLE_HOLD);

    /* ---------- L-R3：HOMING 受阻只发一条 HOMING_FAILED(arg=2)，不先发 BLOCKED ---------- */
    setup_gimbal(&g);
    XF_CHECK(gset_angle(&g, 900, 0, 600, 0, 10, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 20);
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_HOME, 0, 0, 0, 30, &ack) == XF_RES_OK);
    xf_gimbal_report_blocked(&g, 2, 900, 35);
    XF_CHECK(g.state == XF_GSTATE_FAULT_LATCHED);
    n_events = 0;
    while (xf_gimbal_pop_event(&g, &ev)) {
        n_events++;
        XF_CHECK(ev.event_code == XF_GEVT_HOMING_FAILED);
        XF_CHECK(ev.detail == 2 && ev.arg == 2);
    }
    XF_CHECK(n_events == 1);
    XF_CHECK(g.last_event.event_code == XF_GEVT_HOMING_FAILED && g.last_event.arg == 2);

    /* ---------- L-R4：换向 / BLOCKED_LIMIT / GIMBAL_HOME 清零步进余数 ---------- */
    /* 换向 */
    setup_gimbal(&g);
    xf_gimbal_tick(&g, 1);
    XF_CHECK(gset_angle(&g, 100, 0, 200, 0, 1, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 2);
    XF_CHECK(g.pan_step_frac == 200u);
    XF_CHECK(gset_angle(&g, -100, 0, 200, 0, 2, &ack) == XF_RES_OK);
    XF_CHECK(g.pan_step_frac == 0u && g.tilt_step_frac == 0u);
    xf_gimbal_tick(&g, 3);
    XF_CHECK(g.pan_step_frac == 200u); /* 新方向从 0 开始累积 */
    XF_CHECK(g.actual_pan_ddeg == 0);

    /* BLOCKED_LIMIT */
    setup_gimbal(&g);
    xf_gimbal_tick(&g, 1);
    XF_CHECK(gset_angle(&g, 900, 0, 200, 0, 1, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 2);
    XF_CHECK(g.pan_step_frac == 200u);
    xf_gimbal_report_blocked(&g, 1, 1000, 3);
    XF_CHECK(g.state == XF_GSTATE_BLOCKED_LIMIT);
    XF_CHECK(g.pan_step_frac == 0u && g.tilt_step_frac == 0u);

    /* GIMBAL_HOME */
    setup_gimbal(&g);
    xf_gimbal_tick(&g, 1);
    XF_CHECK(gset_angle(&g, 100, 0, 200, 0, 1, &ack) == XF_RES_OK);
    xf_gimbal_tick(&g, 2);
    XF_CHECK(g.pan_step_frac == 200u);
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_HOME, 0, 0, 0, 2, &ack) == XF_RES_OK);
    XF_CHECK(g.state == XF_GSTATE_HOMING);
    XF_CHECK(g.pan_step_frac == 0u && g.tilt_step_frac == 0u);

    /* ---------- H-R2：云台物理急停立即中止 OTA 并上报 GIMBAL_OTA_RESULT ---------- */
    setup_gimbal(&g);
    ota_init_relaxed(&ota, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_gimbal_attach_ota(&g, &ota);
    xf_put_u32_le(&pl[0], 64);
    xf_put_u32_le(&pl[4], 0u);
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_OTA_BEGIN, 0, pl, 8, 10, &ack) == XF_RES_OK);
    XF_CHECK(xf_enc_ota_data(0, chunk, 8, pl, 12));
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_OTA_DATA, 0, pl, 12, 20, &ack) == XF_RES_OK);
    XF_CHECK(ota.bytes_received == 8 && ota.progress_pct == 12 && g.ota_busy);
    xf_gimbal_update_physical_estop(&g, true, 30);
    XF_CHECK(g.state == XF_GSTATE_ESTOP_LATCHED);
    XF_CHECK(ota.state == XF_OTA_STATE_FAILED && ota.result == XF_OTA_RES_ERR_ABORTED);
    XF_CHECK(ota.progress_pct == 0 && ota.bytes_received == 0);
    XF_CHECK(ota.running_crc == xf_crc32_init());
    XF_CHECK(!xf_ota_is_busy(&ota) && !g.ota_busy);
    n_events = 0;
    saw_ota_result = 0;
    saw_primary = 0;
    while (xf_gimbal_pop_event(&g, &ev)) {
        n_events++;
        if (ev.event_code == XF_GEVT_OTA_RESULT && ev.detail == XF_OTA_RES_ERR_ABORTED) {
            saw_ota_result = 1;
        }
        if (ev.event_code == XF_GEVT_ESTOP && ev.detail == 1) {
            saw_primary = 1;
        }
    }
    XF_CHECK(n_events == 2);
    XF_CHECK(saw_ota_result && saw_primary);
    XF_CHECK(g.last_event.event_code == XF_GEVT_ESTOP && g.last_event.detail == 1);

    /* ---------- H-R2：云台故障锁存立即中止 OTA ---------- */
    setup_gimbal(&g);
    ota_init_relaxed(&ota, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_gimbal_attach_ota(&g, &ota);
    xf_put_u32_le(&pl[0], 64);
    xf_put_u32_le(&pl[4], 0u);
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_OTA_BEGIN, 0, pl, 8, 10, &ack) == XF_RES_OK);
    XF_CHECK(xf_enc_ota_data(0, chunk, 8, pl, 12));
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_OTA_DATA, 0, pl, 12, 20, &ack) == XF_RES_OK);
    xf_gimbal_report_servo_fault(&g, 1, 0x12, 30);
    XF_CHECK(g.state == XF_GSTATE_FAULT_LATCHED);
    XF_CHECK(ota.state == XF_OTA_STATE_FAILED && ota.result == XF_OTA_RES_ERR_ABORTED);
    XF_CHECK(ota.progress_pct == 0 && ota.bytes_received == 0 && !g.ota_busy);
    saw_ota_result = 0;
    while (xf_gimbal_pop_event(&g, &ev)) {
        if (ev.event_code == XF_GEVT_OTA_RESULT && ev.detail == XF_OTA_RES_ERR_ABORTED) {
            saw_ota_result = 1;
        }
    }
    XF_CHECK(saw_ota_result);

    /* ---------- H-R2：云台 tick 驱动 xf_ota_tick（超时 -> FAILED/ERR_TIMEOUT + 事件） ---------- */
    setup_gimbal(&g);
    ota_init_relaxed(&ota, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 128);
    xf_gimbal_attach_ota(&g, &ota);
    xf_put_u32_le(&pl[0], 64);
    xf_put_u32_le(&pl[4], 0u);
    XF_CHECK(gsend(&g, XF_CMD_GIMBAL_OTA_BEGIN, 0, pl, 8, 10, &ack) == XF_RES_OK);
    XF_CHECK(ota.state == XF_OTA_STATE_RECEIVING && g.ota_busy);
    xf_gimbal_tick(&g, 5100);
    XF_CHECK(ota.state == XF_OTA_STATE_FAILED && ota.result == XF_OTA_RES_ERR_TIMEOUT);
    XF_CHECK(!g.ota_busy && !xf_ota_is_busy(&ota));
    XF_CHECK(g.last_event.event_code == XF_GEVT_OTA_RESULT &&
             g.last_event.detail == XF_OTA_RES_ERR_TIMEOUT);
}

void test_ota_r2_fixes(void)
{
    xf_ota_t o;
    uint8_t storage[512];
    uint8_t payload[40];
    uint8_t pkg[512];
    uint8_t pl[64] = { 0 };
    uint32_t pkg_len;
    uint32_t crc;
    uint32_t trailer_off;
    uint32_t i;
    xf_ack_reply_t ack;
    xf_result_t r;

    for (i = 0; i < 40; ++i) {
        payload[i] = (uint8_t)(0x5Au ^ (uint8_t)(i * 7u));
    }

    /* ---------- H-R2：xf_ota_force_abort 直接测试 ---------- */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    XF_CHECK(!xf_ota_force_abort(&o, 5)); /* IDLE 无会话可中止 */
    XF_CHECK(!xf_ota_force_abort(0, 5));
    xf_put_u32_le(&pl[0], 40);
    xf_put_u32_le(&pl[4], 0u);
    XF_CHECK(ota_send(&o, XF_CMD_OTA_BEGIN, pl, 8, 10, &ack) == XF_RES_OK);
    XF_CHECK(xf_enc_ota_data(0, payload, 10, pl, 14));
    XF_CHECK(ota_send(&o, XF_CMD_OTA_DATA, pl, 14, 15, &ack) == XF_RES_OK);
    XF_CHECK(o.bytes_received == 10 && o.progress_pct == 25);
    XF_CHECK(xf_ota_force_abort(&o, 20));
    XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_ABORTED);
    XF_CHECK(o.progress_pct == 0u && o.bytes_received == 0u);
    XF_CHECK(o.running_crc == xf_crc32_init());
    XF_CHECK(!o.pending_reboot && !xf_ota_is_busy(&o));
    XF_CHECK(!xf_ota_force_abort(&o, 21)); /* 已中止，再次调用无副作用 */

    /* REBOOTING 不可被 force_abort（已有待重启镜像） */
    ota_init_relaxed(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    ota_upload(&o, payload, 40, 0x00030000u, xf_crc32(payload, 40), 0, &r, &ack);
    XF_CHECK(r == XF_RES_OK && o.state == XF_OTA_STATE_REBOOTING);
    XF_CHECK(!xf_ota_force_abort(&o, 100));
    XF_CHECK(o.state == XF_OTA_STATE_REBOOTING);

    /* ---------- M-R2：签名钩子收到完整清单 trailer + fw_version_code，覆盖版本号防篡改 ---------- */
    pkg_len = make_pkg(pkg, payload, 40, 0x00030000u, XF_OTA_SIG_ALG_ED25519, false);
    /* 正常签名包通过（签名覆盖 0.3.0 清单） */
    crc = xf_crc32(pkg, pkg_len);
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, 0x00030000u, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_OK && o.state == XF_OTA_STATE_REBOOTING);

    /* 篡改：把清单 fw_version_code 与 OTA_END 同时改为 0x00050000（>= 当前版本，绕过核心防降级检查），
     * 保留原 0.3.0 的 sha256 与签名；旧回调（仅验 payload 摘要）会误放行，新回调覆盖 trailer 版本 → 拒绝 */
    trailer_off = pkg_len - XF_OTA_TRAILER_SIZE;
    xf_put_u32_le(&pkg[trailer_off + XF_OTA_TRAILER_OFF_FW_VER], 0x00050000u);
    crc = xf_crc32(pkg, pkg_len);
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, 0x00050000u, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIGNATURE);
    XF_CHECK(o.state == XF_OTA_STATE_FAILED && o.result == XF_OTA_RES_ERR_SIGNATURE);

    /* 篡改清单 magic 时同样由核心/钩子拒绝（trailer 字段被签名覆盖） */
    pkg_len = make_pkg(pkg, payload, 40, 0x00030000u, XF_OTA_SIG_ALG_ED25519, false);
    trailer_off = pkg_len - XF_OTA_TRAILER_SIZE;
    pkg[trailer_off + XF_OTA_TRAILER_OFF_MAGIC] ^= 0xFFu;
    crc = xf_crc32(pkg, pkg_len);
    xf_ota_init(&o, 0, XF_FW_VERSION_CODE, storage, sizeof(storage), 512);
    xf_ota_set_sha256(&o, true, sha_hook_ok, (void *)1);
    xf_ota_set_signature(&o, true, sig_hook_ok, (void *)1);
    xf_ota_set_apply_hook(&o, ota_apply_ok, 0);
    ota_upload(&o, pkg, pkg_len, 0x00030000u, crc, 0, &r, &ack);
    XF_CHECK(r == XF_RES_FAILED && ack.ack.detail == XF_OTA_RES_ERR_SIGNATURE);
}
