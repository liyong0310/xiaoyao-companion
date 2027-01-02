// 小药固件 —— 运行编译到 wasm32 的 C 单元测试（无宿主机 gcc 时回退方案）
// 用法：node firmware/tests/run_wasm_tests.mjs firmware/tests/build/xf_tests.wasm
import fs from "node:fs";

const file = process.argv[2];
if (!file) {
  console.error("usage: node run_wasm_tests.mjs <tests.wasm>");
  process.exit(2);
}
const bytes = fs.readFileSync(file);
const { instance } = await WebAssembly.instantiate(bytes, {});
const exp = instance.exports;
const failed = exp.xf_run_tests();
const total = exp.xf_test_total();
const ptr = exp.xf_test_failed_text();
const len = exp.xf_test_failed_text_len();
const mem = new Uint8Array(exp.memory.buffer, ptr, len);
const text = new TextDecoder("utf-8").decode(mem);
process.stdout.write(text);
if (!Number.isInteger(total) || total <= 0 || !Number.isInteger(failed) || failed < 0 || failed > total) {
  console.error(`ERROR: invalid test counts (total=${total}, failed=${failed})`);
  process.exit(2);
}
console.log(`tests: ${total} checks, ${failed} failed`);
if (failed === 0) {
  console.log("ALL TESTS PASSED");
}
process.exit(failed === 0 ? 0 : 1);
