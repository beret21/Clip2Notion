"""
═══════════════════════════════════════════════════════════════
Clip2Notion - 선택한 텍스트를 Notion에 저장하는 PopClip Extension
═══════════════════════════════════════════════════════════════
버전: 2.0.0
작성자: beret21
라이선스: MIT

주요 기능:
  - HTML → Markdown → Notion 블록 변환 파이프라인
  - LaTeX 수식 지원 (data-math 속성, $...$ 마커)
  - 코드 블록, 테이블, 리스트, 이미지 변환
  - Notion API 제약 자동 처리 (청킹, 배치 전송)
  - 시스템 클립보드 직접 접근 (크기 제한 없음)

의존성:
  - mcp: Notion MCP 서버 통신
  - markdownify: HTML→Markdown 변환
  - python-dotenv: 환경변수 로드 (개발용)

사용법:
  PopClip Extension으로 실행 (save_to_notion.sh에서 호출)
  또는 터미널에서 직접 실행:
    python Clip2Notion.py --api-key "ntn_xxx" --db-id "xxx"
═══════════════════════════════════════════════════════════════
"""

import asyncio
import os
import json
import re
import subprocess
import argparse
import unicodedata
from dotenv import load_dotenv
import traceback

# MCP 라이브러리
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# HTML 변환기
from markdownify import markdownify as md

# ---------------------------------------------------------
# [1] 환경변수 로드 (개발/테스트 전용)
# ---------------------------------------------------------
# ★ 운영 환경: PopClip extension 설정에서 입력 (macOS Keychain에 암호화 저장)
# ★ 개발 환경: .env 파일에서 로드 (터미널 직접 실행 시 사용)
#
# .env 파일 형식:
#   NOTION_API_KEY=ntn_xxx...
#   NOTION_DB_ID=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
# ---------------------------------------------------------
script_dir = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(script_dir, '.env'))

# 디버깅용 fallback 값 (PopClip 미사용 시)
_ENV_NOTION_TOKEN = os.getenv("NOTION_API_KEY")
_ENV_TARGET_DB_ID = os.getenv("NOTION_DB_ID")

# ==========================================================
# [설정] Notion API 제약 사항 (공식 문서 기준)
# https://developers.notion.com/reference/request-limits
# ==========================================================

# 텍스트 관련 제한
NOTION_MAX_TEXT_LENGTH = 2000       # rich_text content 최대 길이
NOTION_MAX_URL_LENGTH = 2000        # URL 최대 길이
NOTION_MAX_EQUATION_LENGTH = 1000   # equation expression 최대 길이

# 블록 관련 제한
NOTION_MAX_CHILDREN = 100           # 단일 블록의 최대 children 수
NOTION_MAX_BLOCKS_PER_REQUEST = 100  # 단일 요청당 최대 블록 수
NOTION_MAX_NESTING_DEPTH = 2        # 블록 중첩 최대 깊이

# 페이지/DB 관련 제한
NOTION_MAX_PAGE_PROPERTIES = 100    # 페이지당 최대 속성 수
NOTION_MAX_TITLE_LENGTH = 2000      # 제목 최대 길이 (API 기준)

# ==========================================================
# [설정] 애플리케이션 설정
# ==========================================================

# 텍스트 청크 사이즈 (Notion 제한보다 약간 작게)
CHUNK_SIZE = NOTION_MAX_TEXT_LENGTH - 2  # 1998자
# API 전송 배치 사이즈 (안정성을 위해 50으로 조정)
BATCH_SIZE = 50
# 제목 길이 제한 (UI 표시용, 70자)
TITLE_LIMIT = 70


# ---------------------------------------------------------
# [2] Helper: 클립보드 데이터 추출
# ---------------------------------------------------------
def get_clipboard_html():
    """시스템 클립보드에서 HTML 데이터 추출"""
    try:
        cmd = "osascript -e 'the clipboard as «class HTML»'"
        result = subprocess.check_output(cmd, shell=True).decode('utf-8')
        if "«data HTML" not in result:
            return None
        hex_str = result.split('«data HTML')[1].split('»')[0]
        return bytes.fromhex(hex_str).decode('utf-8')
    except Exception:
        return None


def get_clipboard_text():
    """시스템 클립보드에서 텍스트 데이터 추출"""
    try:
        return subprocess.check_output("pbpaste", shell=True).decode('utf-8')
    except Exception:
        return "제목 없음"


def remove_source_links_section(html_content):
    """
    Claude/Gemini 웹페이지의 AI 생성 소스 링크 섹션만 제거합니다.

    목적: data-math 추출을 방해하는 AI 생성 소스 링크만 제거

    주의: 문서 끝의 실제 참조 링크는 보존해야 함!
    - 사용자가 작성한 참조/인용 섹션은 유지
    - AI가 자동 생성한 "출처" 팝업/컨테이너만 제거
    """
    if not html_content:
        return html_content

    original_len = len(html_content)

    # 패턴 1: Claude/Gemini AI의 자동 생성 소스 링크 컨테이너만 제거
    # class에 source-link, citation-link 등 AI 특유의 클래스가 있는 경우만
    # 주의: 일반적인 reference, citation 클래스는 제거하지 않음 (사용자 콘텐츠일 수 있음)
    html_content = re.sub(
        r'<div[^>]*class="[^"]*(?:source-links-container|ai-sources|generated-sources)[^"]*"[^>]*>.*?</div>',
        '',
        html_content,
        flags=re.DOTALL | re.IGNORECASE
    )

    # 패턴 2: data-math와 충돌하는 특정 패턴만 제거
    # AI 소스 링크가 data-math 속성 앞에 붙어서 정규식을 방해하는 경우
    # 예: <a href="...">출처</a><div data-math="...">
    html_content = re.sub(
        r'<a[^>]*>\s*(?:출처|Source)\s*</a>\s*(?=<(?:div|span)[^>]*data-math)',
        '',
        html_content,
        flags=re.DOTALL | re.IGNORECASE
    )

    removed_len = original_len - len(html_content)
    if removed_len > 0:
        print(f"[디버그] AI 소스 링크 제거: {removed_len}자 제거됨")

    return html_content


