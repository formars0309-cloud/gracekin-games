#!/usr/bin/env python3
"""공개 사이트의 자산·게임 분리·API 요청 경계와 비밀정보 노출을 검사한다.

정적 검사는 브라우저·서버 보안 실험을 대신하지 않는다. 서버와 시험 자료는
공개 파일 검사에 섞지 않으며, 회원 기능은 같은 출처의 /api 요청으로만 허용한다.
상단 표시 파일은 고정된 계정 요약 GET 출처만 별도 허용한다.
레이스 전용 파일은 고정 출처·네 경로의 요청 가드를 함께 확인한다.
"""
from __future__ import annotations

import argparse
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import tempfile
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
# 국내 등급분류 전까지 웹 플레이 진입을 닫는다(2026-11-21). 다시 열려면 True로 바꾸고 games/*/index.html 단추를 되돌린다.
WEB_ENTRY_OPEN = False
# 캐릭터 만들기·아바타 공방·마을은 비공개 시험판이다. 화면은 preview/ 아래에 공개 주소와 같은 경로로 두고,
# 공개 경로(설정 없이 띄운 서버·GitHub Pages·운영 이미지)에는 main과 같은 준비 안내만 둔다.
# 시험판 서버(PRIVATE_PREVIEW=1, 로컬 실행 전용)는 preview/ 파일을 같은 주소로 먼저 내보낸다.
PREVIEW_DIR = 'preview'
PREVIEW_SCREENS = ('character/index.html', 'games/avatar/index.html', 'village/index.html')
PREVIEW_ONLY_FOLDERS = {'games/avatar': '아바타 공방', 'village': '마을'}
# 겹침 트리를 만들 때 공개 화면 검사와 무관한 폴더는 옮기지 않는다.
OVERLAY_SKIP = frozenset({'.git', '.data', '.handoff', 'node_modules', 'reports', 'docs', 'test', 'tests', PREVIEW_DIR})
GAME_URLS = {
    'slimeline': 'https://slimeline.gracekingames.com/',
    'gyeongguk': 'https://gyeongguk.gracekingames.com/',
}
HOME_IMAGES = tuple(f'assets/home/hero-{shape}-{size}.webp'
                    for shape, sizes in [('wide', (1600, 2560, 3840)), ('tall', (720, 1080, 1440, 2160)),
                                         ('pano', (1920, 2560, 3840, 5120))]
                    for size in sizes)
BRAND_IMAGES = tuple(f'assets/brand/{name}' for name in ('logo-1200.webp', 'logo-600.webp', 'logo-300.webp', 'logo-600.png'))
FEEDBACK_URL = 'https://docs.google.com/forms/d/e/1FAIpQLSezA52mxi13kKNyLORsFTjZGpxHa84rIzh7GVKfOthP6AI16w/viewform'
SITE_TABS = [('모든 게임', '/games/'), ('커뮤니티', 'https://community.gracekingames.com/community/'),
             ('의견 보내기', FEEDBACK_URL), ('내 계정', '/account/')]
PRIVACY_URLS = {
    'https://community.gracekingames.com/community/privacy/',
    'https://slimeline.gracekingames.com/privacy.html',
    'https://gyeongguk.gracekingames.com/privacy',
}
GAME_HOSTS = {urlsplit(url).hostname for url in GAME_URLS.values()}
UMAMI_ID = '262268ac-4e27-49fa-862a-c911f4d38993'
VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}
SECRET_PATTERNS = [
    re.compile(r'-----BEGIN (?:[A-Z ]+)?PRIVATE KEY-----'),
    re.compile(r'\b(?:ghp_|github_pat_|sk_live_|sk-proj-)[A-Za-z0-9_\-]{12,}'),
    re.compile(r'\bAKIA[A-Z0-9]{16}\b'),
    re.compile(r'(?i)\b(?:password|secret|token|api[_-]?key)\s*[:=]\s*[\"\'][^\"\']{8,}[\"\']'),
]


class Report:
    def __init__(self):
        self.failures: list[str] = []
        self.checks = 0
        self.pages = 0
        self.preview_pages = 0

    def check(self, condition: bool, description: str) -> None:
        self.checks += 1
        if not condition:
            self.failures.append(description)


class PreviewReport:
    """비공개 시험판 겹침 트리의 검사 결과를 본 보고서에 '시험판' 머리말로 모은다."""

    def __init__(self, base: Report):
        self.base = base
        self.pages = 0

    def check(self, condition: bool, description: str) -> None:
        self.base.checks += 1
        if not condition:
            self.base.failures.append(f'시험판({PREVIEW_DIR}/ 겹침) {description}')


class Page(HTMLParser):
    def __init__(self, path: Path):
        super().__init__(convert_charrefs=True)
        self.path = path
        self.tags: list[tuple[str, dict[str, str]]] = []
        self.links: list[dict[str, str]] = []
        self.headings: list[dict[str, str]] = []
        self.heading = None
        self.footer_links: list[dict[str, str]] = []
        self.nav_links: list[dict[str, str]] = []
        self.ids: set[str] = set()
        self.stack: list[str] = []
        self.anchor = None
        self.errors: list[str] = []
        self.inline_scripts: list[str] = []
        self.inline_styles: list[str] = []
        self.feed(path.read_text())
        if self.stack:
            self.errors.append('닫히지 않은 태그: ' + ', '.join(self.stack))

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if attrs.get('id'):
            if attrs['id'] in self.ids:
                self.errors.append('중복 식별자: ' + attrs['id'])
            self.ids.add(attrs['id'])
        if tag == 'h1':
            self.heading = {'text': '', **attrs}
            self.headings.append(self.heading)
        if tag == 'a':
            self.anchor = {'text': '', **attrs}
            self.links.append(self.anchor)
            if 'nav' in self.stack:
                self.nav_links.append(self.anchor)
            if 'footer' in self.stack:
                self.footer_links.append(self.anchor)
        if tag not in VOID:
            self.stack.append(tag)
        if attrs.get('style'):
            self.inline_styles.append(attrs['style'])

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == 'h1':
            self.heading = None
        if tag == 'a':
            self.anchor = None
        if tag in VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append('태그 짝 불일치: ' + tag)
            if tag in self.stack:
                self.stack = self.stack[:len(self.stack) - 1 - self.stack[::-1].index(tag)]
        else:
            self.stack.pop()

    def handle_data(self, data):
        if self.heading is not None:
            self.heading['text'] += data
        if self.anchor is not None:
            self.anchor['text'] += data
        if self.stack and self.stack[-1] == 'script':
            self.inline_scripts.append(data)
        if self.stack and self.stack[-1] == 'style':
            self.inline_styles.append(data)


def local_target(root: Path, page: Path, value: str) -> tuple[Path, str] | None:
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        if parsed.scheme not in {'', 'https', 'http'} or parsed.hostname not in {'gracekingames.com', 'www.gracekingames.com'}:
            return None
    path = unquote(parsed.path)
    target = (root / path.lstrip('/')) if path.startswith('/') else (page.parent / path)
    if not path and page.suffix == '.html':
        target = page
    target = target.resolve()
    if not target.is_relative_to(root):
        raise ValueError('공개 루트 밖 경로')
    if target.is_dir() or path.endswith('/'):
        target /= 'index.html'
    return target, parsed.fragment


