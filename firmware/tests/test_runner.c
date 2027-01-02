/*
 * 小药固件 —— 宿主机单元测试入口与结果记录
 *
 * 原生构建（gcc/clang/make）：带 main()，打印每个失败项与汇总。
 * wasm 构建（clang --target=wasm32 -nostdlib + Node）：导出 xf_run_tests 等，
 * 由 tests/run_wasm_tests.mjs 读取失败文本。
 */
#include "test_framework.h"
#include "protocol.h"
#include "safety.h"
#include "gimbal.h"
#include "ota.h"

#include <stddef.h>

#ifndef XF_WASM
#include <stdio.h>
#endif

#ifdef XF_WASM
/* freestanding wasm 无 libc：提供编译器可能生成的最小内存函数（配合 -fno-builtin 编译） */
void *memcpy(void *dst, const void *src, size_t n)
{
    unsigned char *d = (unsigned char *)dst;
    const unsigned char *s = (const unsigned char *)src;
    size_t i;
    for (i = 0; i < n; ++i) {
        d[i] = s[i];
    }
    return dst;
}

void *memset(void *dst, int c, size_t n)
{
    unsigned char *d = (unsigned char *)dst;
    size_t i;
    for (i = 0; i < n; ++i) {
        d[i] = (unsigned char)c;
    }
    return dst;
}

void *memmove(void *dst, const void *src, size_t n)
{
    unsigned char *d = (unsigned char *)dst;
    const unsigned char *s = (const unsigned char *)src;
    size_t i;
    if (d < s) {
        for (i = 0; i < n; ++i) {
            d[i] = s[i];
        }
    } else {
        for (i = n; i > 0; --i) {
            d[i - 1] = s[i - 1];
        }
    }
    return dst;
}

int memcmp(const void *a, const void *b, size_t n)
{
    const unsigned char *pa = (const unsigned char *)a;
    const unsigned char *pb = (const unsigned char *)b;
    size_t i;
    for (i = 0; i < n; ++i) {
        if (pa[i] != pb[i]) {
            return (int)pa[i] - (int)pb[i];
        }
    }
    return 0;
}
#endif

static int g_total = 0;
static int g_failed = 0;
static const char *g_suite = "";
static char g_failed_text[8192];
static unsigned int g_failed_len = 0;

static void append_str(const char *s)
{
    while (*s != '\0' && g_failed_len + 1u < (unsigned int)sizeof(g_failed_text)) {
        g_failed_text[g_failed_len++] = *s++;
    }
    g_failed_text[g_failed_len] = '\0';
}

static void append_uint(unsigned int v)
{
    char buf[16];
    int n = 0;
    if (v == 0u) {
        append_str("0");
        return;
    }
    while (v > 0u && n < 15) {
        buf[n++] = (char)('0' + (v % 10u));
        v /= 10u;
    }
    while (n > 0) {
        char c[2];
        c[0] = buf[--n];
        c[1] = '\0';
        append_str(c);
    }
}

void xf_test_begin_suite(const char *name)
{
    g_suite = name;
}

void xf_test_record(int ok, const char *name, const char *file, int line)
{
    g_total++;
    if (ok) {
        return;
    }
    g_failed++;
    append_str("FAIL [");
    append_str(g_suite != 0 ? g_suite : "?");
    append_str("] ");
    append_str(file);
    append_str(":");
    append_uint((unsigned int)line);
    append_str("  ");
    append_str(name);
    append_str("\n");
#ifndef XF_WASM
    printf("FAIL [%s] %s:%d  %s\n", g_suite != 0 ? g_suite : "?", file, line, name);
#endif
}

static void run_suite(const char *name, void (*fn)(void))
{
    xf_test_begin_suite(name);
    fn();
}

int xf_run_tests(void)
{
    g_total = 0;
    g_failed = 0;
    g_failed_len = 0;
    g_failed_text[0] = '\0';
    g_suite = "";

    run_suite("crc+uart", test_crc_and_uart_frames);
    run_suite("can+msg", test_can_and_messages);
    run_suite("proto-err", test_protocol_errors);
    run_suite("safety-fsm", test_safety_state_machine);
    run_suite("safety-limit", test_safety_limits_and_config);
    run_suite("safety-action", test_safety_actions_and_watchdog);
    run_suite("safety-invalid", test_safety_invalid_and_obstacles);
    run_suite("safety-ota", test_safety_ota_bridge);
    run_suite("gimbal-fsm", test_gimbal_state_machine);
    run_suite("gimbal-estop", test_gimbal_lost_and_estop);
    run_suite("gimbal-ota", test_gimbal_faults_and_ota);
    run_suite("ota", test_ota_protocol);
    run_suite("safety-pr21", test_safety_pr21_fixes);
    run_suite("gimbal-pr21", test_gimbal_pr21_fixes);
    run_suite("ota-pr21", test_ota_pr21_fixes);
    run_suite("safety-r2", test_safety_r2_fixes);
    run_suite("gimbal-r2", test_gimbal_r2_fixes);
    run_suite("ota-r2", test_ota_r2_fixes);

    return g_failed;
}

int xf_test_total(void)
{
    return g_total;
}

int xf_test_failed(void)
{
    return g_failed;
}

const char *xf_test_failed_text(void)
{
    return g_failed_text;
}

unsigned int xf_test_failed_text_len(void)
{
    return g_failed_len;
}

#ifndef XF_WASM
int main(void)
{
    int failed = xf_run_tests();
    if (g_total <= 0) {
        printf("ERROR: no test checks executed\n");
        return 2;
    }
    printf("tests: %d checks, %d failed\n", g_total, failed);
    if (failed == 0) {
        printf("ALL TESTS PASSED\n");
    }
    return (failed == 0) ? 0 : 1;
}
#endif