def extract_datamath_to_dollar(html_content):
    """
    HTML에서 data-math 속성을 추출하여 $...$ 또는 $$...$$ 형식으로 변환합니다.

    Claude/Gemini 웹페이지는 수식을 다음과 같이 저장합니다:
    - 블록 수식: <div class="math-block" data-math="LaTeX 수식">렌더링된 수식</div>
    - 인라인 수식: <span class="math-inline" data-math="LaTeX 수식">렌더링된 수식</span>

    이 함수는 data-math 속성의 LaTeX를 추출하여 마크다운 변환기가 인식할 수 있는
    $...$ (인라인) 또는 $$...$$ (블록) 형식으로 변환합니다.

    ★ 중요: 태그 내부의 렌더링된 텍스트는 완전히 제거합니다 (중복 방지)
    ★ 리팩토링: 정규식 대신 문자열 메서드 사용
    """
    if not html_content:
        return html_content

    # ★★★ 0단계: 소스 링크 섹션 먼저 제거 ★★★
    html_content = remove_source_links_section(html_content)

    converted_count = 0

    def find_and_replace_math_elements(html, tag_name, is_block):
        """data-math 속성을 가진 특정 태그를 찾아서 LaTeX로 변환 (정규식 없이)"""
        nonlocal converted_count
        result = html

        # 태그별로 처리할 위치 정보 수집 (역순 처리를 위해)
        replacements = []
        search_pos = 0
        tag_lower = tag_name.lower()
        open_tag_start = f'<{tag_lower}'
        close_tag = f'</{tag_lower}>'

        while True:
            # 여는 태그 찾기 (대소문자 무시)
            result_lower = result.lower()
            tag_pos = result_lower.find(open_tag_start, search_pos)
            if tag_pos == -1:
                break

            # 태그 속성 끝 (>) 찾기
            tag_end = result.find('>', tag_pos)
            if tag_end == -1:
                search_pos = tag_pos + 1
                continue

            # 태그 문자열 추출
            tag_str = result[tag_pos:tag_end + 1]

            # data-math 속성 찾기
            data_math_pos = tag_str.lower().find('data-math="')
            if data_math_pos == -1:
                # data-math가 없으면 다음 태그로
                search_pos = tag_end + 1
                continue

            # data-math 값 추출
            value_start = data_math_pos + len('data-math="')
            value_end = tag_str.find('"', value_start)
            if value_end == -1:
                search_pos = tag_end + 1
                continue

            latex_expr = tag_str[value_start:value_end]

            # 닫는 태그 찾기 (중첩된 같은 태그를 올바르게 처리)
            # 예: <span data-math="..."><span>내용</span></span>
            #     첫 번째 </span>은 내부 태그, 두 번째가 실제 닫는 태그
            depth = 1
            scan_pos = tag_end + 1
            end_pos = None

            while scan_pos < len(result):
                # 여는 태그 찾기
                next_open = result_lower.find(open_tag_start, scan_pos)
                # 닫는 태그 찾기
                next_close = result_lower.find(close_tag, scan_pos)

                if next_close == -1:
                    # 닫는 태그 없으면 self-closing으로 가정
                    end_pos = tag_end + 1
                    break

                # 여는 태그가 닫는 태그보다 먼저 나오면 depth 증가
                if next_open != -1 and next_open < next_close:
                    # 완전한 태그인지 확인 (태그 이름 다음에 공백이나 >가 와야 함)
                    tag_end_pos = next_open + len(open_tag_start)
                    if tag_end_pos < len(result):
                        after_tag = result[tag_end_pos:tag_end_pos + 1]
                    else:
                        after_tag = ''
                    if after_tag in (' ', '>', '\t', '\n', '/'):
                        depth += 1
                    scan_pos = next_open + 1
                else:
                    # 닫는 태그를 찾음
                    depth -= 1
                    if depth == 0:
                        end_pos = next_close + len(close_tag)
                        break
                    scan_pos = next_close + 1

            if end_pos is None:
                end_pos = tag_end + 1

            # 교체 정보 저장
            replacements.append({
                'start': tag_pos,
                'end': end_pos,
                'latex': latex_expr,
                'is_block': is_block
            })

            search_pos = end_pos

        # 역순으로 교체 (인덱스 변경 방지)
        for repl in reversed(replacements):
            if repl['is_block']:
                replacement = f'\n$${repl["latex"]}$$\n'
            else:
                replacement = f'${repl["latex"]}$'

            result = result[:repl['start']] + replacement + result[repl['end']:]
            converted_count += 1

        return result

    # 블록 수식 (div) 처리
    html_content = find_and_replace_math_elements(html_content, 'div', is_block=True)

    # 인라인 수식 (span) 처리
    html_content = find_and_replace_math_elements(html_content, 'span', is_block=False)

    if converted_count > 0:
        print(f"[디버그] data-math 변환 완료: {converted_count}개 수식 추출")

    return html_content


# ---------------------------------------------------------
# [3] Helper: 마크다운 정제 (정규식 최소화 버전)
# ---------------------------------------------------------
def clean_gemini_markdown(text):
    """마크다운 텍스트 정제 - 정규식 대신 문자열 메서드 사용"""
    if not text:
        return ""

    # ★★★ 0. 수식 블록 보호 (링크 처리 전 임시 치환) ★★★
    import uuid
    equation_placeholders = {}

    def protect_equations(text):
        """수식을 플레이스홀더로 치환하여 보호"""
        result = text
        eq_count = 0

        # 블록 수식 $$...$$ 보호
        while '$$' in result:
            start = result.find('$$')
            if start == -1:
                break
            end = result.find('$$', start + 2)
            if end == -1:
                break
            # 수식 추출
            eq_content = result[start:end + 2]
            placeholder = f"__EQ_BLOCK_{uuid.uuid4().hex[:8]}__"
            equation_placeholders[placeholder] = eq_content
            result = result[:start] + placeholder + result[end + 2:]
            eq_count += 1

        # 인라인 수식 $...$ 보호 ($$가 아닌 단일 $)
        i = 0
        while i < len(result):
            # $ 찾기
            start = result.find('$', i)
            if start == -1:
                break
            # $$ 인지 체크 (이미 처리됨)
            if start + 1 < len(result) and result[start + 1] == '$':
                i = start + 2
                continue
            # 플레이스홀더 내부인지 체크
            if '__EQ_' in result[max(0, start - 20):start]:
                i = start + 1
                continue
            # 닫는 $ 찾기 (같은 줄에서)
            line_end = result.find('\n', start + 1)
            if line_end == -1:
                line_end = len(result)
            end = result.find('$', start + 1, line_end)
            if end == -1 or end == start + 1:
                i = start + 1
                continue
            # $$ 가 아닌지 확인
            if end + 1 < len(result) and result[end + 1] == '$':
                i = end + 2
                continue
            # 수식 추출
            eq_content = result[start:end + 1]
            placeholder = f"__EQ_INLINE_{uuid.uuid4().hex[:8]}__"
            equation_placeholders[placeholder] = eq_content
            result = result[:start] + placeholder + result[end + 1:]
            eq_count += 1
            i = start + len(placeholder)

        return result, eq_count

    text, eq_count = protect_equations(text)
    if eq_count > 0:
        print(f"[디버그] 수식 보호: {eq_count}개 수식 보호됨")

    # 1. 이스케이프 복구 (기본)
    escape_pairs = [
        (r'\|', '|'),
        (r'\*\*', '**'),
        (r'\_', '_'),
        (r'\[', '['),
        (r'\]', ']'),
        (r'\(', '('),
        (r'\)', ')')
    ]
    for old, new in escape_pairs:
        text = text.replace(old, new)

    # 2. 불필요한 텍스트 목록
    remove_texts = [
        '새 창에서 열기', 'Open in new window', 'Open in a new window',
        '원본 보기', 'Source', 'View original', 'View source',
        'Open link', '링크 열기', 'Visit', 'Go to', 'Read more'
    ]

    # 3. 줄 단위로 처리하여 불필요 텍스트 제거
    lines = text.split('\n')
    cleaned_lines = []
    for line in lines:
        stripped = line.strip()
        # 빈 줄은 유지
        if not stripped:
            cleaned_lines.append('')
            continue
        # 불필요 텍스트만 있는 줄 제거
        should_remove = False
        for remove_text in remove_texts:
            if stripped.lower() == remove_text.lower():
                should_remove = True
                break
        if not should_remove:
            cleaned_lines.append(line)

    text = '\n'.join(cleaned_lines)

    # 4. 연속 줄바꿈 정리 (3개 이상 → 2개)
    while '\n\n\n' in text:
        text = text.replace('\n\n\n', '\n\n')

    # 5. 수식 복원
    for placeholder, original in equation_placeholders.items():
        text = text.replace(placeholder, original)

    if equation_placeholders:
        print(f"[디버그] 수식 복원: {len(equation_placeholders)}개 수식 복원됨")

    # 6. 수식 내 이스케이프 복원: markdownify가 _ 를 \_ 로 이스케이프함
    # LaTeX에서 \_ 는 잘못된 구문이므로 _ 로 복원
    # 수식 블록 내에서만 처리
    def fix_latex_escapes(text):
        r"""수식 내 \_ 를 _ 로 복원"""
        result = []
        pos = 0
        text_len = len(text)

        while pos < text_len:
            # 블록 수식 $$ ... $$ 찾기
            if text[pos:pos+2] == '$$':
                end = text.find('$$', pos + 2)
                if end != -1:
                    # 수식 내용에서 \_ → _ 변환
                    eq_content = text[pos+2:end].replace('\\_', '_')
                    result.append('$$')
                    result.append(eq_content)
                    result.append('$$')
                    pos = end + 2
                    continue

            # 인라인 수식 $ ... $ 찾기 ($$가 아닌 경우)
            if text[pos] == '$' and (pos + 1 >= text_len or text[pos+1] != '$'):
                # 앞이 $가 아닌지 확인
                if pos > 0 and text[pos-1] == '$':
                    result.append(text[pos])
                    pos += 1
                    continue

                # 닫는 $ 찾기
                end = pos + 1
                while end < text_len:
                    if text[end] == '$' and (end + 1 >= text_len or text[end+1] != '$'):
                        if text[end-1] != '$':
                            break
                    elif text[end] == '\n':
                        end = -1
                        break
                    end += 1

                if end != -1 and end < text_len:
                    eq_content = text[pos+1:end].replace('\\_', '_')
                    result.append('$')
                    result.append(eq_content)
                    result.append('$')
                    pos = end + 1
                    continue

            result.append(text[pos])
            pos += 1

        return ''.join(result)

    text = fix_latex_escapes(text)

    return text


