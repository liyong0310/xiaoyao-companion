/*
 * 小药机器人固件 —— 平台无关 C 核心：CRC 实现（CRC-16/CCITT-FALSE 与 CRC-32/ISO-HDLC）
 */
#include "crc16.h"

uint16_t xf_crc16_ccitt_false(const uint8_t *data, size_t len)
{
    uint16_t crc = 0xFFFFu;
    size_t i;
    int bit;

    if (data == 0 && len > 0u) {
        return crc; /* 防御：非法输入返回初值，不访问空指针 */
    }
    for (i = 0; i < len; ++i) {
        crc ^= (uint16_t)((uint16_t)data[i] << 8);
        for (bit = 0; bit < 8; ++bit) {
            if (crc & 0x8000u) {
                crc = (uint16_t)((uint16_t)(crc << 1) ^ 0x1021u);
            } else {
                crc = (uint16_t)(crc << 1);
            }
        }
    }
    return crc;
}

uint32_t xf_crc32_init(void)
{
    return 0xFFFFFFFFu;
}

uint32_t xf_crc32_update(uint32_t state, const uint8_t *data, size_t len)
{
    uint32_t crc = state;
    size_t i;
    int bit;

    if (data == 0 && len > 0u) {
        return crc; /* 防御：非法输入不访问空指针，保持状态不变 */
    }
    for (i = 0; i < len; ++i) {
        crc ^= (uint32_t)data[i];
        for (bit = 0; bit < 8; ++bit) {
            if (crc & 1u) {
                crc = (crc >> 1) ^ 0xEDB88320u;
            } else {
                crc >>= 1;
            }
        }
    }
    return crc;
}

uint32_t xf_crc32_final(uint32_t state)
{
    return state ^ 0xFFFFFFFFu;
}

uint32_t xf_crc32(const uint8_t *data, size_t len)
{
    return xf_crc32_final(xf_crc32_update(xf_crc32_init(), data, len));
}