def javascript_tokens(source: str) -> list[tuple[str, str]]:
    """주석·문자열 속 예시를 실행 호출로 오인하지 않는 작은 토큰 판독기."""
    def quoted_end(start: int) -> tuple[int, list[str]]:
        quote = source[start]
        cursor = start + 1
        expressions = []
        while cursor < len(source):
            if source[cursor] == '\\':
                cursor += 2
            elif source[cursor] == quote:
                return cursor + 1, expressions
            elif quote == '`' and source.startswith('${', cursor):
                expression_start = cursor + 2
                cursor = expression_end(expression_start)
                expressions.append(source[expression_start:cursor - 1])
            else:
                cursor += 1
        return cursor, expressions

    def expression_end(start: int) -> int:
        cursor, depth = start, 1
        while cursor < len(source):
            if source.startswith('//', cursor):
                end = source.find('\n', cursor + 2)
                cursor = len(source) if end < 0 else end + 1
            elif source.startswith('/*', cursor):
                end = source.find('*/', cursor + 2)
                cursor = len(source) if end < 0 else end + 2
            elif source[cursor] in "'\"`":
                cursor, _ = quoted_end(cursor)
            elif source[cursor] == '{':
                depth += 1
                cursor += 1
            elif source[cursor] == '}':
                depth -= 1
                cursor += 1
                if depth == 0:
                    return cursor
            else:
                cursor += 1
        return cursor

    result = []
    index = 0
    while index < len(source):
        char = source[index]
        if char.isspace():
            index += 1
        elif source.startswith('//', index):
            end = source.find('\n', index + 2)
            index = len(source) if end < 0 else end + 1
        elif source.startswith('/*', index):
            end = source.find('*/', index + 2)
            index = len(source) if end < 0 else end + 2
        elif char in "'\"`":
            quote = char
            end, expressions = quoted_end(index)
            result.append(('template' if quote == '`' else 'string', source[index + 1:end - 1]))
            for expression in expressions:
                result.extend(javascript_tokens(expression))
            index = end
        elif char.isalpha() or char in '_$':
            end = index + 1
            while end < len(source) and (source[end].isalnum() or source[end] in '_$'):
                end += 1
            result.append(('identifier', source[index:end]))
            index = end
        else:
            result.append(('punctuation', char))
            index += 1
    return result


def api_argument_allowed(token: tuple[str, str], *, allow_summary: bool = False) -> bool:
    kind, value = token
    if kind not in {'string', 'template'} or '\\' in value or any(char in value for char in '\r\n\t'):
        return False
    prefix = value.split('${', 1)[0] if kind == 'template' else value
    if any(segment in {'.', '..'} for segment in unquote(urlsplit(prefix).path).split('/')):
        return False
    if kind == 'template':
        prefix = value.split('${', 1)[0]
        # 공통 헬퍼 fetch(`/api${path}`)는 반드시 같은 출처에 머문다.
        # 일반 호출은 /api/ 아래 정적 접두부가 있어야 한다.
        return bool(re.match(r'^/api(?:/|[?#]|$)', prefix))
    if allow_summary and kind == 'string' and value == 'https://community.gracekingames.com/api/account/summary':
        return True
    parsed = urlsplit(value)
    return not parsed.scheme and not parsed.netloc and (parsed.path == '/api' or parsed.path.startswith('/api/'))


def network_issues(source: str, *, allow_summary: bool = False) -> list[str]:
    tokens = javascript_tokens(source)
    issues = []
    forbidden = {'XMLHttpRequest', 'WebSocket', 'EventSource', 'sendBeacon', 'Worker', 'SharedWorker'}
    for index, (kind, value) in enumerate(tokens):
        if kind == 'identifier' and value in {'localStorage', 'sessionStorage'}:
            issues.append('브라우저 저장소 기반 공유 데이터 또는 인증 보관 발견')
        if kind == 'string' and value in {'localStorage', 'sessionStorage', 'fetch'} and index and tokens[index - 1][1] == '[':
            issues.append('계산된 속성으로 저장소·네트워크에 접근: 수동 검토 필요')
        if kind != 'identifier':
            continue
        following = tokens[index + 1:index + 3]
        if value in forbidden and following and following[0][1] == '(':
            issues.append('승인되지 않은 네트워크 전송 방식 발견')
        if value != 'fetch':
            continue
        if len(following) != 2 or following[0][1] != '(' or not api_argument_allowed(following[1], allow_summary=allow_summary):
            issues.append('같은 출처 /api 이외의 fetch 또는 판별 불가 요청 발견')
    return list(dict.fromkeys(issues))


def race_network_issues(source: str) -> list[str]:
    """레이스 파일의 단일 요청 헬퍼만 허용하며 일반 API 검사 범위는 유지한다.

    정적 판독기는 임의의 동적 URL을 증명하지 않는다. 검토한 고정 출처·네 경로
    가드의 토큰이 같고 출처 참조 횟수가 제한된 경우에만 해당 fetch 인자를
    같은 출처 API로 치환해 나머지 네트워크·저장소 검사에 넘긴다.
    """
    tokens = javascript_tokens(source)
    required = [
        "const API_BASE = ['https://gracekingames.com', 'https://www.gracekingames.com'].includes(location.origin) ? 'https://community.gracekingames.com' : location.origin;",
        "async function request(kind, payload, controller) { if (!['state', 'me', 'tickets', 'history'].includes(kind)) throw new Error(",
    ]
    for snippet in required:
        expected = javascript_tokens(snippet)
        if not any(tokens[index:index + len(expected)] == expected for index in range(len(tokens))):
            return ['레이스 고정 출처·경로·요청 가드 확인 필요'] + network_issues(source)
    for identifier, count in [('API_BASE', 2), ('kind', 3)]:
        if sum(kind == 'identifier' and value == identifier for kind, value in tokens) != count:
            return ['레이스 출처의 추가 참조·변경 발견'] + network_issues(source)
    call = r'fetch\(\s*`\$\{API_BASE\}/api/slime-race/\$\{kind\}`\s*,\s*\{\s*method:\s*payload\s*\?\s*\x27POST\x27\s*:\s*\x27GET\x27\s*,\s*credentials:\s*\x27include\x27\s*,\s*cache:\s*\x27no-store\x27\s*,'
    checked, count = re.subn(call, "fetch('/api/slime-race/state', { method: payload ? 'POST' : 'GET', credentials: 'include', cache: 'no-store',", source)
    if count != 1:
        return ['레이스 요청의 자격증명·캐시·단일 헬퍼 확인 필요'] + network_issues(source)
    return network_issues(checked)


def character_network_issues(source: str, *, renderer: bool = False) -> list[str]:
    """캐릭터의 공개 그림 요청 또는 손님 외형 초안만 제한적으로 허용한다.

    인증·성장 데이터는 기존 API 검사를 그대로 적용한다. 검토한 단일 호출을
    정규화하며 다른 저장소 접근·동적 fetch가 추가되면 일반 검사에서 실패한다.
    """
    if renderer:
        guard = "new URL(base).origin !== new URL(globalThis.location?.href || 'http://localhost/').origin || !base.endsWith('/')"
        call = "fetch(new URL('manifest.json', base),"
        if guard not in source or source.count(call) != 1:
            return ['캐릭터 그림의 같은 출처·고정 manifest 요청 가드 확인 필요'] + network_issues(source)
        return network_issues(source.replace(call, "fetch('/api/character-art-check',", 1))
    required = ["export const DRAFT_KEY = 'gracekin-character-draft-v1';", 'storage.getItem(DRAFT_KEY)', 'storage.setItem(DRAFT_KEY, JSON.stringify(data))', 'storage?.removeItem(DRAFT_KEY)', 'storage = window.localStorage;']
    if not all(snippet in source for snippet in required):
        return ['캐릭터 손님 초안의 전용 키·읽기·쓰기 경계 확인 필요'] + network_issues(source)
    return network_issues(source.replace('storage = window.localStorage;', 'storage = null;', 1))