def extract_page_id(tool_result):
    """Notion API 응답에서 페이지 ID 추출"""
    text_content = str(tool_result)
    pattern = r'[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}'
    match = re.search(pattern, text_content, re.IGNORECASE)
    if match:
        return match.group(0).replace("-", "")
    return None


def supplement_equations_from_text(html_markdown, plain_text):
    """
    HTML 변환 결과에서 누락된 수식을 plain_text에서 보완합니다.

    HTML→마크다운 변환 과정에서 수식이 누락될 수 있으므로
    plain_text에 있는 수식을 추가로 보완합니다.

    ★ 중요: data-math에서 이미 추출된 수식은 건드리지 않음 (중복 방지)

    두 가지 보완 방식 (마커 기반만 사용):
    1. $...$ 인라인 수식: 텍스트 내에서 직접 치환 (단, 이미 존재하면 스킵)
    2. $$...$$ 블록 수식: 컨텍스트 기반으로 위치에 삽입 (단, 이미 존재하면 스킵)

    주의: 수식 기호(∫, ∑ 등)를 직접 감지하지 않음.
          반드시 $...$ 또는 $$...$$ 마커가 있어야만 수식으로 처리.
    """
    if not plain_text:
        return html_markdown

    result = html_markdown

    # ---------------------------------------------------------
    # 헬퍼 함수: 블록 수식 $$...$$ 추출 (정규식 없이)
    # ---------------------------------------------------------
    def extract_block_equations(text):
        """텍스트에서 $$...$$ 블록 수식 추출"""
        equations = set()
        pos = 0
        while True:
            # $$ 시작 찾기
            start = text.find('$$', pos)
            if start == -1:
                break
            # $$ 끝 찾기
            end = text.find('$$', start + 2)
            if end == -1:
                break
            # 수식 내용 추출
            expr = text[start + 2:end].strip()
            if expr:
                equations.add(expr)
            pos = end + 2
        return equations

    # ---------------------------------------------------------
    # 헬퍼 함수: 인라인 수식 $...$ 추출 (정규식 없이)
    # ---------------------------------------------------------
    def extract_inline_equations_with_context(text):
        """텍스트에서 $...$ 인라인 수식과 컨텍스트 추출
        $$는 건너뛰고 단일 $만 처리
        """
        equations = []
        pos = 0
        text_len = len(text)

        while pos < text_len:
            # $ 찾기
            start = text.find('$', pos)
            if start == -1:
                break

            # $$ 블록 수식이면 건너뛰기
            if start + 1 < text_len and text[start + 1] == '$':
                # $$ 끝 찾기
                end_block = text.find('$$', start + 2)
                if end_block != -1:
                    pos = end_block + 2
                else:
                    pos = start + 2
                continue

            # 앞에 $가 있으면 ($$의 일부) 건너뛰기
            if start > 0 and text[start - 1] == '$':
                pos = start + 1
                continue

            # 인라인 수식 끝 $ 찾기 (같은 줄에서)
            end = -1
            search_pos = start + 1
            while search_pos < text_len:
                next_dollar = text.find('$', search_pos)
                if next_dollar == -1:
                    break
                # 줄바꿈이 있으면 인라인 수식이 아님
                if '\n' in text[start + 1:next_dollar]:
                    break
                # $$가 아닌 단일 $인지 확인
                if next_dollar + 1 < text_len and text[next_dollar + 1] == '$':
                    search_pos = next_dollar + 2
                    continue
                # 앞에 $가 있으면 건너뛰기
                if text[next_dollar - 1] == '$':
                    search_pos = next_dollar + 1
                    continue
                end = next_dollar
                break

            if end == -1 or end == start + 1:
                pos = start + 1
                continue

            # 수식 내용 추출
            expr = text[start + 1:end].strip()
            if expr:
                # 컨텍스트 추출
                context_before = text[max(0, start - 30):start]
                context_after = text[end + 1:min(text_len, end + 31)]
                equations.append({
                    'expr': expr,
                    'full': f'${expr}$',
                    'before': context_before,
                    'after': context_after
                })

            pos = end + 1

        return equations

    # ---------------------------------------------------------
    # 헬퍼 함수: 기존 인라인 수식만 추출 (set으로)
    # ---------------------------------------------------------
    def extract_inline_equations_set(text):
        """텍스트에서 $...$ 인라인 수식 표현식만 추출 (set)"""
        equations = set()
        for eq_info in extract_inline_equations_with_context(text):
            equations.add(eq_info['expr'])
        return equations

    # ---------------------------------------------------------
    # 헬퍼 함수: 컨텍스트 기반 위치 찾기 및 삽입
    # ---------------------------------------------------------
    def find_context_and_insert(result_text, before_text, after_text, expr, full_eq):
        """앞뒤 컨텍스트를 사용하여 수식 삽입 위치 찾기"""
        # 방법 1: before_text + expr + after_text 패턴 찾기
        if before_text and after_text:
            # 수식이 마커 없이 남아있는 경우 찾기
            search_start = 0
            while True:
                before_pos = result_text.find(before_text, search_start)
                if before_pos == -1:
                    break
                # before_text 다음에 expr이 있는지 확인 (공백 허용)
                check_start = before_pos + len(before_text)
                check_region = result_text[check_start:check_start + len(expr) + 20]
                expr_pos_in_region = check_region.lstrip().find(expr)
                if expr_pos_in_region != -1 and expr_pos_in_region < 10:
                    # expr 뒤에 after_text 일부가 있는지 확인
                    leading_spaces = len(check_region) - len(check_region.lstrip())
                    actual_expr_start = check_start + leading_spaces + expr_pos_in_region
                    after_check_start = actual_expr_start + len(expr)
                    after_region = result_text[after_check_start:after_check_start + 20]
                    if after_region.lstrip().startswith(after_text[:10]):
                        # 찾음! expr을 full_eq로 교체
                        before_expr = result_text[:actual_expr_start]
                        after_expr = result_text[actual_expr_start + len(expr):]
                        new_result = before_expr + full_eq + after_expr
                        return new_result, True
                search_start = before_pos + 1

        # 방법 2: before_text 바로 뒤에 after_text가 있는 경우 (수식 내용도 사라짐)
        if before_text and after_text:
            search_start = 0
            while True:
                before_pos = result_text.find(before_text, search_start)
                if before_pos == -1:
                    break
                check_start = before_pos + len(before_text)
                check_region = result_text[check_start:check_start + 30]
                if check_region.lstrip().startswith(after_text[:10]):
                    # 수식 삽입
                    insert_pos = check_start
                    new_result = result_text[:insert_pos] + ' ' + full_eq + ' ' + result_text[insert_pos:].lstrip()
                    return new_result, True
                search_start = before_pos + 1

        return result_text, False

    # ★★★ 0단계: 이미 존재하는 수식 수집 (중복 방지 핵심) ★★★
    existing_block_eq = extract_block_equations(result)
    existing_inline_eq = extract_inline_equations_set(result)

    print(f"[디버그] 기존 수식: 블록 {len(existing_block_eq)}개, 인라인 {len(existing_inline_eq)}개")

    # ★★★ 1단계: 인라인 수식 $...$ 보완 (HTML 잘림 시 핵심) ★★★
    inline_equations = extract_inline_equations_with_context(plain_text)

    # 인라인 수식을 결과에 삽입 (이미 존재하지 않는 것만)
    inline_inserted = 0
    for eq in inline_equations:
        # 이미 존재하는 수식은 스킵
        if eq['expr'] in existing_inline_eq:
            continue
        if eq['full'] in result:
            continue

        # 수식 앞뒤 컨텍스트로 위치 찾기
        before_words = eq['before'].split()[-2:] if eq['before'].strip() else []
        after_words = eq['after'].split()[:2] if eq['after'].strip() else []

        if before_words or after_words:
            before_text = ' '.join(before_words) if before_words else ''
            after_text = ' '.join(after_words) if after_words else ''

            result, inserted = find_context_and_insert(
                result, before_text, after_text, eq['expr'], eq['full']
            )
            if inserted:
                inline_inserted += 1
                existing_inline_eq.add(eq['expr'])

    if inline_inserted > 0:
        print(f"[디버그] 인라인 수식 보완: {inline_inserted}개 삽입됨")

    # ★★★ 2단계: 블록 수식 $$...$$ 보완 ★★★
    text_equations = extract_block_equations(plain_text)

    if not text_equations:
        return result

    # ★ 이미 존재하는 수식 제외 (중복 방지)
    missing_equations = text_equations - existing_block_eq

    if not missing_equations:
        print(f"[디버그] 블록 수식: 누락 없음 (모두 존재)")
        return result

    print(f"[디버그] 블록 수식 보완: {len(missing_equations)}개 누락됨")

    # 누락된 수식을 plain_text에서 위치 기반으로 삽입
    for expr in missing_equations:
        eq_full = f'$${expr}$$'

        # plain_text에서 수식 위치 찾기
        eq_pos = plain_text.find(eq_full)
        if eq_pos == -1:
            continue

        # 수식 앞의 컨텍스트
        context_before = plain_text[max(0, eq_pos - 50):eq_pos].strip()
        context_after = plain_text[eq_pos + len(eq_full):eq_pos + len(eq_full) + 50].strip()

        words_before = context_before.split()[-3:] if context_before else []
        words_after = context_after.split()[:3] if context_after else []

        inserted = False

        if words_before:
            search_text = ' '.join(words_before)
            pos = result.find(search_text)
            if pos != -1:
                line_end = result.find('\n', pos + len(search_text))
                if line_end == -1:
                    line_end = len(result)
                result = result[:line_end] + '\n\n' + eq_full + result[line_end:]
                inserted = True

        if not inserted and words_after:
            search_text = ' '.join(words_after)
            pos = result.find(search_text)
            if pos != -1:
                line_start = result.rfind('\n', 0, pos)
                if line_start == -1:
                    line_start = 0
                result = result[:line_start] + '\n' + eq_full + '\n' + result[line_start:]
                inserted = True

        if not inserted:
            result = result + '\n\n' + eq_full

    return result


