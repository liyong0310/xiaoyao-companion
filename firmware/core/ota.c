/*
 * 小药机器人固件 —— 平台无关 C 核心：OTA 协议状态机实现
 */
#include "ota.h"
#include "crc16.h"

static void ota_copy(uint8_t *dst, const uint8_t *src, uint32_t n)
{
    uint32_t i;
    for (i = 0; i < n; ++i) {
        dst[i] = src[i];
    }
}

static void ota_set_state(xf_ota_t *o, uint8_t state, uint8_t result)
{
    o->state = state;
    o->result = result;
}

static bool ota_is_active_state(uint8_t state)
{
    return state == XF_OTA_STATE_RECEIVING || state == XF_OTA_STATE_VERIFYING ||
           state == XF_OTA_STATE_READY_TO_APPLY || state == XF_OTA_STATE_APPLYING ||
           state == XF_OTA_STATE_REBOOTING;
}

static uint8_t ota_normalize_cmd(uint8_t cmd)
{
    if (cmd >= XF_CMD_GIMBAL_OTA_BEGIN && cmd <= XF_CMD_GIMBAL_OTA_ABORT) {
        return (uint8_t)(cmd - 0x10u); /* 0x1A..0x1D -> 0x0A..0x0D */
    }
    return cmd;
}

static void ota_set_ack(xf_ack_reply_t *ack, uint8_t ack_cmd, uint8_t result, uint16_t detail)
{
    if (ack == 0) {
        return;
    }
    ack->expect_ack = true;
    ack->ack.ack_cmd = ack_cmd;
    ack->ack.result = result;
    ack->ack.detail = detail;
}

void xf_ota_init(xf_ota_t *o, uint32_t now_ms, uint32_t current_version_code,
                 uint8_t *storage, uint32_t storage_cap, uint32_t max_image_size)
{
    uint32_t i;
    uint8_t *raw;
    if (o == 0) {
        return;
    }
    raw = (uint8_t *)o;
    for (i = 0; i < (uint32_t)sizeof(*o); ++i) {
        raw[i] = 0;
    }
    o->state = XF_OTA_STATE_IDLE;
    o->result = XF_OTA_RES_OK;
    o->progress_pct = 0;
    o->current_version_code = current_version_code;
    o->min_version_code = current_version_code;
    o->last_activity_ms = now_ms;
    o->timeout_ms = XF_OTA_DATA_TIMEOUT_MS;
    o->max_image_size = (max_image_size == 0u) ? XF_OTA_MAX_IMAGE_SIZE_DEFAULT : max_image_size;
    o->storage = storage;
    o->storage_cap = storage_cap;
    /* fail-closed 默认值：未显式配置校验钩子/关闭校验前，任何镜像都无法通过 OTA_END */
    o->require_sha256 = true;
    o->require_signature = true;
}

void xf_ota_set_sha256(xf_ota_t *o, bool required, xf_ota_sha256_verify_fn fn, void *ctx)
{
    if (o == 0) {
        return;
    }
    o->require_sha256 = required;
    o->sha256_verify = fn;
    o->sha256_ctx = ctx;
}

void xf_ota_set_signature(xf_ota_t *o, bool required, xf_ota_sig_verify_fn fn, void *ctx)
{
    if (o == 0) {
        return;
    }
    o->require_signature = required;
    o->sig_verify = fn;
    o->sig_ctx = ctx;
}

void xf_ota_set_apply_hook(xf_ota_t *o, xf_ota_flash_apply_fn fn, void *ctx)
{
    if (o == 0) {
        return;
    }
    o->flash_apply = fn;
    o->flash_ctx = ctx;
}

bool xf_ota_is_busy(const xf_ota_t *o)
{
    if (o == 0) {
        return false;
    }
    return ota_is_active_state(o->state);
}

void xf_ota_tick(xf_ota_t *o, uint32_t now_ms)
{
    if (o == 0) {
        return;
    }
    if (o->state == XF_OTA_STATE_RECEIVING) {
        if ((uint32_t)(now_ms - o->last_activity_ms) > o->timeout_ms) {
            ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_TIMEOUT);
        }
    }
}

bool xf_ota_force_abort(xf_ota_t *o, uint32_t now_ms)
{
    if (o == 0) {
        return false;
    }
    if (o->state != XF_OTA_STATE_RECEIVING && o->state != XF_OTA_STATE_VERIFYING &&
        o->state != XF_OTA_STATE_READY_TO_APPLY) {
        return false;
    }
    ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_ABORTED);
    o->pending_reboot = false;
    o->progress_pct = 0u;
    o->bytes_received = 0u;
    o->running_crc = xf_crc32_init();
    o->last_activity_ms = now_ms;
    return true;
}