def host_router_issues(source: str) -> list[str]:
    """고정된 커뮤니티 호스트 이동 파일에는 API 호출이나 외부 목적지 추가를 허용하지 않는다."""
    issues = network_issues(source)
    tokens = javascript_tokens(source)
    if any(kind == 'identifier' and value == 'fetch' for kind, value in tokens):
        issues.append('호스트 이동 파일의 네트워크 요청 발견')
    origins = [value for kind, value in tokens if kind in {'string', 'template'} and value.startswith(('http:', 'https:', '//'))]
    if origins != ['https://community.gracekingames.com']:
        issues.append('고정 커뮤니티 출처 이외의 이동 목적지 발견')
    required = ["location.hostname === 'gracekingames.com'", "location.hostname === 'www.gracekingames.com'", 'new URL(COMMUNITY_ORIGIN)', 'destination.pathname = location.pathname', 'destination.search = location.search', 'destination.hash = location.hash', 'location.replace(destination.href)']
    if not all(value in source for value in required):
        issues.append('고정 출처·경로 보존을 위한 호스트 이동 경계 확인 필요')
    return list(dict.fromkeys(issues))


def village_network_issues(source: str) -> list[str]:
    """마을만 고정된 같은 출처 소켓과 공용 맵 한 개를 허용한다."""
    socket_call = "new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/village/ws`)"
    map_call = "fetch('/assets/village/maps/plaza.json')"
    issues = []
    if source.count(socket_call) != 1 or source.count(map_call) != 1:
        issues.append('마을의 고정 WebSocket 출처·경로 또는 단일 공용 맵 요청 확인 필요')
    checked = source.replace(socket_call, 'Object.create(null)', 1).replace(map_call, "fetch('/api/village/map')", 1)
    return issues + network_issues(checked)


VILLAGE_VENDOR_HASHES = {
    'assets/vendor/phaser-3.90.0.min.js': 'e92ddef111ba42e92d316979c732311757093688ea1810591cb7aa2858eba7a7',
    # 원본 MIT 라이선스의 문안은 유지하고 저장소 검사에 맞춰 CRLF만 LF로 바꿨다.
    'assets/vendor/phaser-3.90.0-LICENSE.txt': 'c3123cd25de4eccf1fd5a5a0a6fc872299116d1dbbb48b00f2554a4c35220a65',
}


def css_references(source: str) -> list[str]:
    clean = re.sub(r'/\*.*?\*/', '', source, flags=re.S)
    urls = [match.group(2).strip() for match in re.finditer(r'url\(\s*([\"\']?)(.*?)\1\s*\)', clean, re.I | re.S)]
    urls += [match.group(2) for match in re.finditer(r'@import\s+([\"\'])(.*?)\1', clean, re.I)]
    return [url for url in urls if url and not url.startswith('#')]


# 2026-10-18 커뮤니티 개편 병합으로 비웠다. 새 페이지를 단계적으로 옮길 때만 규칙 1·2·3의 임시 제외로 쓴다.
PENDING_FONT_MIGRATION = frozenset()
FONT_STYLESHEET = 'assets/shared/fonts.css'
FONT_PAGES = frozenset({
    'index.html', 'games/index.html', 'privacy/index.html', 'character/index.html', 'account/index.html', 'account/admin/index.html', 'community/index.html', 'village/index.html',
    'community/bug-report/index.html', 'community/privacy/index.html', 'community/terms/index.html',
    'games/slimeline/index.html', 'games/gyeongguk/index.html', 'games/avatar/index.html',
})
FONT_VARIABLE = re.compile(r'var\(\s*--font-[a-z][a-z0-9-]*\s*\)', re.I)
GOOGLE_FONT_HOSTS = {'fonts.googleapis.com', 'fonts.gstatic.com'}


def css_segments(source: str) -> list[str]:
    """주석·문자열·함수 안의 구분자는 건너뛰고 실제 CSS 선언 후보를 나눈다."""
    segments, current = [], []
    index, depth, quote = 0, 0, None
    while index < len(source):
        char = source[index]
        if quote:
            current.append(char)
            if char == '\\' and index + 1 < len(source):
                index += 1
                current.append(source[index])
            elif char == quote:
                quote = None
        elif source.startswith('/*', index):
            end = source.find('*/', index + 2)
            index = len(source) if end < 0 else end + 2
            current.append(' ')
            continue
        elif char in "\"'":
            quote = char
            current.append(char)
        elif char == '(':
            depth += 1
            current.append(char)
        elif char == ')':
            depth = max(0, depth - 1)
            current.append(char)
        elif char in ';{}' and depth == 0:
            segments.append(''.join(current).strip())
            current = []
        else:
            current.append(char)
        index += 1
    segments.append(''.join(current).strip())
    return segments


def font_value_allowed(property_name: str, value: str) -> bool:
    """역할 변수 뒤에 직접 쓴 대체 글꼴까지 거부하고 단축 속성의 크기·행간을 구별한다."""
    value = re.sub(r'\s*!important\s*$', '', value, flags=re.I).strip()
    if value.lower() in {'inherit', 'initial'} or FONT_VARIABLE.fullmatch(value):
        return True
    if property_name.lower() == 'font-family':
        return False
    family = re.search(r'var\(\s*--font-[a-z][a-z0-9-]*\s*\)\s*$', value, re.I)
    if not family:
        return False
    prefix = value[:family.start()].strip()
    # 함수 안의 공백과 나눗셈은 크기·행간 토큰 안에 그대로 둔다.
    tokens, current, depth = [], [], 0
    for char in prefix:
        if char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
        if depth == 0 and (char.isspace() or char == '/'):
            if current:
                tokens.append(''.join(current))
                current = []
            if char == '/':
                tokens.append('/')
        else:
            current.append(char)
    if current:
        tokens.append(''.join(current))
    number = r'(?:\d+(?:\.\d*)?|\.\d+)'
    length = rf'{number}(?:px|r?em|ex|ch|cap|ic|lh|rlh|vw|vh|vi|vb|vmin|vmax|(?:sv|lv|dv)(?:w|h|i|b|min|max)|cm|mm|q|in|pt|pc|cqw|cqh|cqi|cqb|cqmin|cqmax|%)'
    # 크기 계산식과 크기 전용 변수를 허용하되 글꼴 이름으로 시작하는 토큰은 허용하지 않는다.
    numeric_function = r'(?:calc|min|max|clamp|var)\(.+\)'
    size = rf'(?:0|{length}|xx-small|x-small|small|medium|large|x-large|xx-large|xxx-large|smaller|larger|{numeric_function})'
    line_height = rf'(?:normal|{number}|{length}|{numeric_function})'
    before_size = rf'(?:normal|italic|oblique|small-caps|bold|bolder|lighter|[1-9]00|{number}%|{number}deg|ultra-condensed|extra-condensed|condensed|semi-condensed|semi-expanded|expanded|extra-expanded|ultra-expanded)'
    if '/' in tokens:
        slash = tokens.index('/')
        if slash != len(tokens) - 2 or not re.fullmatch(line_height, tokens[-1], re.I):
            return False
        tokens = tokens[:slash]
    return bool(tokens and re.fullmatch(size, tokens[-1], re.I) and all(re.fullmatch(before_size, token, re.I) for token in tokens[:-1]))