# ---------------------------------------------------------
# [4] Helper: 고급 Rich Text 파서 (정규식 최소화 버전)
# ---------------------------------------------------------
def parse_rich_text(text_content):
    """마크다운 인라인 요소를 Notion rich_text로 변환 (정규식 없이)"""
    if not text_content:
        return []
    if len(text_content) > CHUNK_SIZE:
        text_content = text_content[:CHUNK_SIZE]

    parts = []
    pos = 0
    text_len = len(text_content)

    def add_plain_text(text):
        """일반 텍스트 추가"""
        if text:
            parts.append({"type": "text", "text": {"content": text}})

    while pos < text_len:
        # 현재 위치에서 특수 문자 찾기
        ch = text_content[pos]

        # [1] 링크: [Text](URL) - ![가 아닌 경우만
        if ch == '[' and (pos == 0 or text_content[pos - 1] != '!'):
            bracket_close = text_content.find(']', pos + 1)
            if bracket_close != -1 and bracket_close + 1 < text_len and text_content[bracket_close + 1] == '(':
                paren_close = text_content.find(')', bracket_close + 2)
                if paren_close != -1:
                    link_text = text_content[pos + 1:bracket_close].strip()
                    link_url = text_content[bracket_close + 2:paren_close].strip()

                    # URL 유효성 검증
                    if link_url.startswith(('http://', 'https://')):
                        if not link_text:
                            link_text = link_url
                        parts.append({
                            "type": "text",
                            "text": {
                                "content": link_text,
                                "link": {"url": link_url}
                            }
                        })
                        pos = paren_close + 1
                        continue
                    else:
                        # 유효하지 않은 URL - 일반 텍스트로
                        add_plain_text(text_content[pos:paren_close + 1])
                        pos = paren_close + 1
                        continue

        # [2] 인라인 수식: $...$  ($$는 블록 수식이므로 제외)
        if ch == '$' and pos + 1 < text_len and text_content[pos + 1] != '$':
            # 같은 줄에서 닫는 $ 찾기
            end_dollar = pos + 1
            while end_dollar < text_len:
                if text_content[end_dollar] == '$':
                    if end_dollar + 1 >= text_len or text_content[end_dollar + 1] != '$':
                        # 유효한 인라인 수식
                        expr = text_content[pos + 1:end_dollar]
                        if expr and '\n' not in expr:
                            parts.append({"type": "equation", "equation": {"expression": expr}})
                            pos = end_dollar + 1
                            break
                    end_dollar += 1
                elif text_content[end_dollar] == '\n':
                    break
                else:
                    end_dollar += 1
            else:
                add_plain_text(ch)
                pos += 1
            if pos > end_dollar or (end_dollar < text_len and text_content[end_dollar] == '$'):
                continue
            add_plain_text(ch)
            pos += 1
            continue

        # [3] 인라인 코드: `...`
        if ch == '`':
            end_backtick = text_content.find('`', pos + 1)
            if end_backtick != -1 and '\n' not in text_content[pos + 1:end_backtick]:
                code_content = text_content[pos + 1:end_backtick]
                if code_content:
                    parts.append({
                        "type": "text",
                        "text": {"content": code_content},
                        "annotations": {"code": True}
                    })
                    pos = end_backtick + 1
                    continue

        # [4] 굵게: **...**
        if ch == '*' and pos + 1 < text_len and text_content[pos + 1] == '*':
            # ** 시작, 닫는 ** 찾기
            end_bold = text_content.find('**', pos + 2)
            if end_bold != -1 and '\n' not in text_content[pos + 2:end_bold]:
                bold_content = text_content[pos + 2:end_bold]
                if bold_content:
                    parts.append({
                        "type": "text",
                        "text": {"content": bold_content},
                        "annotations": {"bold": True}
                    })
                    pos = end_bold + 2
                    continue

        # [5] 이탤릭: *...* (** 제외)
        if ch == '*' and (pos + 1 >= text_len or text_content[pos + 1] != '*'):
            # 단일 * 시작, 닫는 * 찾기 (** 제외)
            search_pos = pos + 1
            while search_pos < text_len:
                if text_content[search_pos] == '*':
                    # ** 가 아닌지 확인
                    if search_pos + 1 >= text_len or text_content[search_pos + 1] != '*':
                        # 앞에 *가 있으면 건너뛰기
                        if search_pos > 0 and text_content[search_pos - 1] == '*':
                            search_pos += 1
                            continue
                        italic_content = text_content[pos + 1:search_pos]
                        if italic_content and '\n' not in italic_content:
                            parts.append({
                                "type": "text",
                                "text": {"content": italic_content},
                                "annotations": {"italic": True}
                            })
                            pos = search_pos + 1
                            break
                    else:
                        # ** 발견, 건너뛰기
                        search_pos += 2
                        continue
                elif text_content[search_pos] == '\n':
                    break
                search_pos += 1
            else:
                add_plain_text(ch)
                pos += 1
            if pos > search_pos or (search_pos < text_len and text_content[search_pos] == '*'):
                continue
            add_plain_text(ch)
            pos += 1
            continue

        # 일반 문자: 다음 특수 문자까지 모아서 처리
        next_special = text_len
        for special_char in ['[', '$', '`', '*']:
            idx = text_content.find(special_char, pos + 1)
            if idx != -1 and idx < next_special:
                next_special = idx

        add_plain_text(text_content[pos:next_special])
        pos = next_special

    # 인접한 plain text 병합
    merged_parts = []
    for part in parts:
        is_plain_text = (
            merged_parts and
            part.get("type") == "text" and
            merged_parts[-1].get("type") == "text" and
            "annotations" not in part and
            "annotations" not in merged_parts[-1] and
            "link" not in part.get("text", {}) and
            "link" not in merged_parts[-1].get("text", {})
        )
        if is_plain_text:
            # 둘 다 plain text, 병합
            merged_parts[-1]["text"]["content"] += part["text"]["content"]
        else:
            merged_parts.append(part)

    return merged_parts if merged_parts else [{"type": "text", "text": {"content": ""}}]


