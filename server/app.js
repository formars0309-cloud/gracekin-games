import { createServer } from 'node:http';
import { randomUUID } from 'node:crypto';
import { AsyncLocalStorage } from 'node:async_hooks';
import { APIError } from 'better-auth/api';
import { DatabaseSync } from 'node:sqlite';
import { mkdir, chmod, readFile, realpath, stat } from 'node:fs/promises';
import { resolve, relative, extname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { betterAuth } from 'better-auth';
import { toNodeHandler } from 'better-auth/node';
import { getMigrations } from 'better-auth/db/migration';
import { createCommunity, initializeCommunitySchema } from './community.js';
import { createMailer } from './mailer.js';
import { createAccountService } from './account.js';
import { createAccountSummary } from './account-summary.js';
import { createAvatarRoutes } from './avatar.js';
import { createGrainService } from './grain.js';
import { createGrainRewards } from './grain-rewards.js';
import { createCharacterService } from './character/index.js';
import { createGrainAdmin } from './grain-admin.js';
import { createSlimeRace } from './slime-race.js';
import { createSlimeRaceRoutes } from './slime-race-routes.js';
import { createVillage } from './village/index.js';
import { createGuardianService, guardianIsActive } from './guardian.js';
import { automaticGuardianSettings, createAutomaticGuardianReview, GUARDIAN_WEBHOOK_PATH } from './guardian-auto.js';
import { cleanupGuardianEvidence } from './guardian-review.js';
import { socialSettings, createSocialRoutes } from './social.js';
import { OIDC_DISCOVERY_PATH, oidcSettings, parseOidcClients, createOidcRoutes } from './oidc.js';
import { CLIENT_IP_HEADER, FLY_COMMUNITY_APP, createLimiter, errorResponse, fail, json, loadSecret, readJson, safePath, text, trustedClientIP } from './security.js';

const DEFAULT_ROOT = fileURLToPath(new URL('../', import.meta.url));
const TYPES = { '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.json': 'application/json; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.ico': 'image/x-icon', '.mp3': 'audio/mpeg', '.woff2': 'font/woff2', '.woff': 'font/woff' };
const AUTH_PATHS = new Set(['/api/auth/sign-up/email', '/api/auth/sign-in/email', '/api/auth/sign-out', '/api/auth/change-password', '/api/auth/send-verification-email', '/api/auth/request-password-reset', '/api/auth/reset-password']);

const AVATAR_TYPES = { '.mjs': 'text/javascript; charset=utf-8', '.glb': 'model/gltf-binary', '.gltf': 'model/gltf+json', '.bin': 'application/octet-stream', '.wasm': 'application/wasm' };

function staticType(path) {
  const ext = extname(path);
  if (path.startsWith('/assets/avatar/') && AVATAR_TYPES[ext]) return AVATAR_TYPES[ext];
  if (path === '/index.html' || path === '/privacy/index.html' || /^\/(games|character|community|account|assets|village)\//.test(path)) return TYPES[ext];
}

async function serveStatic(request, path, root) {
  if (!['GET', 'HEAD'].includes(request.method)) fail(405, 'METHOD_NOT_ALLOWED', '허용되지 않은 요청입니다.');
  if (path === '/') path = '/index.html';
  if (path === '/privacy/') path = '/privacy/index.html';
  if (path.endsWith('/') && /^\/(games|character|community|account|village)\//.test(path)) path += 'index.html';
  if (!staticType(path)) fail(404, 'NOT_FOUND', '페이지를 찾을 수 없습니다.');
  let target;
  try {
    target = await realpath(resolve(root, `.${path}`));
    const rel = relative(root, target).split('\\').join('/');
    const type = staticType(safePath(`/${rel}`));
    if (rel.startsWith('../') || rel.startsWith('/') || !type) fail(404, 'NOT_FOUND', '페이지를 찾을 수 없습니다.');
    if (!(await stat(target)).isFile()) fail(404, 'NOT_FOUND', '페이지를 찾을 수 없습니다.');
    const content = request.method === 'HEAD' ? null : await readFile(target);
    return new Response(content, { headers: { 'content-type': type, 'cache-control': path.startsWith('/account/') ? 'no-store' : extname(target) === '.html' ? 'no-cache' : 'public, max-age=3600' } });
  } catch (error) {
    if (['ENOENT', 'ENOTDIR', 'EACCES', 'ELOOP'].includes(error.code)) fail(404, 'NOT_FOUND', '페이지를 찾을 수 없습니다.');
    throw error;
  }
}

// 비공개 시험판(캐릭터 만들기·아바타 공방·마을)은 이 컴퓨터에서만 여는 로컬 실행에서만 켠다.
// 설정이 없으면 세 화면과 서버 경로는 닫혀 있고, 운영 모드·Fly 기계·바깥에서 닿는 주소에서는 켜지지 않는다.
const LOOPBACK_HOSTS = new Set(['127.0.0.1', '::1', 'localhost']);
const PREVIEW_ONLY_PAGES = /^\/(?:games\/avatar|village)(?:\/|$)/;
const PREVIEW_ONLY_API = /^\/api\/(?:character|avatar|village|admin\/village)(?:\/|$)/;
export const PRIVATE_PREVIEW_ERROR = 'PRIVATE_PREVIEW(비공개 시험판)는 운영 모드가 아닌 로컬 실행(127.0.0.1·localhost)에서만 켤 수 있습니다.';
function privatePreviewSetting(options, { production, host, configuredURL }) {
  const value = options.privatePreview ?? process.env.PRIVATE_PREVIEW;
  if (value === undefined || value === false || ['', '0', 'false'].includes(value)) return false;
  if (value !== true && !['1', 'true'].includes(value)) throw new Error('PRIVATE_PREVIEW 값은 1(켬) 또는 0(끔)으로 지정해 주세요.');
  const urlHost = configuredURL ? new URL(configuredURL).hostname.replace(/^\[|\]$/g, '') : null;
  // 시험 코드가 넘기는 flyAppName 옵션은 프록시 헤더 모의용이라 보지 않고, 실제 Fly 기계가 넣는 환경변수만 본다.
  if (production || process.env.FLY_APP_NAME || !LOOPBACK_HOSTS.has(host) || (urlHost !== null && !LOOPBACK_HOSTS.has(urlHost))) throw new Error(PRIVATE_PREVIEW_ERROR);
  return true;
}

function hardened(response) {
  if ((response.headers.get('content-type') || '').includes('application/json')) response.headers.set('cache-control', 'no-store');
  response.headers.set('x-content-type-options', 'nosniff');
  response.headers.set('referrer-policy', 'no-referrer');
  response.headers.set('x-frame-options', 'SAMEORIGIN');
  response.headers.set('permissions-policy', 'camera=(), microphone=(), geolocation=()');
  response.headers.set('cross-origin-resource-policy', 'same-origin');
  return response;
}

export async function startServer(options = {}) {
  const host = options.host ?? process.env.HOST ?? '127.0.0.1';
  const port = Number(options.port ?? process.env.PORT ?? 8766);
  if (!Number.isInteger(port) || port < 0 || port > 65535) throw new Error('서버 포트를 확인해 주세요.');
  const root = await realpath(options.rootDir ?? DEFAULT_ROOT);
  const dataDir = resolve(options.dataDir ?? process.env.DATA_DIR ?? resolve(DEFAULT_ROOT, '.data'));
  const production = (options.nodeEnv ?? process.env.NODE_ENV) === 'production';
  // 옵션은 프로세스 내부 설정이며 HTTP 헤더·쿼리로 활성화할 수 없습니다.
  const flyAppName = options.flyAppName ?? process.env.FLY_APP_NAME;
  const trustFlyProxy = (options.trustFlyProxy ?? (process.env.TRUST_FLY_PROXY === 'true')) === true && flyAppName === FLY_COMMUNITY_APP;
  const configuredURL = options.baseURL ?? process.env.BETTER_AUTH_URL;
  if (production && !configuredURL) throw new Error('운영 환경에는 BETTER_AUTH_URL 설정이 필요합니다.');
  if (configuredURL) {
    const url = new URL(configuredURL);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.pathname !== '/' || url.search || url.hash || (production && url.protocol !== 'https:')) throw new Error('인증 서버 주소를 확인해 주세요. 운영 환경에는 HTTPS가 필요합니다.');
  }
  const privatePreview = privatePreviewSetting(options, { production, host, configuredURL });
  // 시험판 화면은 preview/ 아래에 공개 주소와 같은 경로로 둔다. 폴더가 없으면 공개 파일만 내보낸다.
  const previewRoot = privatePreview ? await realpath(resolve(root, 'preview')).catch(() => null) : null;
  async function servePage(request, path) {
    if (!privatePreview) {
      if (PREVIEW_ONLY_PAGES.test(path)) fail(404, 'NOT_FOUND', '페이지를 찾을 수 없습니다.');
      return serveStatic(request, path, root);
    }
    if (previewRoot) {
      try { return await serveStatic(request, path, previewRoot); } catch (error) { if (error?.status !== 404) throw error; }
    }
    return serveStatic(request, path, root);
  }
  // 시험판의 모든 응답에는 검색 차단 헤더를 붙인다. 처리기 앞에서 돌려보내는 호스트 확인(301·403)과 준비 중(503) 응답도 같다.
  const previewHeaders = privatePreview ? { 'x-robots-tag': 'noindex, nofollow' } : {};
  const withPreviewHeaders = work => !privatePreview ? work : async request => { const response = await work(request); response.headers.set('x-robots-tag', 'noindex, nofollow'); return response; };
  // 이전 주소는 명시적으로 지정한 호스트만 허용하며 포트·URL·와일드카드는 받지 않습니다.
  const legacyHostsValue = options.legacyHosts ?? process.env.LEGACY_HOSTS ?? [];
  const legacyHostsList = typeof legacyHostsValue === 'string' ? legacyHostsValue.split(',').map(value => value.trim()).filter(Boolean) : legacyHostsValue;
  if (!Array.isArray(legacyHostsList) || legacyHostsList.some(value => typeof value !== 'string' || value.length > 253 || !value.split('.').every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label)))) throw new Error('이전 접속 주소에는 정확한 호스트 이름을 지정해 주세요.');
  const legacyHosts = new Set(legacyHostsList);
  await mkdir(dataDir, { recursive: true, mode: 0o700 });
  await chmod(dataDir, 0o700);
  const mailer = createMailer(options);
  const signupContext = new AsyncLocalStorage();
  let accounts, guardian, grain, cleanupTimer, slimeRace, rewards, village;
  const secret = await loadSecret(dataDir, production, options.secret ?? process.env.BETTER_AUTH_SECRET);
  let db, handler, origin, allowedHost;
  const server = createServer((req, res) => {
    // URL 정규화 전에 원시 경로를 검사해 이중 인코딩과 경로 탈출을 막습니다.
    try {
      // OIDC 발견 문서는 표준 경로가 점으로 시작하므로 이 한 경로만 정확히 일치할 때 허용합니다.
      const path = (req.url || '/').split('?')[0] === OIDC_DISCOVERY_PATH ? OIDC_DISCOVERY_PATH : safePath(req.url || '/');
      if (!handler) { res.writeHead(503, previewHeaders); res.end(); return; }
      // Fetch 어댑터의 URL 정규화 전에 실제 Host로 판정합니다. 전달 헤더는 이 경계에 관여하지 않습니다.
      if (req.headers.host !== allowedHost) {
        if (!legacyHosts.has(req.headers.host) || !['GET', 'HEAD'].includes(req.method) || path === '/api' || path.startsWith('/api/')) fail(403, 'INVALID_HOST', '허용되지 않은 접속 주소입니다.');
        // 출처는 서버 설정으로 고정하고 검증한 원시 경로·쿼리를 그대로 붙여 보존합니다.
        const response = hardened(new Response(null, { status: 301, headers: { location: `${origin}${req.url || '/'}` } }));
        res.writeHead(response.status, { ...Object.fromEntries(response.headers), ...previewHeaders });
        res.end();
        return;
      }
      const clientIP = trustedClientIP(req.socket.remoteAddress, req.headers, trustFlyProxy);
      // 외부에서 보낸 내부 헤더와 다른 IP 전달 헤더는 인증 라이브러리에 넘기지 않습니다.
      for (const name of ['x-forwarded-for', 'x-real-ip', 'forwarded', 'cf-connecting-ip', 'true-client-ip', 'fly-client-ip', CLIENT_IP_HEADER]) delete req.headers[name];
      req.headers[CLIENT_IP_HEADER] = clientIP;
      void handler(req, res).catch(() => { if (!res.headersSent) { res.writeHead(500, { 'content-type': 'application/json; charset=utf-8' }); res.end(JSON.stringify({ error: { code: 'INTERNAL_ERROR', message: '요청을 처리하지 못했습니다.' } })); } else res.end(); });
    } catch (error) {
      const response = errorResponse(error);
      res.writeHead(response.status, { ...Object.fromEntries(response.headers), ...previewHeaders });
      void response.text().then(body => res.end(body));
    }
  });
  server.requestTimeout = 15000;
  server.headersTimeout = 10000;
  server.keepAliveTimeout = 5000;
  server.maxHeadersCount = 80;
  try {
    await new Promise((resolve, reject) => { server.once('error', reject); server.listen(port, host, resolve); });
    const address = server.address();
    const localHost = host.includes(':') ? `[${host}]` : host;
    origin = new URL(configuredURL || `http://${localHost}:${address.port}`).origin;
    allowedHost = new URL(origin).host;
    db = new DatabaseSync(resolve(dataDir, 'community.sqlite'));
    db.exec('PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;');
    await chmod(resolve(dataDir, 'community.sqlite'), 0o600);
    // 소셜 로그인·OIDC 제공자 설정은 별도 모듈이 만든다. 키·클라이언트가 없으면 해당 기능은 꺼진다.
    const social = socialSettings({ env: options.env ?? process.env, signupContext });
    const oidcClients = parseOidcClients(options.oidcClients ?? process.env.OIDC_CLIENTS, { production });
    const oidc = oidcSettings({ db, origin });
    const auth = betterAuth({
      ...social.authOptions, ...oidc.authOptions,
      appName: '그레이스킨게임즈', baseURL: origin, basePath: '/api/auth', secret, database: db,
      trustedOrigins: [origin], telemetry: { enabled: false }, logger: { disabled: true },
      emailAndPassword: { enabled: true, minPasswordLength: 8, maxPasswordLength: 128, autoSignIn: false, requireEmailVerification: false, revokeSessionsOnPasswordReset: true, resetPasswordTokenExpiresIn: 3600, sendResetPassword: data => accounts.sendReset(data) },
      emailVerification: { sendOnSignUp: true, sendOnSignIn: false, autoSignInAfterVerification: false, sendVerificationEmail: ({ user }) => accounts.sendVerification(user) },
      verification: { storeIdentifier: 'hashed' },
      user: { additionalFields: { ageBand: { type: 'string', required: false, input: false } } },
      session: { expiresIn: 60 * 60 * 24 * 7, updateAge: 60 * 60 * 24, cookieCache: { enabled: false } },
      rateLimit: { enabled: true, window: 60, max: 30, customRules: {
        '/sign-up/email': { window: 60, max: 12 },
        '/sign-in/email': { window: 60, max: 12 },
      } },
      advanced: {
        cookiePrefix: 'gracekin', useSecureCookies: production,
        defaultCookieAttributes: { httpOnly: true, sameSite: 'lax', secure: production },
        ipAddress: { ipAddressHeaders: [CLIENT_IP_HEADER], ipv6Subnet: 128 },
      },
      databaseHooks: { user: {
        create: { before: async data => {
          const context = signupContext.getStore();
          if (!context || !['14plus','under14'].includes(context.ageBand)) throw new APIError('FORBIDDEN', { code: 'AGE_CONFIRMATION_REQUIRED', message: '가입 절차를 다시 진행해 주세요.' });
          const name = text(data.name, 2, 24, '닉네임');
          const id = context.claim?.userId || randomUUID();
          context.grainSignupUserId = id;
          grain.reserveSignup(id);
          return { data: { ...data, id, name, ageBand: context.ageBand } };
        } },
        update: { before: async data => ({ data: { ...data, ...(Object.hasOwn(data, 'name') ? { name: text(data.name, 2, 24, '닉네임') } : {}) } }) },
      }, session: { create: { before: async data => {
        const user = db.prepare('SELECT emailVerified,ageBand FROM user WHERE id=?').get(data.userId);
        if (user?.ageBand && !user.emailVerified) throw new APIError('FORBIDDEN', { code: 'EMAIL_NOT_VERIFIED', message: '이메일 확인 후 로그인해 주세요.' });
        if (user?.ageBand === 'under14' && !guardianIsActive(db, data.userId)) throw new APIError('FORBIDDEN', { code: 'GUARDIAN_APPROVAL_REQUIRED', message: '보호자 동의 상태를 확인해 주세요.' });
        return { data };
      } } } },
    });
    const migrations = await getMigrations(auth.options);
    await migrations.runMigrations();
    const automaticSettings = automaticGuardianSettings(options);
    const replyTo = options.guardianReplyTo ?? process.env.GUARDIAN_REPLY_TO;
    guardian = createGuardianService(db, { origin, production, mailer, replyTo, mode: automaticSettings.mode, autoReady: automaticSettings.autoReady, now: options.now });
    const guardianWebhook = createAutomaticGuardianReview(db, {
      enabled: Boolean(automaticSettings.autoConfigured && replyTo), approvalReady: guardian.enabled && guardian.method === 'email-reply-auto',
      apiKey: automaticSettings.apiKey, webhookSecret: automaticSettings.webhookSecret,
      replyTo: replyTo?.trim().toLowerCase(), dataDir, now: options.now,
      // 대체 조회 함수는 테스트의 내부 옵션으로만 전달하며 환경 변수·HTTP 입력으로 받지 않습니다.
      fetchImpl: options.guardianReceivingFetch,
    });
    await cleanupGuardianEvidence(db, dataDir);
    cleanupTimer = setInterval(() => { void cleanupGuardianEvidence(db, dataDir).catch(() => {}); }, 60 * 60 * 1000);
    cleanupTimer.unref();
    grain = createGrainService(db, { now: options.now });
    initializeCommunitySchema(db);
    const characters = createCharacterService(db, { now: options.now });
    rewards = createGrainRewards(db, { characters, now: options.now, startTimer: options.grainRewardsStartTimer, onTimerError: () => { console.error('그레이스킨 코인 보상 자동 확정 실패: 저장소 상태를 확인해 주세요.'); } });
    const grainAdmin = createGrainAdmin(db, auth, { rewards, now: options.now, adminUserIds: options.adminUserIds ?? process.env.ADMIN_USER_IDS });
    village = await createVillage({ server, db, auth, root: DEFAULT_ROOT, origin, legacyHosts, production, isAdmin: grainAdmin.isAdmin, now: options.now, trustFlyProxy, opensAt: options.villageOpensAt ?? process.env.VILLAGE_OPENS_AT, open: privatePreview });
    accounts = createAccountService(db, auth, { origin, mailer, guardian, grain, rewards, socialProviders: social.providers, now: options.now, onDeliveryError: () => { const context = signupContext.getStore(); if (context) context.deliveryFailed = true; } });
    const community = createCommunity(db, auth, { rewards, isAdmin: grainAdmin.isAdmin, now: options.now });
    const accountSummary = createAccountSummary(db, auth, { origin });
    const avatarMe = createAvatarRoutes(db, auth);
    const limit = createLimiter(options.rateLimit);
    slimeRace = createSlimeRace(db, { now: options.now, onTimerError: () => { console.error('슬라임 경주 자동 진행 실패: 저장소 상태를 확인해 주세요.'); } });
    const slimeRaceRoutes = createSlimeRaceRoutes({ db, auth, race: slimeRace, origin, limit, adultVerifier: options.slimeRaceAdultVerifier, rewards });
    const oidcRoutes = createOidcRoutes({ auth, db, origin, secret, clients: oidcClients, limit });
    await oidcRoutes.seedClients();
    const socialRoutes = createSocialRoutes({ auth, db, origin, production, secret, grain, guardian, signupContext, limit, providers: social.providers, signupAvailable: Boolean(mailer) });
    handler = toNodeHandler(withPreviewHeaders(async request => {
      try {
        const url = new URL(request.url), path = url.pathname;
        if (request.headers.get('host') !== allowedHost) fail(403, 'INVALID_HOST', '허용되지 않은 접속 주소입니다.');
        // 초기화 완료 여부만 확인하며 회원 DB 조회와 속도 제한 횟수를 소모하지 않습니다.
        if (path === '/health') {
          if (request.method !== 'GET') fail(405, 'METHOD_NOT_ALLOWED', '허용되지 않은 요청입니다.');
          return hardened(json({ ok: true }));
        }
        const raceResponse = await slimeRaceRoutes(request, url);
        if (raceResponse) return hardened(raceResponse);
        const extended = await oidcRoutes.handle(request, url) ?? await socialRoutes.handle(request, url);
        if (extended) return hardened(extended);
        if (!path.startsWith('/api/')) return hardened(await servePage(request, safePath(path)));
        if (!privatePreview && PREVIEW_ONLY_API.test(path)) fail(404, 'NOT_FOUND', '요청한 내용을 찾을 수 없습니다.');
        if (path === '/api/account/summary') return hardened(await accountSummary(request, url, () => limit(request.headers.get(CLIENT_IP_HEADER), path, request.method)));
        limit(request.headers.get(CLIENT_IP_HEADER), path, request.method);
        if (['POST', 'PATCH', 'DELETE', 'PUT'].includes(request.method)) {
          const signedWebhook = path === GUARDIAN_WEBHOOK_PATH && request.method === 'POST' && !url.search;
          if (!signedWebhook && (request.headers.get('origin') !== origin || request.headers.get('sec-fetch-site') === 'cross-site')) fail(403, 'ORIGIN_FORBIDDEN', '같은 홈페이지에서 다시 요청해 주세요.');
          if (!/^application\/json(?:\s*;|$)/i.test(request.headers.get('content-type') || '')) fail(415, 'JSON_REQUIRED', 'JSON 형식으로 요청해 주세요.');
          const length = Number(request.headers.get('content-length') || 0);
          if (!Number.isFinite(length) || length > 65536) fail(413, 'PAYLOAD_TOO_LARGE', '요청 내용이 너무 큽니다.');
        }
        if (path === GUARDIAN_WEBHOOK_PATH && !url.search) return hardened(await guardianWebhook(request));
        if (path === '/api/avatar/me') return hardened(await avatarMe(request, url));
        if (path.startsWith('/api/auth/')) {
          if (!AUTH_PATHS.has(path) || request.method !== 'POST') fail(404, 'NOT_FOUND', '인증 요청을 찾을 수 없습니다.');
          const body = await readJson(request);
          let context = {};
          if (path === '/api/auth/sign-up/email') {
            accounts.requireEmail();
            if (Object.hasOwn(body, 'ageConfirmed') || !['14plus', 'under14'].includes(body.ageBand)) fail(422, 'AGE_CONFIRMATION_REQUIRED', '가입 연령 구분을 선택해 주세요.');
            if (Object.keys(body).some(key => !['name', 'email', 'password', 'ageBand', 'callbackURL'].includes(key))) fail(422, 'INVALID_INPUT', '가입 항목을 확인해 주세요.');
            body.name = text(body.name, 2, 24, '닉네임');
            if (body.ageBand === '14plus' && guardian.hasCurrent(request)) fail(403, 'GUARDIAN_APPROVAL_REQUIRED', '보호자 동의 신청을 진행 중입니다. 어린이 가입 절차를 이어서 진행해 주세요.');
            context = { ageBand: body.ageBand, claim: body.ageBand === 'under14' ? guardian.claim(request) : null };
            delete body.ageBand;
          }
          if (['/api/auth/send-verification-email', '/api/auth/request-password-reset'].includes(path)) accounts.requireEmail();
          // 콜백은 서버가 고정합니다. 다른 주소·추가 필드는 인증 라이브러리에 넘기지 않습니다.
          if (Object.hasOwn(body, 'callbackURL')) body.callbackURL = `${origin}/account/`;
          if (path === '/api/auth/request-password-reset') body.redirectTo = `${origin}/account/?view=reset`;
          if (path === '/api/auth/sign-up/email') body.callbackURL = `${origin}/account/?view=signin`;
          let response;
          try {
            response = await signupContext.run(context, () => auth.handler(new Request(`${origin}${path}`, { method: 'POST', headers: request.headers, body: JSON.stringify(body) })));
          } finally { guardian.release(context?.claim); grain.releaseSignup(context?.grainSignupUserId); }
          if (context.deliveryFailed) fail(503, 'EMAIL_DELIVERY_FAILED', '메일을 보내지 못했습니다. 가입을 신청했다면 이메일 확인 메일을 다시 요청해 주세요.');
          if (response.ok && ['/api/auth/sign-up/email', '/api/auth/send-verification-email', '/api/auth/request-password-reset', '/api/auth/reset-password'].includes(path)) return hardened(json({ status: true }));
          if (response.ok) return hardened(response);
          let code = 'AUTH_FAILED';
          try { const data = await response.json(); if (typeof data.code === 'string') code = data.code; } catch {}
          const messages = { INVALID_EMAIL_OR_PASSWORD: '이메일 또는 비밀번호를 확인해 주세요.', USER_ALREADY_EXISTS_USE_ANOTHER_EMAIL: '사용할 수 없는 이메일입니다.', PASSWORD_TOO_SHORT: '비밀번호는 8자 이상 입력해 주세요.', PASSWORD_TOO_LONG: '비밀번호는 128자 이하로 입력해 주세요.', INVALID_PASSWORD: '현재 비밀번호를 확인해 주세요.', EMAIL_NOT_VERIFIED: '이메일 확인을 마친 뒤 로그인해 주세요.', GUARDIAN_APPROVAL_REQUIRED: '보호자 동의 상태를 확인해 주세요.', INVALID_TOKEN: '링크가 만료되었거나 이미 사용되었습니다.', EMAIL_DELIVERY_FAILED: '메일을 보내지 못했습니다. 잠시 후 다시 시도해 주세요.' };
          return hardened(json({ error: { code, message: messages[code] || '인증 요청을 처리하지 못했습니다. 입력 내용을 확인해 주세요.' } }, response.status, response.status === 429 ? { 'retry-after': '60' } : {}));
        }
        if (path.startsWith('/api/character/')) return hardened(await characters.handle(request, url, auth));
        if (path === '/api/grain/attendance') {
          if (request.method !== 'POST') fail(405, 'METHOD_NOT_ALLOWED', '허용되지 않은 요청입니다.');
          if (url.search) fail(422, 'INVALID_INPUT', '출석 요청에는 추가 항목을 보낼 수 없습니다.');
          const body = await readJson(request);
          if (Object.keys(body).length) fail(422, 'INVALID_INPUT', '출석 요청 항목을 확인해 주세요.');
          const session = await auth.api.getSession({ headers: request.headers, query: { disableRefresh: true } });
          if (!session?.user) fail(401, 'AUTH_REQUIRED', '로그인 후 이용해 주세요.');
          return hardened(json(rewards.attendance(session.user)));
        }
        const villageResponse = await village.handle(request, url);
        if (villageResponse) return hardened(villageResponse);
        const adminResponse = await grainAdmin.handle(request, url);
        if (adminResponse) return hardened(adminResponse);
        if (path.startsWith('/api/account/')) return hardened(await accounts.handle(request, url));
        if (path.startsWith('/api/community/')) return hardened(await community(request, url));
        fail(404, 'NOT_FOUND', '요청한 내용을 찾을 수 없습니다.');
      } catch (error) { return hardened(errorResponse(error)); }
    }));
    return {
      server, origin, port: address.port, privatePreview,
      async close() {
        clearInterval(cleanupTimer);
        slimeRace?.close();
        rewards?.close();
        await village?.close();
        await new Promise((resolve, reject) => { server.close(error => error ? reject(error) : resolve()); server.closeIdleConnections(); });
        db.close();
      },
    };
  } catch (error) {
    clearInterval(cleanupTimer);
    slimeRace?.close();
    rewards?.close();
    await village?.close();
    await new Promise(resolve => server.close(() => resolve()));
    db?.close();
    throw error;
  }
}
