"""API 요청 경계와 공개 파일 검사 범위의 회귀 사례."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location('verify_site', Path(__file__).resolve().parents[2] / 'scripts/verify_site.py')
SITE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SITE)


class NetworkBoundaryTests(unittest.TestCase):
    def test_same_origin_api_requests_are_allowed(self):
        for source in [
            "fetch('/api/community/session')",
            'fetch("/api/auth/sign-in/email", {method: "POST"})',
            'fetch(`/api/community/posts?game=${gameId}`)',
            'fetch(`/api${path}`, {credentials: "same-origin", ...options})',
            "window.fetch('/api/community/posts')",
        ]:
            with self.subTest(source=source):
                self.assertEqual(SITE.network_issues(source), [])

    def test_external_non_api_and_unknown_fetch_are_rejected(self):
        for source in [
            "fetch('https://gyeongguk.gracekingames.com/')",
            "fetch('//example.invalid/api/session')",
            "fetch('https://gracekingames.com/api/session')",
            "fetch('/community/data.json')",
            "fetch('/apiary/session')",
            'fetch(url)',
            "fetch('/api/../game.js')",
            "fetch('/api/%2e%2e/game.js')",
            "fetch(`/api/${fetch('https://example.invalid')}`)",
            'fetch(new Request("/api/session"))',
            'const load = fetch; load("/api/session")',
            'window["fetch"]("/api/session")',
            r"fetch('/api\\host/path')",
        ]:
            with self.subTest(source=source):
                self.assertTrue(SITE.network_issues(source))

    def test_only_fixed_account_summary_is_allowed_in_header_context(self):
        allowed = "fetch('https://community.gracekingames.com/api/account/summary', {credentials: 'include'})"
        self.assertTrue(SITE.network_issues(allowed))
        self.assertEqual(SITE.network_issues(allowed, allow_summary=True), [])
        for url in [
            'https://community.gracekingames.com/api/account/session',
            'https://community.gracekingames.com/api/account/summary?userId=other',
            'https://community.gracekingames.com/api/account/summary/',
            'https://community.gracekingames.com:444/api/account/summary',
            'http://community.gracekingames.com/api/account/summary',
            'https://community.gracekingames.com.evil.test/api/account/summary',
        ]:
            with self.subTest(url=url):
                self.assertTrue(SITE.network_issues(f"fetch('{url}')", allow_summary=True))

    def test_comments_and_user_facing_text_are_not_executed(self):
        source = '''// fetch('https://example.invalid')
        /* localStorage.setItem('posts', data); */
        const help = "fetch('/not-api') 또는 localStorage 예시";
        fetch('/api/community/posts');'''
        self.assertEqual(SITE.network_issues(source), [])

    def test_storage_and_unapproved_transports_are_rejected(self):
        for source in [
            "localStorage.setItem('posts', data)",
            "sessionStorage.setItem('token', token)",
            "window['localStorage'].getItem('posts')",
            'new XMLHttpRequest()',
            "new WebSocket('/api/events')",
            "new EventSource('/api/events')",
            "navigator.sendBeacon('/api/event', body)",
            "new Worker('/game.js')",
        ]:
            with self.subTest(source=source):
                self.assertTrue(SITE.network_issues(source))


class HostRouterTests(unittest.TestCase):
    ROUTER = """const COMMUNITY_ORIGIN = 'https://community.gracekingames.com';
    const isPages = location.hostname === 'gracekingames.com' || location.hostname === 'www.gracekingames.com';
    if (isPages) {
      const destination = new URL(COMMUNITY_ORIGIN);
      destination.pathname = location.pathname;
      destination.search = location.search;
      destination.hash = location.hash;
      location.replace(destination.href);
    }"""

    def test_only_fixed_host_navigation_is_allowed(self):
        self.assertEqual(SITE.host_router_issues(self.ROUTER), [])
        for source in [
            self.ROUTER.replace('https://community.gracekingames.com', 'https://other.invalid'),
            self.ROUTER.replace('new URL(COMMUNITY_ORIGIN)', 'new URL(location.search.slice(1))'),
            self.ROUTER + " fetch('/api/session');",
            self.ROUTER + " fetch('https://other.invalid');",
        ]:
            with self.subTest(source=source):
                self.assertTrue(SITE.host_router_issues(source))


class RaceNetworkBoundaryTests(unittest.TestCase):
    HELPER = """const API_BASE = ['https://gracekingames.com', 'https://www.gracekingames.com'].includes(location.origin) ? 'https://community.gracekingames.com' : location.origin;
    async function request(kind, payload, controller) {
      if (!['state', 'me', 'tickets', 'history'].includes(kind)) throw new Error('요청 경로 오류');
      return fetch(`${API_BASE}/api/slime-race/${kind}`, { method: payload ? 'POST' : 'GET', credentials: 'include', cache: 'no-store', signal: controller.signal });
    }"""

    def test_fixed_race_helper_is_allowed_only_in_its_context(self):
        self.assertTrue(SITE.network_issues(self.HELPER))
        self.assertEqual(SITE.race_network_issues(self.HELPER), [])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'assets/slime-race').mkdir(parents=True)
            (root / 'assets/slime-race/race.js').write_text(self.HELPER)
            (root / 'assets/unrelated.js').write_text(self.HELPER)
            failures = SITE.verify(root).failures
            self.assertFalse(any('assets/slime-race/race.js:' in failure for failure in failures))
            self.assertTrue(any('assets/unrelated.js: 같은 출처' in failure for failure in failures))

    def test_namespace_origin_guard_credentials_and_extra_calls_are_rejected(self):
        mutations = [
            self.HELPER.replace('/api/slime-race/', '/api/account/'),
            self.HELPER.replace('https://community.gracekingames.com', 'https://community.gracekingames.com.evil.test'),
            self.HELPER.replace('https://gracekingames.com\',', 'http://gracekingames.com\','),
            self.HELPER.replace('location.origin)', 'location.hostname)'),
            self.HELPER.replace("'https://www.gracekingames.com'", "'https://evil.test'"),
            self.HELPER.replace("'tickets'", "'unknown'"),
            self.HELPER.replace("if (!['state', 'me', 'tickets', 'history'].includes(kind))", 'if (false)'),
            self.HELPER.replace("credentials: 'include'", "credentials: 'omit'"),
            self.HELPER.replace("cache: 'no-store'", "cache: 'default'"),
            self.HELPER + " API_BASE = 'https://evil.test';",
            self.HELPER.replace('return fetch', "kind = '../auth/session'; return fetch"),
            self.HELPER.replace('${kind}', '${kind + "/../auth/session"}'),
            self.HELPER + " fetch('https://community.gracekingames.com/api/auth/sign-in/email');",
            self.HELPER + " fetch(url);",
            self.HELPER + " localStorage.setItem('ticket', 'saved');",
        ]
        for source in mutations:
            with self.subTest(source=source):
                self.assertTrue(SITE.race_network_issues(source))


class PublicAssetTests(unittest.TestCase):
    def test_docker_requires_copy_for_each_allowed_operational_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.dockerignore').write_text('**\n!Dockerfile\n!.dockerignore\n!package.json\n!package-lock.json\n!index.html\n!privacy/\n!privacy/index.html\n!scripts/\n!scripts/guardian-review.mjs\n')
            dockerfile = root / 'Dockerfile'
            dockerfile.write_text('FROM node:24\nCOPY index.html ./index.html\nCOPY scripts/guardian-review.mjs ./scripts/guardian-review.mjs\n')
            missing = 'privacy: Dockerfile COPY에서 운영 경로 누락'
            failures = SITE.verify(root).failures
            self.assertEqual([failure for failure in failures if 'COPY에서 운영 경로 누락' in failure], [missing])
            original = dockerfile.read_text()
            for ignored in ['# COPY privacy/ ./privacy/\n', 'COPY index.html ./privacy/\n', 'COPY --from=builder privacy/ ./privacy/\n']:
                with self.subTest(ignored=ignored):
                    dockerfile.write_text(original + ignored)
                    self.assertIn(missing, SITE.verify(root).failures)
            dockerfile.write_text(original + 'COPY privacy/ ./privacy/\n')
            self.assertFalse(any('COPY에서 운영 경로 누락' in failure for failure in SITE.verify(root).failures))
            dockerfile.write_text('FROM node:24\nCOPY privacy/ ./privacy/\nCOPY scripts/guardian-review.mjs ./scripts/guardian-review.mjs\n')
            self.assertIn('index.html: Dockerfile COPY에서 운영 경로 누락', SITE.verify(root).failures)

    def test_docker_copy_supports_multiple_sources_json_options_and_continuations(self):
        for source in [
            'COPY account/ privacy/ ./',
            'COPY ["account/", "privacy/", "./"]',
            'COPY --chown=node:node account/ \\\n privacy/ ./',
        ]:
            with self.subTest(source=source):
                self.assertEqual(SITE.docker_copy_roots(source), {'account', 'privacy'})

    def test_docker_requires_server_module_and_asset_parent_allowances(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'server').mkdir()
            (root / 'server/grain.js').write_text('')
            (root / 'assets/currency').mkdir(parents=True)
            (root / 'assets/currency/coin.webp').write_bytes(b'')
            (root / 'index.html').write_text('<img src="/assets/currency/coin.webp">')
            manifest = root / '.dockerignore'
            manifest.write_text('**\n!index.html\n!server/\n!assets/\n!assets/currency/coin.webp\n')
            failures = SITE.verify(root).failures
            self.assertIn('server/grain.js: 운영 패키지에서 서버 파일 누락', failures)
            self.assertIn('index.html (img.src): 운영 패키지에서 내부 자산 누락', failures)
            manifest.write_text(manifest.read_text() + '!server/grain.js\n!assets/currency/\n')
            failures = SITE.verify(root).failures
            self.assertNotIn('server/grain.js: 운영 패키지에서 서버 파일 누락', failures)
            self.assertNotIn('index.html (img.src): 운영 패키지에서 내부 자산 누락', failures)

    def test_summary_exception_is_limited_to_the_shared_header_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'assets/shared').mkdir(parents=True)
            source = "fetch('https://community.gracekingames.com/api/account/summary', {credentials: 'include'})"
            (root / 'assets/shared/account-header.js').write_text(source)
            (root / 'assets/other.js').write_text(source)
            failures = SITE.verify(root).failures
            self.assertFalse(any('assets/shared/account-header.js: 같은 출처' in failure for failure in failures))
            self.assertTrue(any('assets/other.js: 같은 출처' in failure for failure in failures))

    def test_css_assets_and_imports_are_collected(self):
        source = '''/* url('/missing-commented.png') */
        @import "base.css";
        .hero {background: url('/assets/hero.webp')}
        .icon {mask-image: url(../icon.svg#symbol)}'''
        self.assertEqual(SITE.css_references(source), ['/assets/hero.webp', '../icon.svg#symbol', 'base.css'])

    def test_asset_escape_is_rejected_and_fragment_keeps_current_document(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / 'community').mkdir()
            page = root / 'community/index.html'
            page.write_text('<main id="content"></main>')
            self.assertEqual(SITE.local_target(root, page, '#content'), (page, 'content'))
            with self.assertRaises(ValueError):
                SITE.local_target(root, page, '../../private.txt')

    def test_private_and_server_directories_do_not_enter_production_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            expected = root / 'assets/community.js'
            for relative in ['assets/community.js', 'server/app.js', 'server/test/key.js', 'node_modules/tool.js', '.data/db.js', '.handoff/token.js', 'tests/security-review/fixture.js']:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('')
            self.assertEqual(SITE.production_files(root, {}), [expected])


class StoreLaunchTests(unittest.TestCase):
    STORE = '<span class="button button-store is-pending" data-store="google-play" role="status" aria-disabled="true"><span>Google Play 출시 준비 중</span></span>'
    WEB = '<p class="web-gate" data-web-gate role="note">웹 체험은 국내 등급분류가 끝날 때까지 쉬어요.</p>'
    DELETION = '<a href="/community/account-deletion/">계정 삭제 안내</a>'

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        hero = ('<section class="gb-home-intro" aria-labelledby="hero-title">'
                '<h1 id="hero-title">모험의 세계로, <br>함께 떠나요.</h1>'
                '<a href="/character/" data-umami-event="hero-character">캐릭터 생성 게임으로 시작하기</a></section>')
        cards = ''.join(f'<a href="/games/{game}/" data-umami-event="homepage-{game}" data-umami-event-from="{position}">게임 홈페이지 →</a>'
                        for game in SITE.GAME_URLS for position in ('card-image', 'card-button'))
        picture = ('<picture><source media="(max-aspect-ratio: 1/1)" width="2160" height="3240" sizes="100vw" srcset="'
                   + ', '.join(f'/assets/home/hero-tall-{size}.webp {size}w' for size in (720, 1080, 1440, 2160))
                   + '"><source media="(max-aspect-ratio: 3/2)" width="3840" height="2560" sizes="100vw" srcset="'
                   + ', '.join(f'/assets/home/hero-wide-{size}.webp {size}w' for size in (1600, 2560, 3840))
                   + '"><source width="5120" height="2324" sizes="100vw" srcset="'
                   + ', '.join(f'/assets/home/hero-pano-{size}.webp {size}w' for size in (1920, 2560, 3840, 5120))
                   + '"><img src="/assets/home/hero-pano-1920.webp" width="5120" height="2324" sizes="100vw" fetchpriority="high" srcset="'
                   + ', '.join(f'/assets/home/hero-pano-{size}.webp {size}w' for size in (1920, 2560, 3840, 5120)) + '"></picture>')
        self.write('index.html', f'{picture}<main>{hero}</main><footer>{self.DELETION}<a href="/privacy/">개인정보처리방침</a></footer>')
        filters = ''.join(f'<button data-filter="{category}" aria-pressed="false">{label}</button>' for category, label in [('all', '전체'), ('puzzle', '퍼즐'), ('card', '카드 대전'), ('board', '보드게임')])
        avatar = '<a href="/games/avatar/" data-umami-event="homepage-avatar">캐릭터 만들기</a>'
        # 공개 기본값의 게임 목록에는 공방 진입 링크가 없고, 시험판 게임 목록(preview/)에만 있다.
        catalog = lambda entry: cards + entry + filters + '<div id="board-empty">보드게임은 준비 중이에요. 첫 게임이 열리면 커뮤니티 새 소식으로 알려 드릴게요.</div><a href="https://community.gracekingames.com/community/">커뮤니티</a>' + '<footer>' + self.DELETION + '<a href="/privacy/">개인정보처리방침</a></footer>'
        self.write('games/index.html', catalog(''))
        self.write('preview/games/index.html', catalog(avatar))
        self.write('privacy/index.html', ''.join(f'<a href="{url}">방침</a>' for url in SITE.PRIVACY_URLS) + '<footer>' + self.DELETION + '<a href="/privacy/">개인정보처리방침</a></footer>')
        # 공개 기본값의 /character/는 main과 같은 준비 안내이고, 실제 만들기 화면은 preview/에 둔다.
        self.write('character/index.html', '<meta name="robots" content="noindex"><h1>캐릭터 만들기</h1>'
                   '<a href="/games/">모든 게임 둘러보기</a><a href="https://community.gracekingames.com/community/">커뮤니티 새 소식 보기</a>'
                   '<footer>' + self.DELETION + '<a href="/privacy/">개인정보처리방침</a></footer>')
        self.write('preview/character/index.html', '<meta name="robots" content="noindex"><h1>나의 꼬마 모험가</h1>'
                   '<script type="module" src="/assets/character/character.js"></script><a href="/account/?view=signin">로그인하고 돌아오기</a>'
                   '<footer>' + self.DELETION + '<a href="/privacy/">개인정보처리방침</a></footer>')
        for relative in ('index.html', 'games/index.html', 'privacy/index.html', 'character/index.html', 'preview/games/index.html', 'preview/character/index.html'):
            tabs = ''.join(f'<a href="{url}"' + (' aria-current="page"' if relative.endswith('games/index.html') and label == '모든 게임' else '')
                           + (' data-umami-event="feedback-form"' if label == '의견 보내기' else '') + f'>{label}</a>'
                           for label, url in SITE.SITE_TABS)
            nav = '<nav>' + tabs + '</nav><div data-account-header data-account-site-tab></div>'
            logo = '<img src="/assets/brand/logo-600.png" alt="Gracekin Games">'
            self.write(relative, nav + logo + (self.root / relative).read_text())
        self.write('.dockerignore', '!assets/\n!assets/home/\n!assets/brand/\n' + ''.join(f'!{relative}\n' for relative in SITE.HOME_IMAGES + SITE.BRAND_IMAGES))
        for relative in SITE.HOME_IMAGES + SITE.BRAND_IMAGES:
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'')
        for game, url in SITE.GAME_URLS.items():
            self.write(f'games/{game}/index.html', self.STORE + self.WEB.format(game=game, url=url)
                       + f'<a href="/community/?game={game}">커뮤니티</a>')
        for relative in ('community/privacy/index.html', 'community/terms/index.html', 'account/index.html'):
            self.write(relative, self.DELETION)
        self.write('community/account-deletion/index.html', '<main><h1>계정 삭제 안내</h1></main>')
        for relative in ('preview/games/avatar/index.html', 'preview/village/index.html'):
            self.write(relative, '<meta name="robots" content="noindex, nofollow"><meta name="referrer" content="no-referrer"><main></main>')
        self.write('_config.yml', 'exclude:\n  - preview\n')

    def write(self, relative, source):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)

    def change(self, relative, before, after):
        path = self.root / relative
        source = path.read_text()
        self.assertIn(before, source)
        path.write_text(source.replace(before, after))

    def launch_failures(self):
        # 자산·계정 API가 없는 최소 문서 픽스처에서 출시 동선 검사만 확인한다.
        return [failure for failure in SITE.verify(self.root).failures
                if any(marker in failure for marker in ('웹 체험 링크', 'Google Play 스토어', '계정 삭제 안내', '필수 페이지 없음: community/account-deletion/index.html', '대문:', '게임 목록:', '방침 안내:', '통합 개인정보처리방침', '상단 네 탭', '상단 탭', '계정 탭 상태', '현재 페이지 탭', '새 영문 로고', '로고:', '캐릭터 준비:', '캐릭터 화면:', '필수 페이지 없음: character/index.html',
                                                           '비공개 시험판', '비공개 아바타 공방', '비공개 마을', '시험판 화면', '_config.yml'))]

    def test_pending_store_and_web_trial_links_are_allowed(self):
        self.assertEqual(self.launch_failures(), [])

    def test_avatar_entry_must_open_the_workshop_on_the_current_host(self):
        # 공방 진입 링크는 시험판 게임 목록(preview/)에만 있으므로 그 화면에서 본다.
        self.change('preview/games/index.html', 'href="/games/avatar/"', 'href="https://community.gracekingames.com/games/avatar/"')
        self.assertIn('시험판(preview/ 겹침) 게임 목록: 캐릭터 만들기 진입 링크 누락 또는 대상 불일치', self.launch_failures())

    def test_avatar_entry_has_no_arrow_decoration(self):
        self.change('preview/games/index.html', '>캐릭터 만들기</a>', '>캐릭터 만들기 <span aria-hidden="true">→</span></a>')
        self.assertIn('시험판(preview/ 겹침) 게임 목록: 캐릭터 만들기 진입 링크에 화살표 장식이 있음', self.launch_failures())

    def test_public_default_keeps_character_workshop_and_village_closed(self):
        avatar = '<a href="/games/avatar/" data-umami-event="homepage-avatar">캐릭터 만들기</a>'
        original = (self.root / 'games/index.html').read_text()
        self.write('games/index.html', original.replace('<footer>', avatar + '<footer>'))
        failures = self.launch_failures()
        self.assertIn('게임 목록: 공개 기본값에 캐릭터 만들기 공방 진입 링크가 있음', failures)
        self.assertIn('games/index.html: 비공개 아바타 공방 진입 링크 발견', failures)
        self.write('games/index.html', original)
        for relative, link, expected in [
            ('index.html', '<a href="/village/">마을</a>', 'index.html: 비공개 마을 진입 링크 발견'),
            ('account/index.html', '<a href="/games/avatar/">공방</a>', 'account/index.html: 비공개 아바타 공방 진입 링크 발견'),
            ('account/index.html', '<a href="https://community.gracekingames.com/village/">마을</a>', 'account/index.html: 비공개 마을 진입 링크 발견'),
        ]:
            before = (self.root / relative).read_text()
            self.write(relative, before + link)
            self.assertIn(expected, self.launch_failures())
            self.write(relative, before)
        for relative, expected in [
            ('games/avatar/index.html', 'games/avatar/: 비공개 시험판 아바타 공방 화면이 공개 경로에 있음 (preview/ 아래에 둬야 함)'),
            ('village/index.html', 'village/: 비공개 시험판 마을 화면이 공개 경로에 있음 (preview/ 아래에 둬야 함)'),
        ]:
            self.write(relative, '<meta name="robots" content="noindex, nofollow"><main></main>')
            self.assertIn(expected, self.launch_failures())
            (self.root / relative).unlink()
        self.assertEqual(self.launch_failures(), [])

    def test_public_character_page_must_not_load_the_real_builder(self):
        self.change('character/index.html', '<footer>', '<script type="module" src="/assets/character/character.js"></script><footer>')
        self.assertIn('캐릭터 준비: 공개 기본값에 실제 만들기 스크립트가 연결됨', self.launch_failures())

    def test_preview_screens_stay_out_of_pages_and_the_production_image(self):
        self.write('_config.yml', 'exclude:\n  - reports\n')
        self.assertIn('_config.yml: preview/ 를 GitHub Pages 게시에서 제외해야 함', self.launch_failures())
        self.write('_config.yml', 'exclude:\n  - preview\n')
        dockerignore = (self.root / '.dockerignore').read_text()
        self.write('.dockerignore', dockerignore + '!preview/\n!preview/village/index.html\n')
        self.assertIn('preview/: 비공개 시험판 화면이 운영 패키지에 들어감', self.launch_failures())
        self.write('.dockerignore', dockerignore)
        for relative in ('preview/games/avatar/index.html', 'preview/village/index.html'):
            original = (self.root / relative).read_text()
            (self.root / relative).unlink()
            self.assertIn(f'시험판 화면 없음: {relative}', self.launch_failures())
            self.write(relative, original.replace('noindex, nofollow', 'index'))
            self.assertIn(f"시험판(preview/ 겹침) {relative.removeprefix('preview/')}: 비공개 도구의 검색 색인 제외 없음", SITE.verify(self.root).failures)
            self.write(relative, original)
        self.assertEqual(self.launch_failures(), [])

    def test_avatar_renderer_dependency_requires_docker_permission(self):
        self.write('assets/avatar/art/pose.js', 'export const pose = {};')
        self.assertIn('assets/avatar/art/pose.js: 공방 자산의 운영 패키지 허용 누락', SITE.verify(self.root).failures)

    def test_home_rejects_remaining_race_section_and_references(self):
        original = (self.root / 'index.html').read_text()
        for remaining in [
            '<section id="slime-race"></section>',
            '<div class="notice sr-arena"></div>',
            '<a href="#slime-race">경기장</a>',
            '<script src="/assets/slime-race/race.js?v=1"></script>',
            '<link rel="stylesheet" href="/assets/slime-race/race.css?v=1">',
        ]:
            with self.subTest(remaining=remaining):
                self.write('index.html', original + remaining)
                self.assertTrue(any('대문: 레이스' in failure for failure in self.launch_failures()))

    def test_home_rejects_wrong_heading_and_accessibility_name(self):
        original = (self.root / 'index.html').read_text()
        for before, after in [
            ('모험의 세계로,', '보드게임 세상으로,'),
            ('<br>함께 떠나요.', ''),
            ('aria-labelledby="hero-title"', 'aria-labelledby="missing"'),
            ('id="hero-title"', ''),
            ('</main>', '<h1>모험의 세계로, 함께 떠나요.</h1></main>'),
            ('class="gb-home-intro"', 'class="gb-stage"'),
        ]:
            with self.subTest(after=after):
                self.write('index.html', original.replace(before, after))
                self.assertTrue(any('대문:' in failure for failure in self.launch_failures()))

    def test_home_rejects_missing_duplicate_or_misdirected_hero_buttons(self):
        original = (self.root / 'index.html').read_text()
        for event, label in [('hero-character', '캐릭터 생성 게임으로 시작하기')]:
            for before, after in [
                (f'data-umami-event="{event}"', 'data-umami-event="wrong-event"'),
                (label, '잘못된 문구'),
                ('</main>', f'<a href="/character/" data-umami-event="{event}">{label}</a></main>'),
                ('href="/character/"', 'href="#letter"'),
            ]:
                with self.subTest(event=event, after=after):
                    self.write('index.html', original.replace(before, after))
                    self.assertTrue(any(f'대문: {event} 단추' in failure for failure in self.launch_failures()))

    def test_home_requires_all_hero_images_and_docker_permissions(self):
        for relative in SITE.HOME_IMAGES + SITE.BRAND_IMAGES:
            prefix = '대문' if relative in SITE.HOME_IMAGES else '로고'
            with self.subTest(relative=relative):
                (self.root / relative).unlink()
                self.assertIn(f'{prefix}: {relative} 자산 또는 운영 패키지 허용 누락', self.launch_failures())
                (self.root / relative).write_bytes(b'')
                original = (self.root / '.dockerignore').read_text()
                self.write('.dockerignore', original.replace('!' + relative, relative))
                self.assertIn(f'{prefix}: {relative} 자산 또는 운영 패키지 허용 누락', self.launch_failures())
                self.write('.dockerignore', original)

    def test_home_rejects_old_copy_and_buttons_and_requires_catalog_tab(self):
        original = (self.root / 'index.html').read_text()
        for remaining in ['<p class="gb-hero-subtitle">설명</p>', '<p class="gb-hero-brand">GRACEKIN GAMES</p>',
                          '<a href="/games/" data-umami-event="hero-games">게임 둘러보기</a>',
                          '<a href="https://community.gracekingames.com/community/" data-umami-event="hero-community">커뮤니티 둘러보기</a>']:
            self.write('index.html', original + remaining)
            self.assertIn('대문: 이전 설명·단추가 남아 있음', self.launch_failures())
        self.write('index.html', original.replace('href="/games/"', 'href="/wrong/"'))
        self.assertIn('대문: 모든 게임 상단 메뉴 없음', self.launch_failures())

    def test_site_tabs_require_order_urls_feedback_tracking_and_account_tab_states(self):
        for relative in ('index.html', 'games/index.html', 'privacy/index.html', 'character/index.html'):
            original = (self.root / relative).read_text()
            for before, after, expected in [
                ('>모든 게임</a>', '>커뮤니티</a>', '상단 네 탭'),
                ('href="/account/"', 'href="/wrong/"', '상단 네 탭'),
                ('href="https://community.gracekingames.com/community/"', 'href="/wrong/"', '상단 네 탭'),
                (f'href="{SITE.FEEDBACK_URL}"', 'href="#letter"', '상단 네 탭'),
                ('data-umami-event="feedback-form"', '', '상단 탭'),
                ('data-umami-event="feedback-form"', 'data-umami-event="feedback-form" target="_blank"', '상단 탭'),
                ('data-account-site-tab', '', '계정 탭 상태'),
                ('alt="Gracekin Games"', 'alt=""', '새 영문 로고'),
                (' aria-current="page"', '', '현재 페이지 탭') if relative == 'games/index.html' else
                ('>모든 게임</a>', ' aria-current="page">모든 게임</a>', '현재 페이지 탭'),
            ]:
                with self.subTest(relative=relative, expected=expected, after=after):
                    self.write(relative, original.replace(before, after))
                    self.assertTrue(any(expected in failure for failure in self.launch_failures()))
            # 목적지·문구가 모두 맞아도 탭 순서를 바꾸면 실패해야 한다.
            self.write(relative, original.replace('<nav>', '<nav><a href="/account/">내 계정</a>').replace('<a href="/account/">내 계정</a></nav>', '</nav>'))
            self.assertTrue(any('상단 네 탭' in failure for failure in self.launch_failures()))
            self.write(relative, original)

    def test_character_requires_page_noindex_heading_and_both_links(self):
        # 공개 기본값의 준비 안내 검사(main e5af891과 같다).
        relative = 'character/index.html'
        original = (self.root / relative).read_text()
        (self.root / relative).unlink()
        self.assertIn(f'필수 페이지 없음: {relative}', self.launch_failures())
        for before, after, expected in [
            ('content="noindex"', 'content="index"', 'noindex'),
            ('<h1>캐릭터 만들기</h1>', '', '제목'),
            ('모든 게임 둘러보기', '다른 문구', '모든 게임 둘러보기'),
            ('커뮤니티 새 소식 보기', '다른 문구', '커뮤니티 새 소식 보기'),
        ]:
            self.write(relative, original.replace(before, after))
            self.assertTrue(any(failure.startswith('캐릭터 준비:') and expected in failure for failure in self.launch_failures()))

    def test_character_requires_page_noindex_heading_script_and_login_link(self):
        # 실제 만들기 화면은 시험판 화면(preview/)에 있다. 겹침 통과가 같은 네 가지를 본다.
        relative = 'preview/character/index.html'
        original = (self.root / relative).read_text()
        (self.root / relative).unlink()
        self.assertIn(f'시험판 화면 없음: {relative}', self.launch_failures())
        for before, after, expected in [
            ('content="noindex"', 'content="index"', 'noindex'),
            ('<h1>나의 꼬마 모험가</h1>', '', '제목'),
            ('type="module" src="/assets/character/character.js"', 'src="/assets/character/other.js"', '만들기 스크립트'),
            ('로그인하고 돌아오기', '다른 문구', '로그인하고 돌아오기'),
        ]:
            self.write(relative, original.replace(before, after))
            self.assertTrue(any('캐릭터 화면:' in failure and expected in failure for failure in self.launch_failures()))

    def test_home_rejects_wrong_picture_order_and_default(self):
        original = (self.root / 'index.html').read_text()
        for before, after in [
            ('(max-aspect-ratio: 1/1)', '(max-aspect-ratio: 3/2)'),
            ('(max-aspect-ratio: 3/2)', '(max-aspect-ratio: 2/1)'),
            ('<source width="5120"', '<source media="(min-width: 100px)" width="5120"'),
            ('src="/assets/home/hero-pano-1920.webp"', 'src="/assets/home/hero-wide-1600.webp"'),
        ]:
            with self.subTest(after=after):
                self.write('index.html', original.replace(before, after))
                self.assertTrue(any('picture 구성' in failure or '기본 이미지' in failure for failure in self.launch_failures()))

    def test_home_rejects_wrong_variant_srcset_size_and_priority(self):
        original = (self.root / 'index.html').read_text()
        for before, after in [
            ('hero-pano-5120.webp 5120w', 'hero-wide-3840.webp 3840w'),
            ('hero-wide-1600.webp 1600w', 'hero-wide-1600.webp 1200w'),
            ('hero-tall-720.webp 720w, ', ''),
            ('height="2324"', 'height="2560"'),
            ('sizes="100vw"', 'sizes="50vw"'),
            ('fetchpriority="high"', 'fetchpriority="low"'),
        ]:
            with self.subTest(after=after):
                self.write('index.html', original.replace(before, after))
                self.assertTrue(any('srcset 불일치' in failure or '이미지 크기·우선순위' in failure for failure in self.launch_failures()))

    def test_home_rejects_remaining_stage_game_entry(self):
        self.change('index.html', '</main>', '<a href="/games/slimeline/" data-umami-event="homepage-slimeline" data-umami-event-from="stage">홈페이지 보기</a></main>')
        self.assertIn('대문: 개별 게임 진입 링크가 남아 있음', self.launch_failures())

    def test_home_rejects_game_cards_and_old_section(self):
        original = (self.root / 'index.html').read_text()
        for remaining in ['<section id="games"></section>', '<article class="gb-game"></article>']:
            self.write('index.html', original + remaining)
            self.assertIn('대문: 게임 카드·목록이 남아 있음', self.launch_failures())

    def test_catalog_rejects_missing_filters_and_card_events(self):
        original = (self.root / 'games/index.html').read_text()
        for before, after, expected in [
            ('data-filter="board"', 'data-filter="other"', '분류 필터'),
            ('id="board-empty"', 'id="missing"', '빈 상태'),
            ('data-umami-event-from="card-image"', 'data-umami-event-from="stage"', '진입 위치'),
            ('data-umami-event="homepage-slimeline"', 'data-umami-event="wrong"', '이동 이벤트'),
        ]:
            with self.subTest(expected=expected):
                self.write('games/index.html', original.replace(before, after))
                self.assertTrue(any(expected in failure for failure in self.launch_failures()))

    def test_privacy_requires_each_service_link_and_consolidated_footer(self):
        original = (self.root / 'privacy/index.html').read_text()
        for url in SITE.PRIVACY_URLS:
            self.write('privacy/index.html', original.replace(url, 'https://example.com/'))
            self.assertIn('방침 안내: 서비스별 방침 링크 누락', self.launch_failures())
        self.write('privacy/index.html', original)
        self.change('index.html', 'href="/privacy/"', 'href="https://community.gracekingames.com/community/privacy/"')
        self.assertIn('index.html: 통합 개인정보처리방침 바닥글 링크 불일치', self.launch_failures())

    def test_published_store_links_are_allowed(self):
        for game in SITE.GAME_URLS:
            store = f'<a class="button button-store" data-store="google-play" href="https://play.google.com/store/apps/details?id=com.example.{game}" data-umami-event="store-{game}" data-umami-event-from="homepage-hero">Google Play에서 받기</a>'
            self.change(f'games/{game}/index.html', self.STORE, store)
        self.assertEqual(self.launch_failures(), [])

    def test_web_entry_closed_requires_notice_and_no_link(self):
        relative = 'games/slimeline/index.html'
        original = (self.root / relative).read_text()
        web = self.WEB.format(game='slimeline', url=SITE.GAME_URLS['slimeline'])
        link = f'<a href="{SITE.GAME_URLS["slimeline"]}">웹에서 체험하기</a>'
        for before, after in [(web, ''), (web, web + web), (web, web + link)]:
            with self.subTest(after=after):
                self.write(relative, original.replace(before, after))
                self.assertTrue(any('웹 체험' in failure for failure in self.launch_failures()))

    def test_store_requires_one_element_and_disabled_pending_state(self):
        relative = 'games/slimeline/index.html'
        original = (self.root / relative).read_text()
        for before, after in [(self.STORE, ''), (self.STORE, self.STORE + self.STORE),
                              ('is-pending', 'not-pending'), ('aria-disabled="true"', 'aria-disabled="false"')]:
            with self.subTest(after=after):
                self.write(relative, original.replace(before, after))
                self.assertTrue(any('Google Play 스토어' in failure for failure in self.launch_failures()))

    def test_store_anchor_requires_play_url_and_matching_event(self):
        relative = 'games/slimeline/index.html'
        original = (self.root / relative).read_text()
        for url, event in [('https://play.google.com.evil.invalid/store/apps/details?id=game', 'store-slimeline'),
                           ('https://play.google.com/store/apps/details?id=game', 'store-gyeongguk')]:
            with self.subTest(url=url, event=event):
                store = f'<a data-store="google-play" href="{url}" data-umami-event="{event}">Google Play에서 받기</a>'
                self.write(relative, original.replace(self.STORE, store))
                self.assertTrue(any('Google Play 스토어' in failure for failure in self.launch_failures()))

    def test_account_deletion_page_must_exist_and_allow_indexing(self):
        relative = 'community/account-deletion/index.html'
        (self.root / relative).unlink()
        self.assertIn(f'필수 페이지 없음: {relative}', self.launch_failures())
        for name in ('robots', 'googlebot'):
            with self.subTest(name=name):
                self.write(relative, f'<meta name="{name}" content="NOINDEX, follow">')
                self.assertTrue(any('noindex' in failure for failure in self.launch_failures()))

    def test_account_deletion_links_are_required_on_all_entry_pages(self):
        for relative in ('index.html', 'community/privacy/index.html', 'community/terms/index.html', 'account/index.html'):
            with self.subTest(relative=relative):
                original = (self.root / relative).read_text()
                self.write(relative, original.replace(self.DELETION, ''))
                self.assertTrue(any(failure.startswith(f'{relative}: 계정 삭제 안내 링크 없음') for failure in self.launch_failures()))
                self.write(relative, original)

    def test_home_account_deletion_link_must_be_in_footer(self):
        self.change('index.html', f'<footer>{self.DELETION}', self.DELETION + '<footer>')
        self.assertIn('index.html: 계정 삭제 안내 링크 없음 (바닥글)', self.launch_failures())

    def test_official_community_account_deletion_url_is_allowed(self):
        for relative in ('index.html', 'community/privacy/index.html', 'community/terms/index.html', 'account/index.html'):
            self.change(relative, 'href="/community/account-deletion/"', 'href="https://community.gracekingames.com/community/account-deletion/"')
        self.assertEqual(self.launch_failures(), [])


class FontSystemTests(unittest.TestCase):
    def test_home_stylesheet_cannot_use_race_font(self):
        issues = SITE.font_css_issues('.gb-hero h1{font-family:var(--font-race)}', 'assets/home/home.css')
        self.assertIn('--font-race는 슬라임 레이스 화면에서만 허용', issues)

    def test_role_variables_globals_and_shorthand_metrics_are_allowed(self):
        for property_name, value in [
            ('font-family', 'var(--font-body)'),
            ('font-family', 'var( --font-display ) !important'),
            ('font-family', 'inherit'),
            ('font-family', 'initial'),
            ('font', 'inherit'),
            ('font', 'initial'),
            ('font', 'var(--font-body)'),
            ('font', '16px var(--font-body)'),
            ('font', '600 1rem/1.75 var(--font-body)'),
            ('font', 'italic small-caps 500 16px / 24px var(--font-display)'),
            ('font', 'normal medium/normal var(--font-body) !important'),
            ('font', 'clamp(14px, 2vw, 18px)/calc(1 + .5) var(--font-body)'),
            ('font', 'var(--text-size)/var(--text-leading) var(--font-body)'),
        ]:
            with self.subTest(property_name=property_name, value=value):
                self.assertTrue(SITE.font_value_allowed(property_name, value))

    def test_direct_fonts_fallbacks_and_invalid_shorthand_are_rejected(self):
        for property_name, value in [
            ('font-family', 'Georgia, serif'),
            ('font-family', 'system-ui'),
            ('font-family', 'var(--font-body), sans-serif'),
            ('font-family', 'var(--font-body, Arial)'),
            ('font-family', 'var(--other)'),
            ('font-family', 'unset'),
            ('font', '16px/1.5 Georgia, serif'),
            ('font', '16px var(--font-body), Georgia'),
            ('font', 'Georgia 16px var(--font-body)'),
            ('font', '16px/1.5 18px var(--font-body)'),
            ('font', 'bold var(--font-body)'),
            ('font', 'caption'),
        ]:
            with self.subTest(property_name=property_name, value=value):
                self.assertFalse(SITE.font_value_allowed(property_name, value))

    def test_actual_css_declarations_are_checked_without_matching_comment_or_content(self):
        allowed = '''/* font-family: Georgia; */
        .example::before {content: "예시; font-family: Georgia;"}
        @media (max-width: 600px) {.copy {FONT: 500 16px/1.6 var(--font-body)}}'''
        self.assertEqual(SITE.font_css_issues(allowed, 'assets/example.css'), [])
        for source in ['.copy {font-family: Georgia}', 'font:16px serif', '@media print {.copy {font-family: Arial !important}}']:
            with self.subTest(source=source):
                self.assertTrue(SITE.font_css_issues(source, 'assets/example.css'))

    def test_google_font_requests_are_centralized(self):
        source = "@import url('https://fonts.googleapis.com/css2?family=Cinzel');"
        self.assertEqual(SITE.font_css_issues(source, SITE.FONT_STYLESHEET), [])
        for source in [source, '@import "https://fonts.googleapis.com/css2?family=Cinzel";', 'a{src:url(https://fonts.gstatic.com/test.woff2)}']:
            with self.subTest(source=source):
                self.assertTrue(SITE.font_css_issues(source, 'assets/example.css'))

    def test_handwriting_has_only_the_registered_usage_exceptions(self):
        source = '.copy{font-family:var(--font-hand)}'
        for path in ['games/slimeline/style.css', 'games/slimeline/index.html', 'assets/community/community.css', SITE.FONT_STYLESHEET]:
            with self.subTest(path=path):
                self.assertEqual(SITE.font_css_issues(source, path), [])
        for path in ['assets/example.css', 'games/gyeongguk/style.css', 'community/index.html']:
            with self.subTest(path=path):
                self.assertTrue(SITE.font_css_issues(source, path))

    def font_page_failures(self, root, relative, source):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
        report = SITE.Report()
        SITE.verify_fonts(root, {path: SITE.Page(path)}, report)
        return report.failures

    def test_page_requires_shared_font_link_before_other_stylesheets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shared = '<link rel="stylesheet" href="/assets/shared/fonts.css">'
            self.assertEqual(self.font_page_failures(root, 'index.html', shared), [])
            for source in ['', '<link rel="stylesheet" href="other.css">' + shared]:
                with self.subTest(source=source):
                    self.assertTrue(self.font_page_failures(root, 'index.html', source))

    def test_html_style_element_attribute_and_google_links_are_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shared = '<link rel="stylesheet" href="/assets/shared/fonts.css">'
            allowed = shared + '<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
            self.assertEqual(self.font_page_failures(root, 'index.html', allowed), [])
            for extra in [
                '<style>h1{font-family:Georgia}</style>',
                '<p style="font:16px Arial">본문</p>',
                '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Cinzel">',
                '<link rel="preconnect" href="https://fonts.googleapis.com/css2?family=Cinzel">',
            ]:
                with self.subTest(extra=extra):
                    self.assertTrue(self.font_page_failures(root, 'index.html', shared + extra))

    def test_root_and_account_css_are_checked_but_private_fixtures_are_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            public = ['theme.css', 'account/new.css', 'account/admin/new.css']
            private = ['server/theme.css', 'node_modules/tool/theme.css', 'tests/fixture.css']
            for relative in public + private:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('body{font-family:Georgia}')
            report = SITE.Report()
            SITE.verify_fonts(root, {}, report)
            self.assertEqual(len(report.failures), len(public))
            for relative in public:
                self.assertTrue(any(failure.startswith(relative + ':') for failure in report.failures))
            for relative in private:
                self.assertFalse(any(relative in failure for failure in report.failures))

    def test_race_font_is_limited_to_race_stylesheet(self):
        css = '.sr-heading h1{font-family:var(--font-race)}'
        self.assertEqual(SITE.font_css_issues(css, 'assets/slime-race/race.css'), [])
        self.assertTrue(SITE.font_css_issues(css, 'assets/community/community.css'))
        self.assertTrue(SITE.font_css_issues('@font-face{font-family:RaceJua}', 'assets/slime-race/race.css'))

    def test_pending_community_exception_is_limited_and_can_be_removed(self):
        # 커뮤니티 개편 병합으로 기본 예외는 비었다. 예외 장치 자체는 단계적 이전에 쓰므로 계속 검증한다.
        self.assertEqual(SITE.PENDING_FONT_MIGRATION, frozenset())
        source = '''<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Cinzel">
        <style>body{font-family:Georgia}</style>'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pending = SITE.PENDING_FONT_MIGRATION
            try:
                SITE.PENDING_FONT_MIGRATION = frozenset({'community/index.html', 'assets/community/community.css'})
                self.assertEqual(self.font_page_failures(root, 'community/index.html', source), [])
                self.assertTrue(self.font_page_failures(root, 'community/privacy/index.html', source))
                self.assertEqual(SITE.font_css_issues('body{font:16px Georgia}', 'assets/community/community.css'), [])
                SITE.PENDING_FONT_MIGRATION = frozenset()
                self.assertTrue(self.font_page_failures(root, 'community/index.html', source))
                self.assertTrue(SITE.font_css_issues('body{font:16px Georgia}', 'assets/community/community.css'))
            finally:
                SITE.PENDING_FONT_MIGRATION = pending

if __name__ == '__main__':
    unittest.main()