static xf_result_t ota_handle_begin(xf_ota_t *o, const xf_frame_t *f, uint32_t now_ms, xf_ack_reply_t *ack)
{
    xf_ota_begin_t m;
    if (!xf_dec_ota_begin(f->payload, f->len, &m)) {
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_RANGE, XF_OTA_RES_ERR_SIZE);
        return XF_RES_REJECTED_RANGE;
    }
    if (xf_ota_is_busy(o)) {
        ota_set_ack(ack, f->cmd, XF_RES_BUSY, XF_OTA_RES_ERR_BUSY);
        return XF_RES_BUSY;
    }
    if (o->storage == 0 || o->storage_cap == 0u) {
        /* 无被动槽可用：拒收且不得置 busy */
        ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_FLASH);
        return XF_RES_FAILED;
    }
    if (m.image_size == 0u || m.image_size > o->max_image_size ||
        m.image_size > o->storage_cap) {
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_RANGE, XF_OTA_RES_ERR_SIZE);
        return XF_RES_REJECTED_RANGE;
    }
    if ((o->require_sha256 || o->require_signature) && m.image_size <= XF_OTA_TRAILER_SIZE) {
        /* 要求校验时必须包含 112 字节清单尾部且至少 1 字节 payload */
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_RANGE, XF_OTA_RES_ERR_SIZE);
        return XF_RES_REJECTED_RANGE;
    }
    o->image_size = m.image_size;
    o->image_crc32 = m.image_crc32;
    o->bytes_received = 0u;
    o->running_crc = xf_crc32_init();
    o->progress_pct = 0u;
    o->target_version_code = 0u;
    o->last_activity_ms = now_ms;
    o->pending_reboot = false;
    ota_set_state(o, XF_OTA_STATE_RECEIVING, XF_OTA_RES_OK);
    ota_set_ack(ack, f->cmd, XF_RES_OK, 0u);
    return XF_RES_OK;
}

static xf_result_t ota_handle_data(xf_ota_t *o, const xf_frame_t *f, uint32_t now_ms, xf_ack_reply_t *ack)
{
    uint32_t offset;
    const uint8_t *chunk;
    uint8_t chunk_len;
    uint32_t remaining;

    if (!xf_dec_ota_data(f->payload, f->len, &offset, &chunk, &chunk_len)) {
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_RANGE, XF_OTA_RES_ERR_SIZE);
        return XF_RES_REJECTED_RANGE;
    }
    if (o->state != XF_OTA_STATE_RECEIVING) {
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_STATE, XF_OTA_RES_ERR_STATE);
        return XF_RES_REJECTED_STATE;
    }
    if (chunk_len == 0u) {
        /* 防御：空数据块既不写入也不刷新超时 */
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_RANGE, XF_OTA_RES_ERR_SIZE);
        return XF_RES_REJECTED_RANGE;
    }
    if (offset != o->bytes_received) {
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_RANGE, XF_OTA_RES_ERR_OFFSET);
        return XF_RES_REJECTED_RANGE;
    }
    if (o->bytes_received > o->image_size ||
        (uint32_t)chunk_len > (o->image_size - o->bytes_received)) {
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_RANGE, XF_OTA_RES_ERR_SIZE);
        return XF_RES_REJECTED_RANGE;
    }
    if (o->storage == 0 || offset > o->storage_cap ||
        (uint32_t)chunk_len > (o->storage_cap - offset)) {
        /* 使用减法判断上界，避免 offset + chunk_len 的 uint32 回绕绕过检查 */
        ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_FLASH);
        ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_FLASH);
        return XF_RES_FAILED;
    }
    ota_copy(&o->storage[offset], chunk, (uint32_t)chunk_len);
    o->running_crc = xf_crc32_update(o->running_crc, chunk, (size_t)chunk_len);
    o->bytes_received += (uint32_t)chunk_len;
    remaining = o->image_size - o->bytes_received;
    if (remaining == 0u) {
        o->progress_pct = 100u;
    } else {
        o->progress_pct = (uint8_t)(((uint64_t)o->bytes_received * 100u) / (uint64_t)o->image_size);
    }
    o->last_activity_ms = now_ms;
    if (ack != 0) {
        ack->expect_ack = false;
    }
    return XF_RES_OK;
}

