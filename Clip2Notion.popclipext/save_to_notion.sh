#!/bin/bash
# ═══════════════════════════════════════════════════════════════
# Clip2Notion - PopClip Extension Shell Wrapper
# ═══════════════════════════════════════════════════════════════
# 버전: 2.0.0
# 설명: 선택한 텍스트를 Notion 데이터베이스에 저장
#
# 주요 기능:
#   - 첫 실행 시 Python 패키지 자동 설치
#   - macOS 알림으로 설치 진행 상황 표시
#   - 시스템 클립보드 직접 접근 (크기 제한 없음)
#
# 의존성:
#   - Python 3.11+
#   - Node.js 18+ (npx)
#   - pip 패키지: aiohttp, python-dotenv, markdownify, mcp
# ═══════════════════════════════════════════════════════════════

# 로그 파일 (디버깅용)
LOG_FILE="/tmp/clip2notion.log"
echo "==============================" >> "$LOG_FILE"
echo "$(date): PopClip Script Started" >> "$LOG_FILE"

# PATH 설정
export PATH="/opt/homebrew/bin:/usr/local/bin:/opt/anaconda3/bin:$PATH"

# ═══════════════════════════════════════════════════════════════
# 사용자 알림 함수
# ═══════════════════════════════════════════════════════════════
notify() {
    local title="$1"
    local message="$2"
    osascript -e "display notification \"$message\" with title \"$title\""
}

# ═══════════════════════════════════════════════════════════════
# Python 경로 찾기
# ═══════════════════════════════════════════════════════════════
PYTHON_PATH="/opt/anaconda3/bin/python3"
if [ ! -f "$PYTHON_PATH" ]; then
    PYTHON_PATH="/opt/homebrew/bin/python3"
fi
if [ ! -f "$PYTHON_PATH" ]; then
    PYTHON_PATH="/usr/local/bin/python3"
fi
if [ ! -f "$PYTHON_PATH" ]; then
    PYTHON_PATH=$(which python3 2>/dev/null)
fi

# Python 없으면 에러
if [ -z "$PYTHON_PATH" ] || [ ! -f "$PYTHON_PATH" ]; then
    notify "Clip2Notion 오류" "Python3를 찾을 수 없습니다. Python을 설치해주세요."
    echo "$(date): ERROR - Python3 not found" >> "$LOG_FILE"
    exit 1
fi

# pip 경로 찾기
PIP_DIR="$(dirname "$PYTHON_PATH")"
if [ -f "$PIP_DIR/pip3" ]; then
    PIP_CMD="$PIP_DIR/pip3"
elif [ -f "$PIP_DIR/pip" ]; then
    PIP_CMD="$PIP_DIR/pip"
else
    PIP_CMD="$PYTHON_PATH -m pip"
fi

echo "$(date): Python: $PYTHON_PATH, pip: $PIP_CMD" >> "$LOG_FILE"

# ═══════════════════════════════════════════════════════════════
# 첫 실행 시 패키지 자동 설치
# ═══════════════════════════════════════════════════════════════
SETUP_MARKER="$HOME/.clip2notion_setup_done"
REQUIRED_PACKAGES="aiohttp python-dotenv markdownify mcp"

if [ ! -f "$SETUP_MARKER" ]; then
    echo "$(date): 첫 실행 - 패키지 설치 확인 중..." >> "$LOG_FILE"
    notify "Clip2Notion" "첫 실행: 필요한 패키지를 설치합니다..."

    INSTALL_NEEDED=false
    INSTALL_FAILED=false

    # 패키지 설치 확인 및 설치
    for pkg in $REQUIRED_PACKAGES; do
        # 패키지명을 import명으로 변환 (python-dotenv -> dotenv)
        import_name="${pkg//-/_}"
        if [ "$pkg" = "python-dotenv" ]; then
            import_name="dotenv"
        fi

        if ! $PYTHON_PATH -c "import $import_name" 2>/dev/null; then
            INSTALL_NEEDED=true
            echo "$(date): $pkg 설치 중..." >> "$LOG_FILE"
            if ! $PIP_CMD install "$pkg" --quiet 2>&1 >> "$LOG_FILE"; then
                echo "$(date): $pkg 설치 실패" >> "$LOG_FILE"
                INSTALL_FAILED=true
            fi
        fi
    done

    # 설치 결과 확인
    if $PYTHON_PATH -c "import mcp, markdownify, dotenv" 2>/dev/null; then
        touch "$SETUP_MARKER"
        if [ "$INSTALL_NEEDED" = true ]; then
            notify "Clip2Notion" "패키지 설치 완료! 다시 시도해주세요."
            echo "$(date): 패키지 설치 완료" >> "$LOG_FILE"
            exit 0  # 첫 실행은 설치만 하고 종료
        fi
    else
        notify "Clip2Notion 오류" "패키지 설치 실패. 터미널에서 수동 설치가 필요합니다."
        echo "$(date): 패키지 설치 실패 - 수동 설치 필요" >> "$LOG_FILE"
        echo "$(date): 명령어: $PIP_CMD install $REQUIRED_PACKAGES" >> "$LOG_FILE"
        exit 1
    fi
fi

# ═══════════════════════════════════════════════════════════════
# Node.js/npx 확인
# ═══════════════════════════════════════════════════════════════
if ! command -v npx &> /dev/null; then
    notify "Clip2Notion 오류" "Node.js가 필요합니다. 'brew install node' 실행 후 다시 시도하세요."
    echo "$(date): ERROR - npx not found" >> "$LOG_FILE"
    exit 1
fi

# ═══════════════════════════════════════════════════════════════
# 메인 스크립트 실행
# ═══════════════════════════════════════════════════════════════
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SCRIPT_PATH="$SCRIPT_DIR/Clip2Notion.py"

# 클립보드 데이터 크기 확인 (디버깅용)
CLIPBOARD_TEXT_LEN=$(pbpaste 2>/dev/null | wc -c | tr -d ' ')
echo "$(date): Clipboard text length: $CLIPBOARD_TEXT_LEN bytes" >> "$LOG_FILE"

# Python 스크립트 실행
echo "$(date): Executing Python script..." >> "$LOG_FILE"
"$PYTHON_PATH" "$SCRIPT_PATH" \
    --api-key "$POPCLIP_OPTION_NOTIONAPIKEY" \
    --db-id "$POPCLIP_OPTION_NOTIONDBID" 2>&1 >> "$LOG_FILE"
RESULT=$?

if [ $RESULT -ne 0 ]; then
    echo "$(date): Script failed with code: $RESULT" >> "$LOG_FILE"
    # API Key나 DB ID 문제일 가능성 → 설정 UI 표시 (exit code 2)
    if [ -z "$POPCLIP_OPTION_NOTIONAPIKEY" ] || [ -z "$POPCLIP_OPTION_NOTIONDBID" ]; then
        exit 2  # PopClip이 설정 UI 표시
    fi
fi

echo "$(date): Script finished with code: $RESULT" >> "$LOG_FILE"
exit $RESULT
