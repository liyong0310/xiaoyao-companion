/*
 * 小药 ESP32 远程开机固件 —— 本地配置示例（空占位模板，契约 v0.2）
 *
 * 使用方法：复制本文件为 config.local.h 并填写本机参数（或改为通过 NVS 烧录）。
 * config.local.h 已被 firmware/.gitignore 忽略，严禁提交真实凭据/密码/证书。
 * 本示例文件仅包含空字符串与占位值，不含任何真实密钥、密码或证书。
 *
 * 参数按主人确认 B9 冻结（ESP32 常电、光耦隔离继电器、主题、QoS1、TLS+鉴权、
 * 冷却 5s、不自动重试、status retained + LWT）；其余占位以真机实测为准
 * （见 firmware/docs/interfaces.md 第 5 节、第 10 节与第 13 节）。
 */
#ifndef XIAOYAO_CONFIG_LOCAL_H
#define XIAOYAO_CONFIG_LOCAL_H

/* ---------- WiFi（本地填写，不入库） ---------- */
#define XIAOYAO_WIFI_SSID          ""
#define XIAOYAO_WIFI_PASSWORD      ""

/* ---------- MQTT Broker（部署/端口/TLS/鉴权待主人确认） ---------- */
#define XIAOYAO_MQTT_HOST          ""     /* 例如局域网 broker 地址，本地填写 */
#define XIAOYAO_MQTT_PORT          8883   /* TLS 端口占位；非 TLS 常见 1883，待确认 */
#define XIAOYAO_MQTT_USE_TLS       1      /* 1=启用 TLS（建议），0=仅可信局域网明文 */
#define XIAOYAO_MQTT_USERNAME      ""
#define XIAOYAO_MQTT_PASSWORD      ""     /* 仅本地填写；不要提交 */
#define XIAOYAO_MQTT_CA_CERT_PATH  ""     /* 本地 CA 证书路径占位；证书文件不入库 */

/* ---------- MQTT 主题（待主人确认；多设备可加设备 ID 前缀） ---------- */
#define XIAOYAO_MQTT_TOPIC_CMD     "xiaoyao/power"
#define XIAOYAO_MQTT_TOPIC_STATUS  "xiaoyao/power/status"

/* ---------- 电源键脉冲与防抖（500~1000ms，待主板确认） ---------- */
#define XIAOYAO_DEFAULT_PULSE_MS   800
#define XIAOYAO_MIN_PULSE_MS       500
#define XIAOYAO_MAX_PULSE_MS       1000
#define XIAOYAO_MIN_INTERVAL_MS    5000   /* 最小脉冲间隔（冷却/防连按），从脉冲结束时起算，待确认 */
#define XIAOYAO_RELAY_DEBOUNCE_MS  20     /* 继电器控制抖动/去抖占位，待硬件确认 */

/* ---------- 重试（默认 0；仅本地确认的驱动故障可配 1 次，待确认） ---------- */
#define XIAOYAO_POWER_RETRY_MAX    0      /* 允许 0 或 1 */

/* ---------- 固件版本（v0.2，B12 版本上报） ---------- */
#define XIAOYAO_FW_VERSION         "0.2.0"
#define XIAOYAO_PROTOCOL_VER       2

/* ---------- OTA（v0.2 仅设计，默认关闭；见契约第 10.4 节） ---------- */
#define XIAOYAO_OTA_ENABLED        0      /* 1=启用 MQTT OTA（需授权升级端 ACL 与双分区） */

#endif /* XIAOYAO_CONFIG_LOCAL_H */