static xf_result_t ota_handle_end(xf_ota_t *o, const xf_frame_t *f, uint32_t now_ms, xf_ack_reply_t *ack)
{
    xf_ota_end_t m;
    uint32_t crc;

    if (!xf_dec_ota_end(f->payload, f->len, &m)) {
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_RANGE, XF_OTA_RES_ERR_SIZE);
        return XF_RES_REJECTED_RANGE;
    }
    if (o->state != XF_OTA_STATE_RECEIVING) {
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_STATE, XF_OTA_RES_ERR_STATE);
        return XF_RES_REJECTED_STATE;
    }
    o->last_activity_ms = now_ms;

    if (o->bytes_received != o->image_size) {
        ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_SIZE);
        ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_SIZE);
        return XF_RES_FAILED;
    }

    ota_set_state(o, XF_OTA_STATE_VERIFYING, XF_OTA_RES_OK);
    crc = xf_crc32_final(o->running_crc);
    if (crc != o->image_crc32) {
        ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_CRC);
        ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_CRC);
        return XF_RES_FAILED;
    }
    if (m.fw_version_code < o->min_version_code) {
        /* 防回滚：拒绝低于当前/下限的版本 */
        ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_VERSION);
        ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_VERSION);
        return XF_RES_FAILED;
    }
    if (o->require_sha256 || o->require_signature) {
        const uint8_t *trailer;
        const uint8_t *payload;
        uint32_t payload_size;
        uint32_t trailer_magic;
        uint32_t trailer_version_code;
        uint32_t trailer_payload_size;
        uint8_t trailer_version;
        uint8_t hash_alg;
        uint8_t sig_alg;
        uint8_t reserved;

        if (o->image_size <= XF_OTA_TRAILER_SIZE) {
            ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_SIGNATURE);
            ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_SIGNATURE);
            return XF_RES_FAILED;
        }
        payload = o->storage;
        payload_size = o->image_size - XF_OTA_TRAILER_SIZE;
        trailer = o->storage + payload_size;
        trailer_magic = xf_get_u32_le(&trailer[XF_OTA_TRAILER_OFF_MAGIC]);
        trailer_version = trailer[XF_OTA_TRAILER_OFF_VERSION];
        hash_alg = trailer[XF_OTA_TRAILER_OFF_HASH_ALG];
        sig_alg = trailer[XF_OTA_TRAILER_OFF_SIG_ALG];
        reserved = trailer[XF_OTA_TRAILER_OFF_RESERVED];
        trailer_version_code = xf_get_u32_le(&trailer[XF_OTA_TRAILER_OFF_FW_VER]);
        trailer_payload_size = xf_get_u32_le(&trailer[XF_OTA_TRAILER_OFF_PAYLOAD]);

        if (trailer_magic != XF_OTA_TRAILER_MAGIC || trailer_version != XF_OTA_TRAILER_VERSION ||
            reserved != 0u || trailer_payload_size != payload_size ||
            hash_alg != XF_OTA_HASH_ALG_SHA256 ||
            (sig_alg != XF_OTA_SIG_ALG_NONE && sig_alg != XF_OTA_SIG_ALG_ED25519 &&
             sig_alg != XF_OTA_SIG_ALG_ECDSA_P256)) {
            ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_SIGNATURE);
            ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_SIGNATURE);
            return XF_RES_FAILED;
        }
        if (trailer_version_code != m.fw_version_code) {
            /* 清单版本与 OTA_END 提交版本不一致 */
            ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_VERSION);
            ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_VERSION);
            return XF_RES_FAILED;
        }
        if (o->require_signature && sig_alg == XF_OTA_SIG_ALG_NONE) {
            ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_SIGNATURE);
            ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_SIGNATURE);
            return XF_RES_FAILED;
        }
        if (o->sha256_verify != 0) {
            if (!o->sha256_verify(payload, payload_size, &trailer[XF_OTA_TRAILER_OFF_SHA256], o->sha256_ctx)) {
                ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_SIGNATURE);
                ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_SIGNATURE);
                return XF_RES_FAILED;
            }
        } else if (o->require_sha256) {
            ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_SIGNATURE);
            ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_SIGNATURE);
            return XF_RES_FAILED;
        }
        if (o->sig_verify != 0) {
            if (!o->sig_verify(payload, payload_size, trailer, m.fw_version_code,
                               sig_alg, o->sig_ctx)) {
                ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_SIGNATURE);
                ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_SIGNATURE);
                return XF_RES_FAILED;
            }
        } else if (o->require_signature) {
            ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_SIGNATURE);
            ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_SIGNATURE);
            return XF_RES_FAILED;
        }
    }

    ota_set_state(o, XF_OTA_STATE_READY_TO_APPLY, XF_OTA_RES_OK);
    ota_set_state(o, XF_OTA_STATE_APPLYING, XF_OTA_RES_OK);
    if (o->flash_apply == 0) {
        /* 生产构建必须提供被动槽写入实现：缺失即拒绝，不静默放行 */
        ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_FLASH);
        ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_FLASH);
        return XF_RES_FAILED;
    }
    if (!o->flash_apply(o->storage, o->image_size, o->flash_ctx)) {
        ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_FLASH);
        ota_set_ack(ack, f->cmd, XF_RES_FAILED, XF_OTA_RES_ERR_FLASH);
        return XF_RES_FAILED;
    }
    o->target_version_code = m.fw_version_code;
    o->progress_pct = 100u;
    o->pending_reboot = true;
    ota_set_state(o, XF_OTA_STATE_REBOOTING, XF_OTA_RES_OK);
    ota_set_ack(ack, f->cmd, XF_RES_OK, 0u);
    return XF_RES_OK;
}

