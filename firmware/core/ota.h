/*
 * 小药机器人固件 —— 平台无关 C 核心：OTA 协议状态机（MCU）
 *
 * 契约：firmware/docs/interfaces.md v0.2 第 10 节。
 * 本期实现协议/流程的核心状态机（宿主机可测）；真实的 Flash 写入、签名验证、
 * bootloader 双分区与回滚由 MCU 选型后接入（钩子见下）。
 *
 * 安全设计要点：
 *  - 仅允许在静止安全态（底盘 SAFE / 云台 IDLE_HOLD）开始升级；
 *  - 只写入被动槽（storage 指向备用分区），不覆盖当前运行固件；
 *  - 整包 CRC-32/ISO-HDLC 校验 + 可选签名校验钩子 + 版本防回滚；
 *  - 断电/超时/校验失败不切换启动槽；新固件启动后须在确认窗口内自检通过，
 *    否则 bootloader 回滚旧槽（ota_confirm_reboot(false) -> ROLLBACK）。
 */
#ifndef XF_OTA_H
#define XF_OTA_H

#include "protocol.h"

#ifdef __cplusplus
extern "C" {
#endif

#define XF_OTA_MAX_IMAGE_SIZE_DEFAULT (2u * 1024u * 1024u) /* 占位 2 MiB，待 MCU Flash 选型 */
#define XF_OTA_DATA_TIMEOUT_MS         5000u              /* 占位：OTA_DATA 间隔超时自动失败 */

typedef bool (*xf_ota_sig_verify_fn)(const uint8_t *image, uint32_t size, void *ctx);
typedef bool (*xf_ota_flash_apply_fn)(const uint8_t *image, uint32_t size, void *ctx);

typedef struct {
    uint8_t state;            /* xf_ota_state_t */
    uint8_t result;           /* xf_ota_result_t */
    uint8_t progress_pct;     /* 0..100 */
    uint32_t image_size;
    uint32_t image_crc32;
    uint32_t bytes_received;
    uint32_t running_crc;     /* CRC-32 运行态（未 final） */
    uint32_t current_version_code;
    uint32_t target_version_code;
    uint32_t min_version_code; /* 防回滚下限，默认为 current_version_code */
    uint32_t last_activity_ms;
    uint32_t timeout_ms;
    uint32_t max_image_size;
    uint8_t *storage;         /* 被动槽缓冲区（宿主机测试/真实实现映射到备用 Flash 分区） */
    uint32_t storage_cap;
    bool require_signature;
    xf_ota_sig_verify_fn sig_verify;
    void *sig_ctx;
    xf_ota_flash_apply_fn flash_apply;
    void *flash_ctx;
    bool pending_reboot;
} xf_ota_t;

void xf_ota_init(xf_ota_t *o, uint32_t now_ms, uint32_t current_version_code,
                 uint8_t *storage, uint32_t storage_cap, uint32_t max_image_size);

void xf_ota_set_signature(xf_ota_t *o, bool required, xf_ota_sig_verify_fn fn, void *ctx);
void xf_ota_set_apply_hook(xf_ota_t *o, xf_ota_flash_apply_fn fn, void *ctx);

bool xf_ota_is_busy(const xf_ota_t *o);
void xf_ota_tick(xf_ota_t *o, uint32_t now_ms);

/*
 * 处理 OTA 帧（底盘 CMD 0x0A..0x0D 或云台 CMD 0x1A..0x1D；两者载荷相同）。
 * 成功/错误按契约填 *ack（OTA_DATA 成功时 expect_ack=false，出错时返回 ACK）。
 */
xf_result_t xf_ota_handle_frame(xf_ota_t *o, const xf_frame_t *f, uint32_t now_ms, xf_ack_reply_t *ack);

/*
 * 新固件重启后的自检确认：
 *  - new_firmware_ok=true  -> DONE，接受新版本；
 *  - new_firmware_ok=false -> ROLLBACK，回滚旧版本（result=ROLLED_BACK）。
 * 返回 true 表示新固件被确认，false 表示已回滚。
 */
bool xf_ota_confirm_reboot(xf_ota_t *o, bool new_firmware_ok, uint32_t now_ms);

void xf_ota_build_status(const xf_ota_t *o, xf_ota_status_t *out);

#ifdef __cplusplus
}
#endif

#endif /* XF_OTA_H */