# ---------------------------------------------------------
# [5] Helper: 블록 변환기
# ---------------------------------------------------------
def markdown_to_notion_blocks(markdown_text):
    blocks = []

    # 전처리: 인라인 $$...$$ 블록 수식을 별도 줄로 분리
    # 예: "텍스트$$수식$$텍스트" → "텍스트\n$$수식$$\n텍스트"
    def split_block_equations(text):
        result = []
        for line in text.split('\n'):
            # $$로 시작하는 줄은 이미 블록 수식이므로 그대로 유지
            if line.strip().startswith('$$'):
                result.append(line)
                continue

            # 문장 중간에 $$...$$가 있는 경우 분리
            # 패턴: (앞텍스트)($$수식$$)(뒷텍스트)
            parts = []
            remaining = line
            while '$$' in remaining:
                # 첫 번째 $$ 찾기
                start_idx = remaining.find('$$')
                if start_idx == -1:
                    break

                # 두 번째 $$ 찾기 (닫는 태그)
                end_idx = remaining.find('$$', start_idx + 2)
                if end_idx == -1:
                    break

                # 앞 텍스트가 있으면 추가
                before = remaining[:start_idx].strip()
                if before:
                    parts.append(before)

                # 수식 블록 ($$포함) 추가
                equation = remaining[start_idx:end_idx + 2]
                parts.append(equation)

                # 나머지 처리
                remaining = remaining[end_idx + 2:]

            # 남은 텍스트가 있으면 추가
            remaining = remaining.strip()
            if remaining:
                parts.append(remaining)

            # 분리된 부분들을 결과에 추가
            if parts:
                result.extend(parts)
            else:
                result.append(line)

        return '\n'.join(result)

    markdown_text = split_block_equations(markdown_text)
    lines = markdown_text.split('\n')

    i = 0
    in_code_block = False
    code_content = []
    code_lang = "plain text"

    while i < len(lines):
        line = lines[i]
        stripped_line = line.strip()

        # [Code Block]
        if stripped_line.startswith("```"):
            if in_code_block:
                full_code = "\n".join(code_content)
                code_blocks_to_add = []
                if len(full_code) > CHUNK_SIZE:
                    for k in range(0, len(full_code), CHUNK_SIZE):
                        chunk_content = full_code[k:k+CHUNK_SIZE]
                        code_block = {
                            "object": "block",
                            "type": "code",
                            "code": {
                                "rich_text": [{"text": {"content": chunk_content}}],
                                "language": code_lang
                            }
                        }
                        code_blocks_to_add.append(code_block)
                else:
                    code_block = {
                        "object": "block",
                        "type": "code",
                        "code": {
                            "rich_text": [{"text": {"content": full_code}}],
                            "language": code_lang
                        }
                    }
                    code_blocks_to_add.append(code_block)

                # Nesting: 이전 블록이 리스트면 하위로
                if blocks and blocks[-1]["type"] in ["numbered_list_item", "bulleted_list_item"]:
                    for cb in code_blocks_to_add:
                        blocks[-1][blocks[-1]["type"]].setdefault("children", []).append(cb)
                else:
                    blocks.extend(code_blocks_to_add)

                in_code_block = False
                code_content = []
            else:
                in_code_block = True
                code_lang = stripped_line.replace("```", "") or "python"
            i += 1
            continue

        if in_code_block:
            code_content.append(line)
            i += 1
            continue

        if not stripped_line:
            i += 1
            continue

        # 구분선 체크 (정규식 없이): --- 또는 *** 또는 ___ (3개 이상)
        if stripped_line and all(c in '-*_' for c in stripped_line) and len(stripped_line) >= 3:
            # 같은 문자로만 이루어져 있는지 확인
            first_char = stripped_line[0]
            if all(c == first_char for c in stripped_line):
                blocks.append({"object": "block", "type": "divider", "divider": {}})
                i += 1
                continue

        # [Table Block] - 연속된 테이블 행을 하나의 테이블로 모음
        if stripped_line.startswith("|") and stripped_line.endswith("|"):
            table_rows = []
            table_width = 0
            has_header = False

            # 연속된 테이블 행 수집
            while i < len(lines):
                current_line = lines[i].strip()
                if not (current_line.startswith("|") and current_line.endswith("|")):
                    break

                # 구분선(---) 행은 스킵하고 헤더 있음 표시 (정규식 없이)
                # | --- | :--: | ---: | 같은 형식 체크
                inner = current_line[1:-1]  # | 제거
                is_separator = True
                for cell in inner.split('|'):
                    cell = cell.strip()
                    if not cell:
                        continue
                    # 셀이 -, :, 공백으로만 이루어져 있어야 구분선
                    if not all(c in '-: ' for c in cell):
                        is_separator = False
                        break
                if is_separator and '-' in inner:
                    has_header = True
                    i += 1
                    continue

                # 셀 파싱
                cells = [c.strip() for c in current_line.split('|')[1:-1]]

                # 빈 셀만 있는 행은 스킵
                if not cells or all(c == '' for c in cells):
                    i += 1
                    continue

                if table_width == 0:
                    table_width = len(cells)

                cells_json = [parse_rich_text(c) for c in cells]
                table_rows.append({"type": "table_row", "table_row": {"cells": cells_json}})
                i += 1

            # 테이블 블록 생성 (table_width가 1 이상이고 행이 있을 때만)
            if table_rows and table_width >= 1:
                blocks.append({
                    "object": "block", "type": "table",
                    "table": {
                        "table_width": table_width,
                        "has_column_header": has_header or len(table_rows) > 1,
                        "children": table_rows
                    }
                })
            continue

        # [Block Equation] - 마커 기반 수식 감지 ($ 또는 $$ 마커만 사용)
        # 설계 원칙: 수식은 반드시 $...$ 또는 $$...$$ 마커로 감싸져 있어야 함
        # Unicode 기호(∫, ∑ 등) 감지는 사용하지 않음 - 다양한 수식에 대응 불가능

        # 단일 $ 마커로 감싸진 전체 줄 수식: $수식$
        # (인라인 $...$ 가 텍스트 중간에 있는 경우는 parse_rich_text()에서 처리)
        is_single_dollar_equation = (
            stripped_line.startswith('$') and
            stripped_line.endswith('$') and
            not stripped_line.startswith('$$') and  # $$로 시작하면 아래에서 처리
            len(stripped_line) > 2 and
            stripped_line.count('$') == 2  # 정확히 앞뒤 $만 있어야 함
        )

        if is_single_dollar_equation:
            # $...$ 에서 $ 마커 제거
            expr = stripped_line[1:-1].strip()
            eq_block = {"object": "block", "type": "equation", "equation": {"expression": expr}}
            if blocks and blocks[-1]["type"] in ["numbered_list_item", "bulleted_list_item"]:
                blocks[-1][blocks[-1]["type"]].setdefault("children", []).append(eq_block)
            else:
                blocks.append(eq_block)
            i += 1
            continue

        # [Block Equation] - $$...$$ 수식 블록 처리 (여러 줄 또는 한 줄)
        if stripped_line.startswith("$$"):
            # 한 줄에 완결되는 경우: $$수식$$
            if stripped_line.endswith("$$") and len(stripped_line) > 4:
                expr = stripped_line[2:-2].strip()
                eq_block = {"object": "block", "type": "equation", "equation": {"expression": expr}}
                if blocks and blocks[-1]["type"] in ["numbered_list_item", "bulleted_list_item"]:
                    blocks[-1][blocks[-1]["type"]].setdefault("children", []).append(eq_block)
                else:
                    blocks.append(eq_block)
                i += 1
                continue

            # 여러 줄에 걸친 경우: $$ 로 시작하고 나중에 $$ 로 끝남
            equation_lines = []
            # 첫 줄에서 $$ 제거 후 내용이 있으면 추가
            first_line_content = stripped_line[2:].strip()
            if first_line_content:
                equation_lines.append(first_line_content)
            i += 1

            # $$ 가 나올 때까지 수집
            while i < len(lines):
                eq_line = lines[i].strip()
                if eq_line.endswith("$$"):
                    # 마지막 줄에서 $$ 제거 후 내용이 있으면 추가
                    last_content = eq_line[:-2].strip()
                    if last_content:
                        equation_lines.append(last_content)
                    i += 1
                    break
                else:
                    equation_lines.append(eq_line)
                    i += 1

            expr = "\n".join(equation_lines).strip()
            if expr:
                eq_block = {"object": "block", "type": "equation", "equation": {"expression": expr}}
                if blocks and blocks[-1]["type"] in ["numbered_list_item", "bulleted_list_item"]:
                    blocks[-1][blocks[-1]["type"]].setdefault("children", []).append(eq_block)
                else:
                    blocks.append(eq_block)
            continue

        # [Image Block] - 마크다운 이미지 ![alt](url) 처리 (정규식 없이)
        # Notion API의 external image 블록으로 변환
        image_alt = None
        image_url = None
        if stripped_line.startswith('![') and ')' in stripped_line:
            # ![alt](url) 파싱
            bracket_close = stripped_line.find(']')
            if bracket_close != -1 and stripped_line[bracket_close + 1:bracket_close + 2] == '(':
                paren_close = stripped_line.rfind(')')
                if paren_close == len(stripped_line) - 1:
                    image_alt = stripped_line[2:bracket_close]
                    image_url = stripped_line[bracket_close + 2:paren_close]

        if image_url:
            alt_text = image_alt or ''
            # Base64 데이터 URL은 Notion에서 지원하지 않음 - 스킵
            if image_url.startswith('data:'):
                print(f"[디버그] Base64 이미지 스킵: {alt_text[:30]}...")
                i += 1
                continue
            # 외부 URL 이미지만 Notion 블록으로 변환
            image_block = {
                "object": "block",
                "type": "image",
                "image": {
                    "type": "external",
                    "external": {"url": image_url}
                }
            }
            # 캡션이 있으면 추가
            if alt_text:
                image_block["image"]["caption"] = [{"type": "text", "text": {"content": alt_text}}]
            blocks.append(image_block)
            i += 1
            continue

        if line.startswith("# "):
            h1_block = {
                "object": "block", "type": "heading_1",
                "heading_1": {"rich_text": parse_rich_text(line[2:])}
            }
            blocks.append(h1_block)
        elif line.startswith("## "):
            h2_block = {
                "object": "block", "type": "heading_2",
                "heading_2": {"rich_text": parse_rich_text(line[3:])}
            }
            blocks.append(h2_block)
        elif line.startswith("### "):
            h3_block = {
                "object": "block", "type": "heading_3",
                "heading_3": {"rich_text": parse_rich_text(line[4:])}
            }
            blocks.append(h3_block)
        elif line.startswith("####"):
            content = line.lstrip("#").strip()
            h3_block = {
                "object": "block", "type": "heading_3",
                "heading_3": {"rich_text": parse_rich_text(content)}
            }
            blocks.append(h3_block)

        elif line.strip().startswith("- ") or line.strip().startswith("* "):
            bullet_block = {
                "object": "block", "type": "bulleted_list_item",
                "bulleted_list_item": {"rich_text": parse_rich_text(line.strip()[2:])}
            }
            if blocks and blocks[-1]["type"] == "numbered_list_item":
                blocks[-1]["numbered_list_item"].setdefault("children", []).append(bullet_block)
            else:
                blocks.append(bullet_block)

        # 번호 목록 체크 (정규식 없이): 1. 2. 3. 등
        elif stripped_line and stripped_line[0].isdigit():
            # "숫자." 패턴 찾기
            dot_pos = stripped_line.find('. ')
            if dot_pos != -1 and stripped_line[:dot_pos].isdigit():
                content = stripped_line[dot_pos + 2:]
                num_block = {
                    "object": "block", "type": "numbered_list_item",
                    "numbered_list_item": {"rich_text": parse_rich_text(content)}
                }
                blocks.append(num_block)
            else:
                # 숫자로 시작하지만 번호 목록이 아닌 경우 paragraph로 처리
                p_block = {"object": "block", "type": "paragraph", "paragraph": {"rich_text": parse_rich_text(line)}}
                if blocks and blocks[-1]["type"] in ["numbered_list_item", "bulleted_list_item"]:
                    blocks[-1][blocks[-1]["type"]].setdefault("children", []).append(p_block)
                else:
                    blocks.append(p_block)

        elif stripped_line:
            p_block = {"object": "block", "type": "paragraph", "paragraph": {"rich_text": parse_rich_text(line)}}
            # Nesting Logic
            if blocks and blocks[-1]["type"] in ["numbered_list_item", "bulleted_list_item"]:
                blocks[-1][blocks[-1]["type"]].setdefault("children", []).append(p_block)
            else:
                blocks.append(p_block)

        i += 1

    # ★★★ 후처리: Notion API children 제한 적용 ★★★
    # 전역 상수 NOTION_MAX_CHILDREN (100) 사용
    # 초과 시 "body.children[n].bulleted_list_item.children.length should be ≤ 100" 에러 발생

    def validate_and_fix_block(block, depth=0):
        """단일 블록의 Notion API 제약 사항 검증 및 수정"""
        block_type = block.get("type")

        # 수식 블록: expression 길이 제한
        if block_type == "equation":
            expr = block.get("equation", {}).get("expression", "")
            if len(expr) > NOTION_MAX_EQUATION_LENGTH:
                print(f"[경고] 수식 길이 {len(expr)}자 → {NOTION_MAX_EQUATION_LENGTH}자로 truncate")
                block["equation"]["expression"] = expr[:NOTION_MAX_EQUATION_LENGTH - 3] + "..."

        # rich_text 블록: 텍스트 길이 제한
        if block_type in ["paragraph", "heading_1", "heading_2", "heading_3",
                          "bulleted_list_item", "numbered_list_item", "quote", "callout"]:
            block_data = block.get(block_type, {})
            rich_text = block_data.get("rich_text", [])
            for rt in rich_text:
                if rt.get("type") == "text":
                    content = rt.get("text", {}).get("content", "")
                    if len(content) > NOTION_MAX_TEXT_LENGTH:
                        print(f"[경고] 텍스트 길이 {len(content)}자 → {NOTION_MAX_TEXT_LENGTH}자로 truncate")
                        rt["text"]["content"] = content[:NOTION_MAX_TEXT_LENGTH - 3] + "..."

        return block

    def split_excess_children(block_list, depth=0):
        """블록 리스트를 순회하면서 Notion API 제약 사항 적용"""
        # 중첩 깊이 제한 체크
        if depth > NOTION_MAX_NESTING_DEPTH:
            print(f"[경고] 중첩 깊이 {depth} > {NOTION_MAX_NESTING_DEPTH} → children 평탄화")
            # 깊이 초과 시 children을 형제로 평탄화
            flattened = []
            for block in block_list:
                block = validate_and_fix_block(block, depth)
                block_type = block.get("type")
                if block_type in ["numbered_list_item", "bulleted_list_item", "toggle", "quote"]:
                    block_data = block.get(block_type, {})
                    children = block_data.pop("children", [])
                    flattened.append(block)
                    flattened.extend(children)  # children을 형제로 추가
                else:
                    flattened.append(block)
            return flattened

        result = []
        for block in block_list:
            block = validate_and_fix_block(block, depth)
            block_type = block.get("type")

            # children이 있는 블록 타입 확인
            if block_type in ["numbered_list_item", "bulleted_list_item", "toggle", "quote"]:
                block_data = block.get(block_type, {})
                children = block_data.get("children", [])

                if len(children) > NOTION_MAX_CHILDREN:
                    print(f"[경고] {block_type} 블록의 children이 {len(children)}개 → {NOTION_MAX_CHILDREN}개씩 분할")

                    # 100개씩 새로운 블록으로 분할
                    for chunk_start in range(0, len(children), NOTION_MAX_CHILDREN):
                        chunk_children = children[chunk_start:chunk_start + NOTION_MAX_CHILDREN]
                        if chunk_start == 0:
                            new_block = block.copy()
                            new_block[block_type] = block_data.copy()
                            new_block[block_type]["children"] = split_excess_children(chunk_children, depth + 1)
                        else:
                            new_block = {
                                "object": "block",
                                "type": block_type,
                                block_type: {
                                    "rich_text": [{"type": "text", "text": {"content": "(계속)"}}],
                                    "children": split_excess_children(chunk_children, depth + 1)
                                }
                            }
                        result.append(new_block)
                else:
                    if children:
                        block_data["children"] = split_excess_children(children, depth + 1)
                    result.append(block)

            elif block_type == "table":
                table_data = block.get("table", {})
                rows = table_data.get("children", [])
                if len(rows) > NOTION_MAX_CHILDREN:
                    print(f"[경고] table 블록의 rows가 {len(rows)}개 → {NOTION_MAX_CHILDREN}개씩 분할")
                    table_width = table_data.get("table_width", 1)
                    has_header = table_data.get("has_column_header", False)

                    for chunk_start in range(0, len(rows), NOTION_MAX_CHILDREN):
                        chunk_rows = rows[chunk_start:chunk_start + NOTION_MAX_CHILDREN]
                        chunk_table = {
                            "object": "block",
                            "type": "table",
                            "table": {
                                "table_width": table_width,
                                "has_column_header": has_header if chunk_start == 0 else False,
                                "children": chunk_rows
                            }
                        }
                        result.append(chunk_table)
                else:
                    result.append(block)
            else:
                result.append(block)

        return result

    blocks = split_excess_children(blocks, depth=0)
    return blocks