static xf_result_t ota_handle_abort(xf_ota_t *o, const xf_frame_t *f, xf_ack_reply_t *ack)
{
    xf_ota_abort_t m;
    if (!xf_dec_ota_abort(f->payload, f->len, &m)) {
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_RANGE, XF_OTA_RES_ERR_SIZE);
        return XF_RES_REJECTED_RANGE;
    }
    (void)m;
    if (o->state != XF_OTA_STATE_RECEIVING && o->state != XF_OTA_STATE_VERIFYING &&
        o->state != XF_OTA_STATE_READY_TO_APPLY) {
        ota_set_ack(ack, f->cmd, XF_RES_REJECTED_STATE, XF_OTA_RES_ERR_STATE);
        return XF_RES_REJECTED_STATE;
    }
    ota_set_state(o, XF_OTA_STATE_FAILED, XF_OTA_RES_ERR_ABORTED);
    o->pending_reboot = false;
    /* 中止后清空进度与接收计数，状态回报不残留半截进度 */
    o->progress_pct = 0u;
    o->bytes_received = 0u;
    o->running_crc = xf_crc32_init();
    ota_set_ack(ack, f->cmd, XF_RES_OK, 0u);
    return XF_RES_OK;
}

xf_result_t xf_ota_handle_frame(xf_ota_t *o, const xf_frame_t *f, uint32_t now_ms, xf_ack_reply_t *ack)
{
    uint8_t cmd;
    if (ack != 0) {
        ack->expect_ack = false;
        ack->ack.ack_cmd = 0;
        ack->ack.result = 0;
        ack->ack.detail = 0;
    }
    if (o == 0 || f == 0) {
        return XF_RES_INVALID_ARG;
    }
    cmd = ota_normalize_cmd(f->cmd);
    switch (cmd) {
    case XF_CMD_OTA_BEGIN:
        return ota_handle_begin(o, f, now_ms, ack);
    case XF_CMD_OTA_DATA:
        return ota_handle_data(o, f, now_ms, ack);
    case XF_CMD_OTA_END:
        return ota_handle_end(o, f, now_ms, ack);
    case XF_CMD_OTA_ABORT:
        return ota_handle_abort(o, f, ack);
    default:
        ota_set_ack(ack, f->cmd, XF_RES_UNSUPPORTED, XF_OTA_RES_ERR_UNSUPPORTED);
        return XF_RES_UNSUPPORTED;
    }
}

bool xf_ota_confirm_reboot(xf_ota_t *o, bool new_firmware_ok, uint32_t now_ms)
{
    if (o == 0 || o->state != XF_OTA_STATE_REBOOTING) {
        return false;
    }
    o->last_activity_ms = now_ms;
    o->pending_reboot = false;
    if (new_firmware_ok) {
        o->current_version_code = o->target_version_code;
        o->min_version_code = o->target_version_code;
        ota_set_state(o, XF_OTA_STATE_DONE, XF_OTA_RES_OK);
        return true;
    }
    ota_set_state(o, XF_OTA_STATE_ROLLBACK, XF_OTA_RES_ROLLED_BACK);
    return false;
}

void xf_ota_build_status(const xf_ota_t *o, xf_ota_status_t *out)
{
    if (o == 0 || out == 0) {
        return;
    }
    out->state = o->state;
    out->progress_pct = o->progress_pct;
    out->result = o->result;
    out->reserved = 0u;
    out->bytes_received = o->bytes_received;
}
