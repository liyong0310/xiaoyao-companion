#!/usr/bin/env bash
# 本地构建签名 release APK 并生成 GitHub Release 所需的 latest.json。
#
# 用法：
#   bash scripts/build_release_apk.sh <versionName> <versionCode> [releaseNotes]
# 示例：
#   bash scripts/build_release_apk.sh 1.0.1 2 "修复若干问题，优化连接稳定性"
#
# 说明：
# - 仅本地执行：只调用 flutter build、计算 sha256/size、写入 dist/ 并打印下一步命令；
# - 不会执行 git push、gh release 或任何上传动作；
# - 前置条件：mobile/android/key.properties（正式签名）必须已配置；缺失时脚本会给出警告
#   且构建产物仅可用于本地调试，不得发布。
set -euo pipefail

if [[ $# -lt 2 || $# -gt 3 ]]; then
  echo "用法: bash scripts/build_release_apk.sh <versionName> <versionCode> [releaseNotes]" >&2
  exit 1
fi

VERSION_NAME="$1"
VERSION_CODE="$2"
RELEASE_NOTES="${3:-}"

if [[ ! "$VERSION_NAME" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "错误: versionName 必须为 x.y.z 形式（如 1.0.1），当前: $VERSION_NAME" >&2
  exit 1
fi
if [[ ! "$VERSION_CODE" =~ ^[1-9][0-9]*$ ]]; then
  echo "错误: versionCode 必须为正整数，当前: $VERSION_CODE" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MOBILE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$MOBILE_DIR"

FLUTTER_BIN="${FLUTTER_BIN:-flutter}"
if ! command -v "$FLUTTER_BIN" >/dev/null 2>&1; then
  echo "错误: 未找到 flutter（可通过环境变量 FLUTTER_BIN 指定完整路径）" >&2
  exit 1
fi

if [[ ! -f "android/key.properties" ]]; then
  echo "警告: 未找到 mobile/android/key.properties，release 构建将回退为 DEBUG 签名！" >&2
  echo "警告: 该 APK 仅可用于本地调试，严禁上传到 GitHub Releases。正式发布请先配置正式签名。" >&2
fi

echo "==> 构建 release APK：versionName=$VERSION_NAME versionCode=$VERSION_CODE"
"$FLUTTER_BIN" build apk --release \
  --build-name="$VERSION_NAME" \
  --build-number="$VERSION_CODE"

APK_SOURCE="build/app/outputs/flutter-apk/app-release.apk"
if [[ ! -f "$APK_SOURCE" ]]; then
  echo "错误: 未找到构建产物 $APK_SOURCE" >&2
  exit 1
fi

DIST_DIR="$MOBILE_DIR/dist"
mkdir -p "$DIST_DIR"
APK_NAME="xiaoyao-mobile-v${VERSION_NAME}.apk"
APK_DEST="$DIST_DIR/$APK_NAME"
cp "$APK_SOURCE" "$APK_DEST"

if command -v sha256sum >/dev/null 2>&1; then
  SHA256="$(sha256sum "$APK_DEST" | awk '{print $1}')"
elif command -v shasum >/dev/null 2>&1; then
  SHA256="$(shasum -a 256 "$APK_DEST" | awk '{print $1}')"
else
  echo "错误: 未找到 sha256sum 或 shasum，无法计算 SHA-256" >&2
  exit 1
fi
SHA256="$(printf '%s' "$SHA256" | tr 'A-F' 'a-f')"
SIZE="$(wc -c < "$APK_DEST" | tr -d '[:space:]')"
PUBLISHED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
APK_URL="https://github.com/liyong0310/xiaoyao-companion/releases/download/v${VERSION_NAME}/${APK_NAME}"

json_escape() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  s="${s//$'\n'/\\n}"
  s="${s//$'\r'/\\r}"
  s="${s//$'\t'/\\t}"
  printf '%s' "$s"
}

NOTES_JSON="$(json_escape "$RELEASE_NOTES")"
LATEST_JSON="$DIST_DIR/latest.json"
cat > "$LATEST_JSON" <<JSON
{
  "versionName": "${VERSION_NAME}",
  "versionCode": ${VERSION_CODE},
  "apkUrl": "${APK_URL}",
  "sha256": "${SHA256}",
  "size": ${SIZE},
  "releaseNotes": "${NOTES_JSON}",
  "publishedAt": "${PUBLISHED_AT}"
}
JSON

echo "==> 构建完成"
echo "    APK:        $APK_DEST"
echo "    清单:       $LATEST_JSON"
echo "    SHA-256:    $SHA256"
echo "    Size:       $SIZE bytes"

NOTES_DISPLAY="$RELEASE_NOTES"
if [[ -z "$NOTES_DISPLAY" ]]; then
  NOTES_DISPLAY="v${VERSION_NAME}"
fi
# 仅用于终端展示：去除换行并转义双引号，避免打印的命令难以复制。
NOTES_DISPLAY="${NOTES_DISPLAY//$'\n'/ }"
NOTES_DISPLAY="${NOTES_DISPLAY//\"/\\\"}"
echo
echo "下一步（由主人确认后在 mobile 目录手动执行，脚本不会自动上传）："
echo "  gh release create v${VERSION_NAME} dist/xiaoyao-mobile-v${VERSION_NAME}.apk dist/latest.json --repo liyong0310/xiaoyao-companion --title \"v${VERSION_NAME}\" --notes \"${NOTES_DISPLAY}\""
echo "注意：Release tag 必须形如 v${VERSION_NAME} 且不要勾选 prerelease，latest.json 才会被 /releases/latest/download/latest.json 解析。"