def font_css_issues(source: str, relative_path: str) -> list[str]:
    issues = []
    segments = css_segments(source)
    if relative_path != FONT_STYLESHEET and relative_path not in PENDING_FONT_MIGRATION:
        for segment in segments:
            declaration = re.fullmatch(r'(font(?:-family)?)\s*:\s*(.+)', segment, re.I | re.S)
            if declaration and not font_value_allowed(*declaration.groups()):
                issues.append(f'{declaration[1]}에 공용 역할 변수 이외의 글꼴 값 사용')
        if any(urlsplit(value).hostname in GOOGLE_FONT_HOSTS for value in css_references(source)):
            issues.append('구글 폰트 요청은 공용 fonts.css에서만 허용')
    hand_allowed = relative_path == FONT_STYLESHEET or relative_path.startswith('games/slimeline/') or relative_path == 'assets/community/community.css'
    if not hand_allowed and any(re.search(r'--font-hand\b', segment) for segment in segments):
        issues.append('--font-hand는 슬라임 라인 소개와 커뮤니티 테마에서만 허용')
    race_allowed = relative_path in (FONT_STYLESHEET, 'assets/slime-race/race.css')
    if not race_allowed and any(re.search(r'--font-race\b', segment) for segment in segments):
        issues.append('--font-race는 슬라임 레이스 화면에서만 허용')
    return list(dict.fromkeys(issues))


def verify_fonts(root: Path, pages: dict[Path, Page], report: Report) -> None:
    for path, page in pages.items():
        rel = path.relative_to(root).as_posix()
        links = [attrs for tag, attrs in page.tags if tag == 'link']
        if rel in FONT_PAGES and rel not in PENDING_FONT_MIGRATION:
            stylesheets = [attrs.get('href') for attrs in links if 'stylesheet' in attrs.get('rel', '').lower().split()]
            report.check(bool(stylesheets) and stylesheets[0] == '/' + FONT_STYLESHEET, f'{rel}: 공용 fonts.css를 첫 스타일시트로 불러와야 함')
        if rel not in PENDING_FONT_MIGRATION:
            for attrs in links:
                url = urlsplit(attrs.get('href', ''))
                if url.hostname in GOOGLE_FONT_HOSTS:
                    preconnect = attrs.get('rel', '').lower() == 'preconnect' and url.path in {'', '/'} and not url.query and not url.fragment
                    report.check(preconnect, f'{rel}: 구글 폰트 요청은 공용 fonts.css에서만 허용')
        for source in page.inline_styles:
            for issue in font_css_issues(source, rel):
                report.check(False, f'{rel} (인라인 CSS): {issue}')
    # 공개 CSS 범위만 순회한다. 서버·설치 모듈·시험 fixture는 검사에 섞지 않는다.
    css_files = set(root.glob('*.css'))
    for folder in ('assets', 'games', 'community', 'account', 'village'):
        css_files.update((root / folder).rglob('*.css'))
    for path in sorted(css_files):
        rel = path.relative_to(root).as_posix()
        for issue in font_css_issues(path.read_text(), rel):
            report.check(False, f'{rel}: {issue}')


def production_files(root: Path, pages: dict[Path, Page]) -> list[Path]:
    # 서버 소스·시험 fixture·설치 모듈·DB·로컬 인계 자료를 브라우저 코드로 읽지 않는다.
    files = set(pages)
    for folder in ('assets', 'games', 'community', 'privacy', 'village'):
        for suffix in ('*.js', '*.css'):
            files.update((root / folder).rglob(suffix))
    if (root / 'README.md').is_file():
        files.add(root / 'README.md')
    return sorted(files)


def docker_allows(path: Path, allowed: set[str]) -> bool:
    """운영 패키지의 명시 허용 목록에는 파일과 상위 폴더가 모두 있어야 한다."""
    return path.as_posix() in allowed and all(parent.as_posix() + '/' in allowed for parent in path.parents if parent != Path('.'))


def docker_copy_roots(source: str) -> set[str]:
    """주석·목적지를 제외하고 빌드 문맥에서 COPY하는 최상위 경로를 모은다."""
    copied = set()
    for line in re.sub(r'\\\r?\n', ' ', source).splitlines():
        instruction = re.match(r'^\s*COPY\s+(.+)$', line, re.I)
        if not instruction:
            continue
        arguments = instruction[1]
        # 다른 이미지·단계의 파일은 현재 빌드 문맥의 복사를 증명하지 않는다.
        if re.search(r'(?:^|\s)--from(?:=|\s)', arguments):
            continue
        arguments = re.sub(r'^(?:--\S+\s+)+', '', arguments)
        try:
            paths = json.loads(arguments) if arguments.startswith('[') else shlex.split(arguments)
        except ValueError:
            continue
        if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
            continue
        for path in paths[:-1]:
            parts = Path(path).parts
            copied.add(parts[0] if parts else '.')
    return copied


def link_or_copy(source, target) -> None:
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def build_preview_overlay(root: Path, overlay: Path) -> frozenset[str]:
    """공개 트리에 preview/를 같은 경로로 덮어쓴 임시 트리를 만든다. 시험판 서버가 내보내는 모습과 같다."""
    overlay.mkdir()
    for entry in sorted(root.iterdir()):
        if entry.name in OVERLAY_SKIP or (entry.name.startswith('.') and entry.name != '.dockerignore'):
            continue
        if entry.is_dir():
            shutil.copytree(entry, overlay / entry.name, copy_function=link_or_copy, symlinks=True)
        elif entry.is_file():
            link_or_copy(entry, overlay / entry.name)
    staged = set()
    for source in sorted((root / PREVIEW_DIR).rglob('*')):
        relative = source.relative_to(root / PREVIEW_DIR)
        target = overlay / relative
        if source.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            staged.add(relative.as_posix() + '/')
        elif source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            # 공개 파일과 이어진 링크를 끊고 시험판 파일로 바꾼다(원본에 쓰지 않는다).
            target.unlink(missing_ok=True)
            link_or_copy(source, target)
            staged.add(relative.as_posix())
    return frozenset(staged)


def verify(root: Path) -> Report:
    """공개 기본값이 닫혀 있는지 검사하고, preview/가 있으면 시험판 겹침 트리에서 세 화면이 열리는지도 검사한다."""
    root = root.resolve()
    report = Report()
    verify_tree(root, report)
    server = root / 'server/app.js'
    staged_root = root / PREVIEW_DIR
    if server.is_file() and 'privatePreview' in server.read_text():
        report.check(staged_root.is_dir(), f'시험판 화면 폴더 없음: {PREVIEW_DIR}/')
    if staged_root.is_dir():
        for screen in PREVIEW_SCREENS:
            report.check((staged_root / screen).is_file(), f'시험판 화면 없음: {PREVIEW_DIR}/{screen}')
        with tempfile.TemporaryDirectory(prefix='gracekin-preview-') as folder:
            overlay = Path(folder).resolve() / 'site'
            staged = PreviewReport(report)
            verify_tree(overlay, staged, preview=True, preview_allowed=build_preview_overlay(root, overlay))
            report.preview_pages = staged.pages
    return report


