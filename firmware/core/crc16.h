/*
 * 小药机器人固件 —— 平台无关 C 核心：CRC 实现
 *
 * 标准 C99，不依赖第三方库、不依赖硬件。
 * 契约：firmware/docs/interfaces.md v0.2 第 3.2 节（CRC-16/CCITT-FALSE，高字节在前）
 *      以及第 10 节 OTA（CRC-32/ISO-HDLC，即 zlib crc32）。
 */
#ifndef XF_CRC16_H
#define XF_CRC16_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/*
 * CRC-16/CCITT-FALSE（保持不变，v0.2 冻结）：
 *   poly   = 0x1021
 *   init   = 0xFFFF
 *   refin  = false
 *   refout = false
 *   xorout = 0x0000
 * 覆盖 UART 帧的 VER..PAYLOAD；链路上高字节在前（big-endian）。
 */
uint16_t xf_crc16_ccitt_false(const uint8_t *data, size_t len);

/*
 * CRC-32/ISO-HDLC（IEEE 802.3 / zlib 同一算法），用于 OTA 镜像完整性校验：
 *   poly(reflected) = 0xEDB88320
 *   init   = 0xFFFFFFFF
 *   refin  = true
 *   refout = true
 *   xorout = 0xFFFFFFFF
 * 用法：state = xf_crc32_init(); state = xf_crc32_update(state, data, len);
 *       crc   = xf_crc32_final(state);
 */
uint32_t xf_crc32_init(void);
uint32_t xf_crc32_update(uint32_t state, const uint8_t *data, size_t len);
uint32_t xf_crc32_final(uint32_t state);
uint32_t xf_crc32(const uint8_t *data, size_t len);

#ifdef __cplusplus
}
#endif

#endif /* XF_CRC16_H */
