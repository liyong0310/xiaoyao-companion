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
 *  - **默认 fail-closed**：require_sha256=true、require_signature=true；
 *    未配置对应校验钩子时 OTA_END 必然失败（ERR_SIGNATURE），仅显式调用
 *    xf_ota_set_sha256(false)/xf_ota_set_signature(false) 才可进入降级/测试模式；
 *  - flash_apply==NULL 时 OTA_END 失败（ERR_FLASH）；storage==NULL/容量 0 时 OTA_BEGIN 拒收；
 *  - 整包 CRC-32/ISO-HDLC + SHA-256 + 数字签名（镜像尾部清单，见下）+ 版本防回滚；
 *  - 断电/超时/校验失败不切换启动槽；新固件启动后须在确认窗口内自检通过，
 *    否则 bootloader 回滚旧槽（ota_confirm_reboot(false) -> ROLLBACK）。
 *
 * 镜像包格式（v0.2 冻结；整包 image_size = payload_size + 112）：
 *   [0 .. payload_size-1]                 固件镜像 payload
 *   [payload_size .. payload_size+111]    112 字节清单尾部（小端）：
 *     off 0  uint32 magic          = 0x57465958（字节 "XYFW"）
 *     off 4  uint8  trailer_version= 1
 *     off 5  uint8  hash_alg       = 1 (SHA-256)；payload SHA-256 位于 off 16..47
 *     off 6  uint8  sig_alg        = 0 无 / 1 Ed25519 / 2 ECDSA-P256
 *     off 7  uint8  reserved       = 0
 *     off 8  uint32 fw_version_code（必须等于 OTA_END.fw_version_code）
 *     off 12 uint32 payload_size   （必须等于 image_size - 112）
 *     off 16 uint8  sha256[32]     （对 payload[0..payload_size) 的 SHA-256，由校验钩子比对）
 *     off 48 uint8  signature[64]  （对摘要/清单的签名，算法细节见 Q24；由校验钩子验证）
 */
#ifndef XF_OTA_H
#define XF_OTA_H

#include "protocol.h"

#ifdef __cplusplus
extern "C" {
#endif

#define XF_OTA_MAX_IMAGE_SIZE_DEFAULT (2u * 1024u * 1024u) /* 占位 2 MiB，待 MCU Flash 选型 */
#define XF_OTA_DATA_TIMEOUT_MS         5000u              /* 占位：OTA_DATA 间隔超时自动失败 */

/* 镜像包清单（trailer）常量与字段偏移（v0.2 冻结，见 interfaces.md 第 10.3 节） */
#define XF_OTA_TRAILER_SIZE         112u
#define XF_OTA_TRAILER_MAGIC        0x57465958u /* 小端字节序列：58 59 46 57 ("XYFW") */
#define XF_OTA_TRAILER_VERSION      1u
#define XF_OTA_HASH_ALG_SHA256      1u
#define XF_OTA_SIG_ALG_NONE         0u
#define XF_OTA_SIG_ALG_ED25519      1u
#define XF_OTA_SIG_ALG_ECDSA_P256   2u
#define XF_OTA_SHA256_SIZE          32u
#define XF_OTA_SIGNATURE_SIZE       64u

#define XF_OTA_TRAILER_OFF_MAGIC    0u
#define XF_OTA_TRAILER_OFF_VERSION  4u
#define XF_OTA_TRAILER_OFF_HASH_ALG 5u
#define XF_OTA_TRAILER_OFF_SIG_ALG  6u
#define XF_OTA_TRAILER_OFF_RESERVED 7u
#define XF_OTA_TRAILER_OFF_FW_VER   8u
#define XF_OTA_TRAILER_OFF_PAYLOAD  12u
#define XF_OTA_TRAILER_OFF_SHA256   16u
#define XF_OTA_TRAILER_OFF_SIGNATURE 48u

/* SHA-256 校验钩子：计算 payload 的 SHA-256 并与清单中的 expected_sha256 比对；true=通过 */
typedef bool (*xf_ota_sha256_verify_fn)(const uint8_t *payload, uint32_t payload_size,
                                        const uint8_t expected_sha256[XF_OTA_SHA256_SIZE], void *ctx);
/*
 * 数字签名校验钩子：true=通过（具体算法/公钥管理见 Q24）。
 * 传入完整 payload、完整 112B 清单尾部 trailer 与 OTA_END 的 fw_version_code；
 * 签名校验必须覆盖 trailer[0..47]（含 magic/trailer_version/sig_alg/fw_version_code/
 * payload_size/sha256）以及 payload 摘要，防止仅替换清单版本号绕过防降级（M-R2）。
 */
typedef bool (*xf_ota_sig_verify_fn)(const uint8_t *payload, uint32_t payload_size,
                                     const uint8_t trailer[XF_OTA_TRAILER_SIZE],
                                     uint32_t fw_version_code,
                                     uint8_t sig_alg, void *ctx);
/* 被动槽应用钩子：必须提供（不可为 NULL），否则 OTA_END 返回 FAILED/ERR_FLASH */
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
    bool require_sha256;      /* 默认 true（fail-closed） */
    xf_ota_sha256_verify_fn sha256_verify;
    void *sha256_ctx;
    bool require_signature;   /* 默认 true（fail-closed） */
    xf_ota_sig_verify_fn sig_verify;
    void *sig_ctx;
    xf_ota_flash_apply_fn flash_apply; /* 必须非 NULL */
    void *flash_ctx;
    bool pending_reboot;
} xf_ota_t;

void xf_ota_init(xf_ota_t *o, uint32_t now_ms, uint32_t current_version_code,
                 uint8_t *storage, uint32_t storage_cap, uint32_t max_image_size);

/* 显式配置 SHA-256 / 签名校验策略；默认两者均 required=true 且钩子为 NULL（fail-closed）。
 * 仅测试或明确的原型降级模式可显式传 false 关闭。 */
void xf_ota_set_sha256(xf_ota_t *o, bool required, xf_ota_sha256_verify_fn fn, void *ctx);
void xf_ota_set_signature(xf_ota_t *o, bool required, xf_ota_sig_verify_fn fn, void *ctx);
/* 配置被动槽应用钩子（必须为非 NULL 的有效实现；传 NULL 会在 OTA_END 被拒绝） */
void xf_ota_set_apply_hook(xf_ota_t *o, xf_ota_flash_apply_fn fn, void *ctx);

bool xf_ota_is_busy(const xf_ota_t *o);
void xf_ota_tick(xf_ota_t *o, uint32_t now_ms);

/*
 * 急停/故障强制中止进行中的 OTA（H-R2）：
 *  - 仅 RECEIVING / VERIFYING / READY_TO_APPLY 可中止，切到 FAILED / ERR_ABORTED，
 *    并重置 progress_pct=0、bytes_received=0、running_crc=init、pending_reboot=false；
 *  - 返回 true 表示实际发生了中止（用于上报 OTA_RESULT 事件）；REBOOTING 等状态返回 false。
 */
bool xf_ota_force_abort(xf_ota_t *o, uint32_t now_ms);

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