def verify_tree(root: Path, report, *, preview: bool = False, preview_allowed: frozenset[str] = frozenset()) -> None:
    """한 트리를 검사한다. preview=False는 공개 기본값(세 화면이 닫힘), True는 시험판 겹침 트리(세 화면이 열림)다."""
    check = report.check
    dockerignore = root / '.dockerignore'
    check(dockerignore.is_file(), '운영 패키지 허용 목록 없음')
    docker_allowed = {line.strip()[1:] for line in dockerignore.read_text().splitlines() if line.strip().startswith('!')} if dockerignore.is_file() else set()
    for folder in ('character', 'assets/character', 'server/character'):
        if folder + '/**' in docker_allowed and folder + '/' in docker_allowed:
            for path in (root / folder).rglob('*'):
                docker_allowed.add(path.relative_to(root).as_posix() + ('/' if path.is_dir() else ''))
    dockerfile = root / 'Dockerfile'
    check(dockerfile.is_file(), '운영 이미지 Dockerfile 없음')
    copied = docker_copy_roots(dockerfile.read_text()) if dockerfile.is_file() else set()
    for path in sorted({Path(path).parts[0] for path in docker_allowed if Path(path).parts}):
        if path in {'Dockerfile', '.dockerignore'} or re.fullmatch(r'package.*\.json', path):
            continue
        check(path in copied or '.' in copied, f'{path}: Dockerfile COPY에서 운영 경로 누락')
    for path in sorted((root / 'server').rglob('*.js')):
        check(docker_allows(path.relative_to(root), docker_allowed), f'{path.relative_to(root)}: 운영 패키지에서 서버 파일 누락')
    if preview:
        # 시험판 화면은 운영 패키지에 넣지 않는다. 겹침 트리 안의 링크 검사에서만 있는 파일로 본다.
        docker_allowed |= preview_allowed
    else:
        for folder, label in PREVIEW_ONLY_FOLDERS.items():
            check(not any((root / folder).glob('**/*.html')), f'{folder}/: 비공개 시험판 {label} 화면이 공개 경로에 있음 ({PREVIEW_DIR}/ 아래에 둬야 함)')
        check(PREVIEW_DIR not in copied and not any(path.rstrip('/') == PREVIEW_DIR or path.startswith(PREVIEW_DIR + '/') for path in docker_allowed),
              f'{PREVIEW_DIR}/: 비공개 시험판 화면이 운영 패키지에 들어감')
        if (root / PREVIEW_DIR).is_dir():
            config = root / '_config.yml'
            excluded = set(re.findall(r'^\s*-\s*["\']?([^"\'#\n]+?)["\']?\s*$', config.read_text(), re.M)) if config.is_file() else set()
            check(PREVIEW_DIR in excluded, f'_config.yml: {PREVIEW_DIR}/ 를 GitHub Pages 게시에서 제외해야 함')
    required = [root / 'index.html', root / 'games/index.html', root / 'privacy/index.html', root / 'character/index.html', root / 'community/index.html', root / 'community/privacy/index.html', root / 'community/terms/index.html', root / 'community/account-deletion/index.html', root / 'account/index.html', root / 'account/admin/index.html', root / 'community/bug-report/index.html'] + [root / f'games/{game}/index.html' for game in GAME_URLS]
    if preview:
        required += [root / 'village/index.html', root / 'games/avatar/index.html']
    for path in sorted((root / 'assets/avatar').rglob('*')):
        if path.is_file():
            check(docker_allows(path.relative_to(root), docker_allowed), f'{path.relative_to(root)}: 공방 자산의 운영 패키지 허용 누락')
    for path in required:
        check(path.is_file(), f'필수 페이지 없음: {path.relative_to(root)}')
    paths = [root / 'index.html'] + sorted((root / 'character').glob('**/*.html')) + sorted((root / 'privacy').glob('**/*.html')) + sorted((root / 'games').glob('**/*.html')) + sorted((root / 'community').glob('**/*.html')) + sorted((root / 'account').glob('**/*.html')) + sorted((root / 'village').glob('**/*.html'))
    pages = {path: Page(path) for path in paths if path.is_file()}
    report.pages = len(pages)
    verify_fonts(root, pages, report)

    def inspect_resource(path: Path, value: str, description: str, *, resource: bool = True) -> None:
        parsed = urlsplit(value)
        check(parsed.scheme not in {'javascript', 'vbscript', 'file'}, f'{description}: 실행형 또는 로컬 파일 경로 발견')
        check(not resource or parsed.hostname not in GAME_HOSTS, f'{description}: START 전 게임 자원 요청 가능')
        try:
            target = local_target(root, path, value)
        except ValueError:
            check(False, f'{description}: 공개 루트 밖 자산 경로')
            return
        if target:
            destination, fragment = target
            check(destination.is_file(), f'{description}: 없는 내부 경로')
            check(docker_allows(destination.relative_to(root), docker_allowed), f'{description}: 운영 패키지에서 내부 자산 누락')
            if fragment and destination in pages:
                check(fragment in pages[destination].ids, f'{description}: 없는 문서 위치')

    for path, page in pages.items():
        rel = path.relative_to(root)
        check(not page.errors, f'{rel}: HTML 구조 오류 ({"; ".join(page.errors)})')
        scripts = [attrs for tag, attrs in page.tags if tag == 'script' and attrs.get('src') == 'https://cloud.umami.is/script.js']
        if path.is_relative_to(root / 'account') or (preview and path.is_relative_to(root / 'character')) or path.is_relative_to(root / 'village') or path == root / 'community/bug-report/index.html':
            check(not scripts, f'{rel}: 계정·비공개 제보 화면에 외부 통계 스크립트가 있음')
            external_scripts = [attrs for tag, attrs in page.tags if tag == 'script' and urlsplit(attrs.get('src', '')).netloc]
            check(not external_scripts, f'{rel}: 계정·비공개 제보 화면에 외부 스크립트가 있음')
            check(any(tag == 'meta' and attrs.get('name') == 'referrer' and attrs.get('content') == 'no-referrer' for tag, attrs in page.tags), f'{rel}: 인증 링크의 참조 주소 전송 차단 없음')
        else:
            check(len(scripts) == 1 and scripts[0].get('data-website-id') == UMAMI_ID and scripts[0].get('data-domains') == 'gracekingames.com' and scripts[0].get('data-do-not-track') == 'true', f'{rel}: 통계 설정 불일치')
        for tag, attrs in page.tags:
            check(tag not in {'iframe', 'embed', 'object'}, f'{rel}: 게임 사전 실행 가능 요소 {tag}')
            for attr in ('src', 'href', 'poster', 'action', 'data-src'):
                value = attrs.get(attr)
                if value:
                    inspect_resource(path, value, f'{rel} ({tag}.{attr})', resource=not (tag == 'a' and attr == 'href'))
            if attrs.get('srcset'):
                for candidate in attrs['srcset'].split(','):
                    parts = candidate.strip().split()
                    if parts:
                        inspect_resource(path, parts[0], f'{rel} ({tag}.srcset)')
            for attr, value in attrs.items():
                if attr.startswith('on') and value:
                    for issue in network_issues(value):
                        check(False, f'{rel} ({tag}.{attr}): {issue}')
        for attrs in page.links:
            check(bool(attrs.get('href')), f'{rel}: 이동하지 않는 링크 발견')
        for source in page.inline_scripts:
            for issue in network_issues(source):
                check(False, f'{rel}: {issue}')
        for source in page.inline_styles:
            for value in css_references(source):
                inspect_resource(path, value, f'{rel} (인라인 CSS)')

    home = pages.get(root / 'index.html')
    if home:
        check('slime-race' not in home.ids, '대문: 레이스 섹션은 비공개 기간에 남아 있으면 안 됨')
        check(not any(name.startswith('sr-') for _, attrs in home.tags
                      for name in (attrs.get('class') or '').split()),
              '대문: 레이스 sr- 클래스가 남아 있음')
        check(not re.search(r'#slime-race\b|race\.(?:js|css)\b', home.path.read_text()),
              '대문: 레이스 섹션·스크립트·스타일 참조가 남아 있음')
        heroes = [attrs for tag, attrs in home.tags if tag == 'section' and 'gb-home-intro' in (attrs.get('class') or '').split()]
        check(len(heroes) == 1, '대문: gb-home-intro 섹션은 하나여야 함')
        check(len(home.headings) == 1 and ' '.join(home.headings[0]['text'].split()) == '모험의 세계로, 함께 떠나요.',
              '대문: h1 문구·개수 불일치')
        check(len(heroes) == 1 and len(home.headings) == 1 and bool(home.headings[0].get('id'))
              and heroes[0].get('aria-labelledby') == home.headings[0]['id'], '대문: h1 접근성 이름 연결 불일치')
        for event, href, label in [('hero-character', '/character/', '캐릭터 생성 게임으로 시작하기')]:
            buttons = [link for link in home.links if link.get('data-umami-event') == event]
            check(len(buttons) == 1 and buttons[0].get('href') == href and buttons[0]['text'].strip() == label,
                  f'대문: {event} 단추 문구·목적지·이벤트 불일치')
        check(not any(attrs.get('data-umami-event') in {'hero-games', 'hero-community'}
                      or {'gb-hero-brand', 'gb-hero-subtitle', 'gb-hero-secondary'} & set(attrs.get('class', '').split())
                      for _, attrs in home.tags), '대문: 이전 설명·단추가 남아 있음')
        check(any(link.get('href') == '/games/' for link in home.nav_links), '대문: 모든 게임 상단 메뉴 없음')
        check('games' not in home.ids and not any(name.startswith('gb-game')
              for _, attrs in home.tags for name in (attrs.get('class') or '').split()), '대문: 게임 카드·목록이 남아 있음')
        check(not any(link.get('href') == f'/games/{game}/' for link in home.links for game in GAME_URLS),
              '대문: 개별 게임 진입 링크가 남아 있음')
        for relative in HOME_IMAGES:
            resource = Path(relative)
            check((root / resource).is_file() and docker_allows(resource, docker_allowed),
                  f'대문: {resource} 자산 또는 운영 패키지 허용 누락')
        images = [attrs for tag, attrs in home.tags if tag == 'img' and '/assets/home/hero-' in attrs.get('src', '')]
        sources = [attrs for tag, attrs in home.tags if tag == 'source' and '/assets/home/hero-' in attrs.get('srcset', '')]
        check(any(tag == 'picture' for tag, _ in home.tags) and len(images) == 1 and len(sources) == 3
              and [attrs.get('media') for attrs in sources] == ['(max-aspect-ratio: 1/1)', '(max-aspect-ratio: 3/2)', None],
              '대문: 세로·가로·파노라마 picture 구성·순서 불일치')
        if len(images) == 1 and len(sources) == 3:
            variants = [('tall', '2160', '3240'), ('wide', '3840', '2560'), ('pano', '5120', '2324'), ('pano', '5120', '2324')]
            entries = [*sources, images[0]]
            check(images[0].get('fetchpriority') == 'high' and images[0].get('loading') != 'lazy'
                  and all(attrs.get('width') == width and attrs.get('height') == height and attrs.get('sizes') == '100vw'
                          for attrs, (_, width, height) in zip(entries, variants)),
                  '대문: 첫 화면 이미지 크기·우선순위 불일치')
            check(images[0].get('src') == '/assets/home/hero-pano-1920.webp', '대문: 기본 이미지가 파노라마가 아님')
            for attrs, (shape, _, _) in zip(entries, variants):
                expected = {f'/{relative} {Path(relative).stem.rsplit("-", 1)[1]}w'
                            for relative in HOME_IMAGES if f'hero-{shape}-' in relative}
                candidates = [candidate.strip() for candidate in attrs.get('srcset', '').split(',')]
                check(len(candidates) == len(expected) and set(candidates) == expected, f'대문: {shape} srcset 불일치')

    for relative in BRAND_IMAGES:
        resource = Path(relative)
        check((root / resource).is_file() and docker_allows(resource, docker_allowed),
              f'로고: {resource} 자산 또는 운영 패키지 허용 누락')
    for relative in ('index.html', 'games/index.html', 'privacy/index.html', 'character/index.html'):
        page = pages.get(root / relative)
        if not page:
            continue
        check([(link['text'].strip(), link.get('href')) for link in page.nav_links] == SITE_TABS,
              f'{relative}: 상단 네 탭 순서·문구·목적지 불일치')
        check(len(page.nav_links) == 4 and page.nav_links[2].get('data-umami-event') == 'feedback-form'
              and all(link.get('target', '_self') == '_self' for link in page.nav_links),
              f'{relative}: 상단 탭 통계·같은 창 이동 불일치')
        check(any('data-account-header' in attrs and 'data-account-site-tab' in attrs
                  for _, attrs in page.tags), f'{relative}: 계정 탭 상태 표시 설정 없음')
        current = [link for link in page.nav_links if link.get('aria-current') == 'page']
        check((len(current) == 1 and current[0].get('href') == '/games/') if relative == 'games/index.html' else not current,
              f'{relative}: 현재 페이지 탭 표시 불일치')
        logos = [attrs for tag, attrs in page.tags if tag == 'img' and attrs.get('alt') == 'Gracekin Games']
        check(len(logos) == 1 and logos[0].get('src') == '/assets/brand/logo-600.png', f'{relative}: 새 영문 로고 누락')
    # 공개 기본값의 /character/는 main과 같은 준비 안내다(대문 단추가 이리로 온다).
    # 시험판 겹침 트리에서는 캐릭터 구현 계약의 실제 만들기 화면이다. 머리말·바닥글·noindex 규칙은 둘이 같다.
    character = pages.get(root / 'character/index.html')
    if character and not preview:
        check(any(tag == 'meta' and attrs.get('name') == 'robots' and attrs.get('content') == 'noindex'
                  for tag, attrs in character.tags), '캐릭터 준비: noindex 누락')
        check(len(character.headings) == 1 and character.headings[0]['text'].strip() == '캐릭터 만들기',
              '캐릭터 준비: 제목 불일치')
        for label, href in [('모든 게임 둘러보기', '/games/'), ('커뮤니티 새 소식 보기', 'https://community.gracekingames.com/community/')]:
            check(any(link.get('href') == href and link['text'].strip() == label for link in character.links),
                  f'캐릭터 준비: {label} 링크 누락')
        check(not any(tag == 'script' and urlsplit(attrs.get('src', '')).path.startswith('/assets/character/') for tag, attrs in character.tags),
              '캐릭터 준비: 공개 기본값에 실제 만들기 스크립트가 연결됨')
    if character and preview:
        check(any(tag == 'meta' and attrs.get('name') == 'robots' and attrs.get('content') == 'noindex'
                  for tag, attrs in character.tags), '캐릭터 화면: noindex 누락')
        check(len(character.headings) == 1 and character.headings[0]['text'].strip() == '나의 꼬마 모험가',
              '캐릭터 화면: 제목 불일치')
        check(any(tag == 'script' and attrs.get('type') == 'module' and attrs.get('src') == '/assets/character/character.js'
                  for tag, attrs in character.tags), '캐릭터 화면: 만들기 스크립트 연결 누락')
        check(any(link.get('href') == '/account/?view=signin' and link['text'].strip() == '로그인하고 돌아오기' for link in character.links),
              '캐릭터 화면: 로그인하고 돌아오기 링크 누락')

    catalog = pages.get(root / 'games/index.html')
    if catalog:
        # 아바타 공방 진입은 시험판 게임 목록에만 둔다(대문은 단추 하나만 둔다). 공개 기본값의 게임 목록에는 없어야 한다.
        avatar_links = [link for link in catalog.links if link.get('data-umami-event') == 'homepage-avatar']
        if preview:
            check(len(avatar_links) == 1 and avatar_links[0].get('href') == '/games/avatar/'
                  and '캐릭터 만들기' in avatar_links[0]['text'], '게임 목록: 캐릭터 만들기 진입 링크 누락 또는 대상 불일치')
            # 링크는 문구만 두고 화살표 같은 장식 글자를 두지 않는다.
            check(not any(re.search(r'[→▸›»➜➔]', link['text']) for link in avatar_links), '게임 목록: 캐릭터 만들기 진입 링크에 화살표 장식이 있음')
        else:
            check(not avatar_links, '게임 목록: 공개 기본값에 캐릭터 만들기 공방 진입 링크가 있음')
        for game, url in GAME_URLS.items():
            links = [link for link in catalog.links if link.get('href') == f'/games/{game}/']
            check(len(links) == 2 and {link.get('data-umami-event-from') for link in links} == {'card-image', 'card-button'}, f'게임 목록: {game} 게임 소개 진입 위치·개수 불일치')
            check(all(link.get('data-umami-event') == f'homepage-{game}' for link in links), f'게임 목록: {game} 홈페이지 이동 이벤트 불일치')
            check(not any(link.get('href') == url for link in catalog.links), f'게임 목록: {game} 게임 직접 실행 링크 발견')
        filters = [attrs for tag, attrs in catalog.tags if tag == 'button' and 'data-filter' in attrs]
        check(len(filters) == 4 and {attrs.get('data-filter') for attrs in filters} == {'all', 'puzzle', 'card', 'board'}
              and all(attrs.get('aria-pressed') in {'true', 'false'} for attrs in filters), '게임 목록: 분류 필터 4개·접근성 상태 불일치')
        check('board-empty' in catalog.ids and '보드게임은 준비 중이에요. 첫 게임이 열리면 커뮤니티 새 소식으로 알려 드릴게요.' in catalog.path.read_text(),
              '게임 목록: 보드게임 빈 상태 안내 누락')
        check(any(link.get('href') == 'https://community.gracekingames.com/community/' for link in catalog.links), '게임 목록: 커뮤니티 링크 없음')
    privacy = pages.get(root / 'privacy/index.html')
    if privacy:
        check(PRIVACY_URLS.issubset({link.get('href') for link in privacy.links}), '방침 안내: 서비스별 방침 링크 누락')
    for relative in ('index.html', 'games/index.html', 'privacy/index.html', 'character/index.html'):
        page = pages.get(root / relative)
        if page:
            links = [link for link in page.footer_links if link.get('href') == '/privacy/']
            check(len(links) == 1 and links[0]['text'].strip() == '개인정보처리방침'
                  and not any(link.get('href') in PRIVACY_URLS for link in page.footer_links), f'{relative}: 통합 개인정보처리방침 바닥글 링크 불일치')
    for game, url in GAME_URLS.items():
        page = pages.get(root / f'games/{game}/index.html')
        if not page:
            continue
        rel = page.path.relative_to(root)
        web_links = [link for link in page.links if link.get('href') == url]
        if WEB_ENTRY_OPEN:
            check(len(web_links) == 1, f'{rel}: 웹 체험 링크는 1개여야 함')
            check(all('웹' in link.get('text', '') for link in web_links), f'{rel}: 웹 체험 링크 문구에 웹 표시가 없음')
            check(all(link.get('data-umami-event') == f'play-{game}' and link.get('data-umami-event-from') == 'homepage-web' for link in web_links), f'{rel}: 웹 체험 링크 이벤트 불일치')
        else:
            check(not web_links, f'{rel}: 등급분류 전에는 웹 체험 링크가 없어야 함')
            check(sum(1 for tag, attrs in page.tags if 'data-web-gate' in attrs) == 1, f'{rel}: 웹 체험 링크 대신 중단 안내가 1개여야 함')
        # tags는 span을 포함한 모든 요소를 수집하므로 출시 전 상태도 검사한다.
        stores = [(tag, attrs) for tag, attrs in page.tags if attrs.get('data-store') == 'google-play']
        check(len(stores) == 1, f'{rel}: Google Play 스토어 요소는 1개여야 함')
        for tag, attrs in stores:
            if tag == 'a':
                check(attrs.get('href', '').startswith('https://play.google.com/store/apps/details?id='), f'{rel}: Google Play 스토어 주소 불일치')
                check(attrs.get('data-umami-event') == f'store-{game}', f'{rel}: Google Play 스토어 이벤트 불일치')
            else:
                check('is-pending' in attrs.get('class', '').split() and attrs.get('aria-disabled') == 'true', f'{rel}: Google Play 스토어 준비 중 상태 불일치')
        other = next(item for item in GAME_URLS if item != game)
        for link in page.links:
            href = link.get('href', '')
            check(f'game={other}' not in href and f'/games/{other}/' not in href and urlsplit(href).hostname != urlsplit(GAME_URLS[other]).hostname, f'{rel}: 다른 게임 링크 혼입')
        check(any(f'game={game}' in link.get('href', '') and '/community/' in link.get('href', '') for link in page.links), f'{rel}: 게임별 커뮤니티 링크 없음')

    deletion_page = pages.get(root / 'community/account-deletion/index.html')
    if deletion_page:
        check(not any(tag == 'meta' and 'noindex' in attrs.get('content', '').lower()
                      for tag, attrs in deletion_page.tags), 'community/account-deletion/index.html: 계정 삭제 안내에 noindex가 있음')
    deletion_urls = {'/community/account-deletion/', 'https://community.gracekingames.com/community/account-deletion/'}
    for relative in ('index.html', 'games/index.html', 'privacy/index.html', 'character/index.html', 'community/privacy/index.html', 'community/terms/index.html', 'account/index.html'):
        page = pages.get(root / relative)
        if page:
            links = page.footer_links if relative in {'index.html', 'games/index.html', 'privacy/index.html', 'character/index.html'} else page.links
            check(any(link.get('href') in deletion_urls for link in links), f'{relative}: 계정 삭제 안내 링크 없음' + (' (바닥글)' if relative == 'index.html' else ''))

    for private_path in ('account/admin/index.html', 'community/bug-report/index.html', 'village/index.html', 'games/avatar/index.html'):
        private_page = pages.get(root / private_path)
        if private_page:
            check(any(tag == 'meta' and attrs.get('name') == 'robots' and 'noindex' in attrs.get('content', '') for tag, attrs in private_page.tags), f'{private_path}: 비공개 도구의 검색 색인 제외 없음')

    host_script = root / 'assets/community/host.js'
    if host_script.is_file():
        for issue in host_router_issues(host_script.read_text()):
            check(False, f'assets/community/host.js: {issue}')

    community_script = root / 'assets/community/community.js'
    check(community_script.is_file(), '커뮤니티 동작 파일 없음')
    if community_script.is_file():
        for cover in re.findall(r"cover:\s*'(/assets/[^']+)'", community_script.read_text()):
            resource = Path(cover.lstrip('/'))
            check((root / resource).is_file() and docker_allows(resource, docker_allowed), f'커뮤니티: 새 소식 대표 그림 {resource} 또는 운영 패키지 허용 누락')
    community_page = pages.get(root / 'community/index.html')
    if community_page:
        # 숨긴 그림도 브라우저가 미리 받으므로 게임 판별 전에는 주소를 두지 않는다.
        for tag, attrs in community_page.tags:
            if tag == 'img':
                for attr in ('src', 'srcset'):
                    check(not re.search(r'/assets/(?:slimeline/|gyeongguk/|slime-front)', attrs.get(attr, '')), '커뮤니티: 게임별 그림의 선행 요청 주소가 있음')
        tags = community_page.tags
        host_index = next((i for i, (tag, attrs) in enumerate(tags) if tag == 'script' and attrs.get('src') == '/assets/community/host.js'), len(tags))
        style_index = next((i for i, (tag, attrs) in enumerate(tags) if tag == 'link' and attrs.get('rel') == 'stylesheet'), -1)
        check(host_index < style_index, '커뮤니티: 테마 판별은 첫 스타일시트보다 먼저 실행해야 함')
        check(any(tag == 'meta' and attrs.get('name') == 'theme-color' and attrs.get('content') == '#17131f' for tag, attrs in tags), '커뮤니티: 게임 선택 화면의 기본 테마 색 누락')
        for game in GAME_URLS:
            for name in ('hero.webp', 'title.png'):
                resource = Path(f'assets/{game}/{name}')
                check((root / resource).is_file() and docker_allows(resource, docker_allowed), f'커뮤니티: {resource} 자산 또는 운영 패키지 허용 누락')
        resource = Path('assets/gyeongguk/tiles.webp')
        check((root / resource).is_file() and docker_allows(resource, docker_allowed), '커뮤니티: 경국지계 게시판 타일 또는 운영 패키지 허용 누락')
    account_script = root / 'assets/account/account.js'
    account_entry = root / 'assets/account/entry.js'
    check(account_script.is_file() and account_entry.is_file(), '공통 계정 동작 파일 없음')
    if account_entry.is_file():
        entry = account_entry.read_text()
        tokens = javascript_tokens(entry)
        origins = [value for kind, value in tokens if kind in {'string', 'template'} and value.startswith(('http:', 'https:', '//'))]
        check(origins == ['https://community.gracekingames.com'], '계정 진입: 고정 계정 출처 이외의 이동 목적지 발견')
        check('history.replaceState' in entry and entry.index('history.replaceState') < entry.index('location.replace'), '계정 진입: 이동 전에 인증값을 주소에서 제거해야 함')
        check('destination.hash' in entry and 'destination.search = clean.toString()' in entry, '계정 진입: 인증값은 이동 URL의 해시에만 전달해야 함')
    # 공지 데이터의 보관 위치·개수·특정 JS 구현 문자열에 회원 기능을 결박하지 않는다.
    # 게임별 글·댓글 접근 제어는 실제 API 독립 보안 실험에서 별도로 확인한다.
    for path in production_files(root, pages):
        content = path.read_text()
        rel = path.relative_to(root)
        if rel.as_posix() == 'assets/vendor/phaser-3.90.0.min.js':
            # 검토한 외부 라이브러리의 범용 네트워크 코드는 바이트 해시로 고정한다.
            # 다른 vendor 파일과 수정한 배포물은 일반 검사를 그대로 받는다.
            continue
        check(not any(pattern.search(content) for pattern in SECRET_PATTERNS), f'{rel}: 민감정보 의심 패턴 발견 (원문 비노출)')
        if path.suffix == '.js':
            if rel.as_posix() in {'assets/character/character.js', 'assets/character/render.js'}:
                issues = character_network_issues(content, renderer=rel.name == 'render.js')
            else:
                issues = village_network_issues(content) if rel.as_posix() == 'assets/village/village.js' else race_network_issues(content) if rel.as_posix() == 'assets/slime-race/race.js' else network_issues(content, allow_summary=rel.as_posix() == 'assets/shared/account-header.js')
            for issue in issues:
                check(False, f'{rel}: {issue}')
        if path.suffix == '.css':
            for value in css_references(content):
                inspect_resource(path, value, f'{rel} (CSS url)')
    for relative, digest in VILLAGE_VENDOR_HASHES.items():
        vendor = root / relative
        check(vendor.is_file() and hashlib.sha256(vendor.read_bytes()).hexdigest() == digest, f'{relative}: 검토한 Phaser 3.90.0 배포물·라이선스 해시 불일치')
        check(docker_allows(Path(relative), docker_allowed), f'{relative}: 운영 패키지에서 배포물·라이선스 누락')
    # 시험판에서도 대문과 게임 목록에는 마을 진입 링크를 두지 않는다.
    # 공개 기본값에서는 모든 화면에서 마을·공방으로 가는 링크(다른 호스트 주소 포함)를 막는다.
    guarded = [page for page in (home, catalog) if page] if preview else list(pages.values())
    for page in guarded:
        def enters(href: str, folder: str) -> bool:
            path = unquote(urlsplit(href).path)
            if path == '/' + folder or path.startswith(f'/{folder}/'):
                return True
            try:
                target = local_target(root, page.path, href)
            except ValueError:
                return False
            return bool(target and target[0].is_relative_to(root / folder))
        for folder, label in PREVIEW_ONLY_FOLDERS.items():
            if preview and folder != 'village':
                continue
            check(not any(enters(link.get('href', ''), folder) for link in page.links), f'{page.path.relative_to(root)}: 비공개 {label} 진입 링크 발견')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT, help='읽기 검사할 사이트 루트 (기본: 이 저장소)')
    args = parser.parse_args(argv)
    report = verify(args.root)
    if report.failures:
        print(f'검증 실패: {len(report.failures)}개 / {report.checks}개 확인')
        for failure in report.failures:
            print(f'- {failure}')
        return 1
    print(f'검증 통과: {report.checks}개 확인, {report.pages}개 페이지' + (f' (공개 기본값 닫힘 + 시험판 겹침 {report.preview_pages}개 페이지 열림)' if report.preview_pages else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
