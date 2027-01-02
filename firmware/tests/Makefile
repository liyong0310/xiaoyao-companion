# 小药固件 —— 平台无关 C 核心宿主机单元测试
#
# 用法（需要 gcc / clang 等宿主机 C 编译器）：
#   make -C firmware/tests test     # 编译并运行全部单元测试
#   make -C firmware/tests clean
# 无宿主机编译器时可用 python firmware/tests/run_tests.py（自动回退 wasm + Node）。
# 产物输出到 build/（已被 firmware/.gitignore 忽略，不提交）。

CC ?= cc
CFLAGS ?= -std=c99 -Wall -Wextra -Werror -O2 -I../core -I.
BUILD_DIR ?= build

# Windows（cmd/PowerShell 下的 nmake/mingw32-make）与 POSIX（GNU make）兼容
ifeq ($(OS),Windows_NT)
MKDIR_BUILD = if not exist "$(BUILD_DIR)" mkdir "$(BUILD_DIR)"
RM_BUILD = if exist "$(BUILD_DIR)" rmdir /s /q "$(BUILD_DIR)"
EXE = .exe
RUN_BIN = $(subst /,\,$(BIN))
else
MKDIR_BUILD = mkdir -p "$(BUILD_DIR)"
RM_BUILD = rm -rf "$(BUILD_DIR)"
EXE =
RUN_BIN = $(BIN)
endif

CORE_SRC = ../core/crc16.c ../core/protocol.c ../core/safety.c ../core/gimbal.c ../core/ota.c
TEST_SRC = test_protocol.c test_safety.c test_gimbal_ota.c test_runner.c
SRC = $(CORE_SRC) $(TEST_SRC)
HDR = ../core/crc16.h ../core/protocol.h ../core/safety.h ../core/gimbal.h ../core/ota.h test_framework.h
BIN = $(BUILD_DIR)/xf_tests$(EXE)

.PHONY: all test clean

all: $(BIN)

$(BIN): $(SRC) $(HDR)
	@$(MKDIR_BUILD)
	$(CC) $(CFLAGS) $(SRC) -o $(BIN)

test: $(BIN)
	$(RUN_BIN)

clean:
	@$(RM_BUILD)
