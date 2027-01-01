#!/usr/bin/env bash
# 本地构建签名 release APK 并生成 GitHub Release 所需的 latest.json。
#
# 用法：
#   bash scripts/build_release_apk.sh [--allow-debug] <versionName> <versionCode> [releaseNotes]
# 示例：
#   bash scripts/build_release_apk.sh 1.0.1 2 "修复若干问题，优化连接稳定性"
#   bash scripts/build_release_apk.sh --allow-debug 1.0.1 2 "仅本地调试"
#
# 说明：
# - 仅本地执行：只调用 flutter build、计算 sha256/size、写入 dist/ 并打印下一步命令；
# - 不会执行 git push、gh release 或任何上传动作；
# - 正式发布必须先在 mobile/android/key.properties 配置正式签名；
# - 缺少 key.properties 时默认直接中止，不构建、不生成 APK/latest.json、不打印 gh release 命令，
#   避免误发 debug 签名包；
# - 仅本地调试可显式传 --allow-debug：会构建 debug 签名的 release APK 并复制到 dist/，
#   但不会生成 latest.json，也不会打印 gh release 命令，严禁上传。
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
用法: bash scripts/build_release_apk.sh [--allow-debug] <versionName> <versionCode> [releaseNotes]
  --allow-debug  仅本地调试：缺少 android/key.properties 时允许构建 debug 签名 APK，
                 但不生成 latest.json、不输出 gh release 命令，严禁发布。
示例:
  bash scripts/build_release_apk.sh 1.0.1 2 "修复若干问题，优化连接稳定性"
USAGE
}

ALLOW_DEBUG=0
POSITIONAL=()
for arg in "$@"; do
  case "$arg" in
    --allow-debug)
      ALLOW_DEBUG=1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    --*)
      echo "错误: 未知参数: $arg" >&2
      usage
      exit 1
      ;;
    *)
      POSITIONAL+=("$arg")
      ;;
  esac
done

if [[ ${#POSITIONAL[@]} -lt 2 || ${#POSITIONAL[@]} -gt 3 ]]; then
  usage
  exit 1
fi

VERSION_NAME="${POSITIONAL[0]}"
VERSION_CODE="${POSITIONAL[1]}"
RELEASE_NOTES="${POSITIONAL[2]:-}"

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

MISSING_KEYSTORE=0
if [[ ! -f "android/key.properties" ]]; then
  MISSING_KEYSTORE=1
  if [[ "$ALLOW_DEBUG" -ne 1 ]]; then
    echo "错误: 未找到 mobile/android/key.properties（正式签名配置）。" >&2
    echo "错误: 已中止，不构建 APK、不生成 latest.json、不输出 gh release 命令；正式发布必须提供正式签名。" >&2
    echo "提示: 仅本地调试可显式传 --allow-debug（不会生成 latest.json 或 Release 命令）。" >&2
    exit 1
  fi
  echo "警告: 已指定 --allow-debug 且缺少 mobile/android/key.properties，将构建 DEBUG 签名 APK，仅用于本地调试。" >&2
  echo "警告: 本次不会生成 latest.json，也不会输出 gh release 命令，严禁上传或发布该 APK。" >&2
fi

FLUTTER_BIN="${FLUTTER_BIN:-flutter}"
if ! command -v "$FLUTTER_BIN" >/dev/null 2>&1; then
  echo "错误: 未找到 flutter（可通过环境变量 FLUTTER_BIN 指定完整路径）" >&2
  exit 1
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

if [[ "$MISSING_KEYSTORE" -eq 1 ]]; then
  echo "==> 构建完成（--allow-debug 本地调试 APK，DEBUG 签名，不可发布）"
  echo "    APK: $APK_DEST"
  echo "    未生成 latest.json，也未输出 gh release create 命令（缺少正式签名 android/key.properties）。"
  exit 0
fi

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

if [[ -z "$RELEASE_NOTES" ]]; then
  NOTES_FOR_SHELL="v${VERSION_NAME}"
else
  NOTES_FOR_SHELL="$RELEASE_NOTES"
fi
# 终端展示用单行命令：换行替换为空格（latest.json 中仍保留原始换行）。
NOTES_FOR_SHELL="${NOTES_FOR_SHELL//$'\r'/ }"
NOTES_FOR_SHELL="${NOTES_FOR_SHELL//$'\n'/ }"
# 终端打印的命令使用单引号安全转义（$、反引号、反斜杠在单引号内均为字面量；
# 内部单引号按 shell 规则转义为 '\''，中文/换行保持原样，复制即可安全执行）。
shell_single_quote() {
  local s="$1"
  printf "'%s'" "${s//\'/\'\\\'\'}"
}
NOTES_QUOTED="$(shell_single_quote "$NOTES_FOR_SHELL")"
TITLE_QUOTED="$(shell_single_quote "v${VERSION_NAME}")"
echo
echo "下一步（由主人确认后在 mobile 目录手动执行，脚本不会自动上传）："
echo "  gh release create v${VERSION_NAME} dist/xiaoyao-mobile-v${VERSION_NAME}.apk dist/latest.json --repo liyong0310/xiaoyao-companion --title ${TITLE_QUOTED} --notes ${NOTES_QUOTED}"
echo "注意：Release tag 必须形如 v${VERSION_NAME} 且不要勾选 prerelease，latest.json 才会被 /releases/latest/download/latest.json 解析。"