# ---------------------------------------------------------
# [6] 메인 실행
# ---------------------------------------------------------
async def main(api_key=None, db_id=None):
    # 인자로 전달받은 값 사용 (PopClip 또는 직접 호출)
    notion_token = api_key
    target_db_id = db_id

    if not notion_token or not target_db_id:
        print("에러: API Key 또는 Database ID가 전달되지 않았습니다.")
        return

    try:
        # ★★★ 시스템 클립보드에서 직접 읽기 ★★★
        # PopClip의 before: copy 액션이 선택 영역을 클립보드에 복사한 후
        # Python 스크립트가 osascript/pbpaste로 직접 읽음 (크기 제한 없음)
        plain_text = get_clipboard_text()
        html_content = get_clipboard_html()

        text_len = len(plain_text) if plain_text else 0
        html_len = len(html_content) if html_content else 0
        print(f"[디버그] 시스템 클립보드: text={text_len}자, html={html_len}자")

        if not plain_text.strip():
            return

        # [디버깅] 원본 텍스트에서 수식 마크업 확인
        has_dollar_single = '$' in plain_text and '$$' not in plain_text
        has_dollar_double = '$$' in plain_text
        has_backslash_bracket = r'\[' in plain_text or '\\[' in plain_text
        has_begin_equation = r'\begin{equation}' in plain_text or '\\begin{equation}' in plain_text

        # 수식 관련 줄 추출 (처음 5개) - 다양한 수식 마커 검색
        equation_lines = []
        for line in plain_text.split('\n'):
            stripped = line.strip()
            # $$ 마커, \[ 마커, \begin{equation}, 또는 $ 마커로 시작하는 줄
            has_double_dollar = '$$' in stripped
            has_bracket = r'\[' in stripped or '\\[' in stripped
            has_begin = r'\begin' in stripped or '\\begin' in stripped
            is_single_dollar_line = (
                stripped.startswith('$') and stripped.endswith('$') and len(stripped) > 2
            )
            if has_double_dollar or has_bracket or has_begin or is_single_dollar_line:
                equation_lines.append(stripped[:100])
                if len(equation_lines) >= 5:
                    break

        print(f"[디버그] 수식 마크업: $$={has_dollar_double}, $={has_dollar_single}, "
              f"\\[={has_backslash_bracket}, \\begin={{eq}}={has_begin_equation}")
        print(f"[디버그] plain_text 처음 300자: {plain_text[:300].replace(chr(10), ' | ')}")
        if equation_lines:
            print(f"[디버그] 수식 관련 줄 ({len(equation_lines)}개):")
            for eq in equation_lines:
                print(f"  → {eq}")

        # data-math 속성 감지 디버깅
        has_data_math = 'data-math=' in html_content if html_content else False
        data_math_count = html_content.count('data-math=') if html_content else 0
        print(f"[디버그] data-math 속성: 존재={has_data_math}, 개수={data_math_count}")

        print("내용 분석 중...")
        if html_content:
            # 0. data-math 속성에서 LaTeX 수식 추출 (Claude/Gemini 웹페이지 지원)
            #    <div class="math-block" data-math="..."> → $$...$$
            #    <span class="math-inline" data-math="..."> → $...$
            html_before_len = len(html_content)
            html_content = extract_datamath_to_dollar(html_content)
            html_after_len = len(html_content)
            # 변환 후 $$ 수식 개수 확인
            dollar_double_after = html_content.count('$$') // 2
            print(f"[디버그] data-math 변환: HTML 길이 {html_before_len} → {html_after_len}, $$ 수식 {dollar_double_after}개")
            # 1. HTML -> MD (svg 아이콘만 제거, img 이미지는 유지)
            raw_markdown = md(html_content, heading_style="ATX", strip=['svg'])
            # 2. 링크 병합 및 정제
            FINAL_BODY = clean_gemini_markdown(raw_markdown)
            # 3. HTML→마크다운 변환 과정에서 누락된 수식 보완
            #    plain_text에 있는 수식을 추가로 보완
            FINAL_BODY = supplement_equations_from_text(FINAL_BODY, plain_text)
        else:
            FINAL_BODY = plain_text

        # [유니코드 정규화] NFD(분해형) -> NFC(완성형) 변환
        # macOS는 NFD를 사용하여 한글이 자모로 분리됨 (ㅎ+ㅏ+ㄴ)
        # Windows/PPT는 NFC를 기대하므로 완성형으로 변환 (한)
        FINAL_BODY = unicodedata.normalize('NFC', FINAL_BODY)

        # [제목 추출] FINAL_BODY에서 첫 줄 추출 후 마크다운 문법 기호 제거
        # 제목은 그 자체가 bold이므로 **, *, #, ` 등 마크다운 문법 기호 모두 제거
        first_line = FINAL_BODY.strip().split('\n')[0]
        # 마크다운 문법 기호 제거: #, **, *, `, ~~ 등 (정규식 없이)
        clean_first_line = first_line.lstrip('#').strip()

        # 헬퍼 함수: 특정 마커로 감싼 내용을 추출
        def strip_markers(text, start_marker, end_marker):
            """text에서 start_marker...end_marker 패턴을 찾아 내용만 남김"""
            result = text
            while start_marker in result:
                start_pos = result.find(start_marker)
                end_pos = result.find(end_marker, start_pos + len(start_marker))
                if end_pos == -1:
                    break
                content = result[start_pos + len(start_marker):end_pos]
                result = result[:start_pos] + content + result[end_pos + len(end_marker):]
            return result

        clean_first_line = strip_markers(clean_first_line, '**', '**')  # **bold**
        clean_first_line = strip_markers(clean_first_line, '~~', '~~')  # ~~strike~~
        clean_first_line = strip_markers(clean_first_line, '`', '`')    # `code`
        clean_first_line = strip_markers(clean_first_line, '*', '*')    # *italic*
        clean_first_line = clean_first_line.strip()
        final_title = clean_first_line[:TITLE_LIMIT]
        if len(clean_first_line) > TITLE_LIMIT:
            final_title += "..."

        current_env = os.environ.copy()
        current_env["NOTION_API_KEY"] = notion_token

        server_params = StdioServerParameters(
            command="npx",
            args=["-y", "@ramidecodes/mcp-server-notion"],
            env=current_env
        )

        print(f"Notion 전송 시작 (Title: {final_title})")

        # 블록 생성
        all_blocks = markdown_to_notion_blocks(FINAL_BODY)

        total_count = len(all_blocks)
        batches = [all_blocks[i:i + BATCH_SIZE] for i in range(0, total_count, BATCH_SIZE)]
        print(f"총 {total_count}개 블록, {len(batches)}개 배치")

        # 디버그: 블록 타입 분포 출력
        block_types = {}
        for b in all_blocks:
            btype = b.get("type", "unknown")
            block_types[btype] = block_types.get(btype, 0) + 1
        print(f"[디버그] 블록 타입 분포: {block_types}")

        # 디버그: 첫 3개 블록 내용 미리보기
        for i, b in enumerate(all_blocks[:3]):
            print(f"[디버그] 블록 {i}: {json.dumps(b, ensure_ascii=False)[:150]}...")

        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                # 서버 도구 목록 스캔
                tools_result = await session.list_tools()
                available_tools = [t.name for t in tools_result.tools]

                append_tool_name = None
                for name in available_tools:
                    if "append" in name.lower() and ("child" in name.lower() or "block" in name.lower()):
                        append_tool_name = name
                        break
                if not append_tool_name:
                    append_tool_name = "append-block-children"

                # 페이지 생성 (블록 없이 생성하여 안정적인 page_id 추출)
                print("페이지 생성 중...")
                create_tool = "create-page"
                for name in available_tools:
                    if "create" in name.lower() and "page" in name.lower() and "database" not in name.lower():
                        create_tool = name
                        break

                # 빈 페이지로 먼저 생성 (page_id 추출 안정성 향상)
                result = await session.call_tool(create_tool, arguments={
                    "parent_type": "database_id",
                    "parent_id": target_db_id,
                    "properties": json.dumps({
                        "이름": {"title": [{"text": {"content": final_title}}]}
                    })
                })

                page_id = extract_page_id(result)
                if not page_id:
                    print("페이지 ID 추출 실패")
                    return
                print(f"페이지 생성 완료 (ID: {page_id})")

                # 모든 블록을 append로 추가
                for idx, batch in enumerate(batches, start=1):
                    print(f"[{idx}/{len(batches)}] 내용 추가 중... ({len(batch)}개 블록)")
                    try:
                        # 첫 번째 블록 디버깅 출력
                        if idx == 1 and batch:
                            print(f"[디버그] 첫 블록 타입: {batch[0].get('type', 'unknown')}")
                            print(f"[디버그] 첫 블록 내용: {json.dumps(batch[0], ensure_ascii=False)[:200]}...")

                        result = await session.call_tool(append_tool_name, arguments={
                            "block_id": page_id,
                            "children": json.dumps(batch)
                        })

                        # API 응답 확인
                        result_str = str(result)
                        if "error" in result_str.lower() or "invalid" in result_str.lower():
                            print(f"[경고] API 응답에 에러 포함: {result_str[:500]}")
                        else:
                            print(f"[디버그] Batch {idx} 성공")
                    except Exception as e:
                        print(f"블록 추가 실패 (Batch {idx}): {e}")
                        traceback.print_exc()
                        break

                print("저장 완료!")

    except Exception as e:
        print(f"에러: {e}")
        traceback.print_exc()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description='Clip2Notion - Save to Notion (시스템 클립보드 사용)')
    parser.add_argument('--api-key', type=str, help='Notion API Key (PopClip에서 자동 전달)')
    parser.add_argument('--db-id', type=str, help='Notion Database ID (PopClip에서 자동 전달)')
    args = parser.parse_args()

    # ---------------------------------------------------------
    # 인증 정보 결정 (우선순위)
    # ---------------------------------------------------------
    # 1순위: PopClip에서 --api-key, --db-id로 전달 (운영 환경)
    #        → PopClip이 macOS Keychain에서 읽어서 환경변수로 전달
    # 2순위: .env 파일에서 로드 (개발/디버깅 환경)
    #        → 터미널에서 직접 실행 시 사용
    # ---------------------------------------------------------
    api_key = args.api_key if args.api_key else _ENV_NOTION_TOKEN
    db_id = args.db_id if args.db_id else _ENV_TARGET_DB_ID

    if not api_key or not db_id:
        print("=" * 50)
        print("설정 오류: API Key 또는 Database ID가 없습니다.")
        print("=" * 50)
        print("[운영 환경] PopClip extension 설정에서 입력하세요.")
        print("[개발 환경] .env 파일을 생성하세요:")
        print("  NOTION_API_KEY=ntn_xxx...")
        print("  NOTION_DB_ID=xxxxxxxx...")
        print("=" * 50)
    else:
        asyncio.run(main(api_key=api_key, db_id=db_id))
