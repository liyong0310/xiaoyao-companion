/*
 * 小药固件 —— 宿主机单元测试：极简测试框架（不依赖 libc/stdio，可编译到 wasm 运行）
 */
#ifndef XF_TEST_FRAMEWORK_H
#define XF_TEST_FRAMEWORK_H

#include <stdint.h>

void xf_test_begin_suite(const char *name);
void xf_test_record(int ok, const char *name, const char *file, int line);
int xf_run_tests(void);
int xf_test_total(void);
int xf_test_failed(void);
const char *xf_test_failed_text(void);
unsigned int xf_test_failed_text_len(void);

#define XF_CHECK(cond) xf_test_record((cond) ? 1 : 0, #cond, __FILE__, __LINE__)
#define XF_CHECK_MSG(cond, msg) xf_test_record((cond) ? 1 : 0, (msg), __FILE__, __LINE__)

/* 各测试套件入口 */
void test_crc_and_uart_frames(void);
void test_can_and_messages(void);
void test_protocol_errors(void);
void test_safety_state_machine(void);
void test_safety_limits_and_config(void);
void test_safety_actions_and_watchdog(void);
void test_safety_invalid_and_obstacles(void);
void test_safety_ota_bridge(void);
void test_gimbal_state_machine(void);
void test_gimbal_lost_and_estop(void);
void test_gimbal_faults_and_ota(void);
void test_ota_protocol(void);
void test_safety_pr21_fixes(void);
void test_gimbal_pr21_fixes(void);
void test_ota_pr21_fixes(void);
void test_safety_r2_fixes(void);
void test_gimbal_r2_fixes(void);
void test_ota_r2_fixes(void);

#endif /* XF_TEST_FRAMEWORK_H */
