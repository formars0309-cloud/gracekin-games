// 캐릭터 만들기·아바타 공방·마을은 비공개 시험판 설정에서만 열린다.
// 설정 없이 띄운 공개 기본값은 main처럼 닫혀 있어야 하고, 시험판 설정은 로컬 실행에서만 켜져야 한다.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import WebSocket from 'ws';
import { PRIVATE_PREVIEW_ERROR, startServer } from '../server/app.js';
import { request, cookieFrom, registerAndLogin } from './account-helpers.js';

const PAGES = ['/character/', '/games/avatar/', '/village/'];
const APIS = ['/api/character/me', '/api/avatar/me', '/api/village/session', '/api/village/map', '/api/admin/village/reports'];
// 운영 자격증명과 무관한 격리 시험용 서명 키입니다.
const fixtureKey = 'private-preview-local-fixture-only-2026-12-01';

async function scenario(t, options = {}) {
  const folder = await mkdtemp(join(tmpdir(), 'gracekin-preview-')), mailbox = [];
  const app = await startServer({ port: 0, dataDir: folder, mailer: async mail => mailbox.push(mail), guardianReplyTo: 'guardian@example.test', grainRewardsStartTimer: false, villageOpensAt: '2000-01-01T00:00:00Z', ...options });
  t.after(async () => { await app.close(); await rm(folder, { recursive: true, force: true }); });
  const login = await registerAndLogin(app, mailbox, { name: '시험판회원', email: 'preview-member@example.test', password: '시험판전용-1234-password', ageBand: '14plus' });
  assert.equal(login.status, 200);
  return { app, cookie: cookieFrom(login) };
}
// 마을 실시간 연결을 시도해 거절 상태 코드나 첫 메시지 종류를 돌려준다.
function socketResult(app, cookie) {
  return new Promise(resolve => {
    const socket = new WebSocket(`${app.origin.replace(/^http/, 'ws')}/api/village/ws`, { headers: { origin: app.origin, cookie } });
    socket.once('unexpected-response', (pending, response) => { resolve(response.statusCode); pending.destroy(); });
    socket.once('message', raw => { resolve(JSON.parse(raw).type); socket.close(); });
    socket.once('error', () => resolve('error'));
  });
}
const refused = options => assert.rejects(startServer({ port: 0, dataDir: join(tmpdir(), 'gracekin-preview-refused'), ...options }), error => error.message === PRIVATE_PREVIEW_ERROR);

test('공개 기본값: 설정 없이 띄운 서버에서는 캐릭터 만들기·아바타 공방·마을 화면과 서버 경로가 닫혀 있다', async t => {
  const { app, cookie } = await scenario(t);
  assert.equal(app.privatePreview, false);
  const home = await request(app, '/');
  assert.equal(home.status, 200); assert.equal(home.headers['x-robots-tag'], undefined);
  // 대문 단추가 가는 /character/는 준비 안내이고 실제 만들기 화면이 아니다.
  const character = await request(app, '/character/');
  assert.equal(character.status, 200);
  assert.match(character.text, /캐릭터 만들기를 준비하고 있어요/); assert.match(character.text, /name="robots" content="noindex"/);
  assert.doesNotMatch(character.text, /assets\/character\/character\.js/);
  const games = await request(app, '/games/');
  assert.equal(games.status, 200); assert.doesNotMatch(games.text, /homepage-avatar|\/games\/avatar\/|\/village\//);
  for (const path of ['/', '/games/', '/account/', '/account/admin/', '/community/']) assert.doesNotMatch((await request(app, path)).text, /href="[^"]*\/(?:games\/avatar|village)\//, path);
  assert.doesNotMatch((await request(app, '/account/')).text, /account-avatar|member-character/);
  assert.doesNotMatch((await request(app, '/account/admin/')).text, /village-section/);
  for (const path of ['/games/avatar/', '/games/avatar/index.html', '/village/', '/village/index.html', '/preview/', '/preview/character/', '/preview/character/index.html', '/preview/village/index.html']) assert.equal((await request(app, path)).status, 404, path);
  // 서버 경로는 손님에게도 로그인한 회원에게도 없는 경로로 답한다.
  for (const path of APIS) for (const who of [undefined, cookie]) {
    const response = await request(app, path, { cookie: who });
    assert.equal(response.status, 404, path); assert.equal(response.body.error.code, 'NOT_FOUND', path);
  }
  for (const [path, body] of [['/api/character/me', { revision: 0, data: {} }], ['/api/avatar/me', { revision: 0, character: {} }], ['/api/village/avatar', {}]]) assert.equal((await request(app, path, { method: 'PUT', cookie, body })).status, 404, path);
  assert.equal((await request(app, '/api/character/me/checkin', { method: 'POST', cookie, body: {} })).status, 404);
  assert.equal(await socketResult(app, cookie), 404);
  // 닫힌 기능과 무관한 기존 경로는 그대로 응답한다.
  assert.equal((await request(app, '/health')).status, 200);
  assert.equal((await request(app, '/api/account/session', { cookie })).status, 200);
  const foreign = await request(app, '/', { headers: { host: 'unknown.example.test' } });
  assert.equal(foreign.status, 403); assert.equal(foreign.headers['x-robots-tag'], undefined);
});

test('비공개 시험판 설정: 세 화면과 서버 경로가 열리고 모든 응답에 검색 차단 헤더가 붙는다', async t => {
  const { app, cookie } = await scenario(t, { privatePreview: true, legacyHosts: ['legacy.example.test'] });
  assert.equal(app.privatePreview, true);
  const pages = {};
  for (const path of ['/', '/games/', '/account/', '/account/admin/', ...PAGES]) {
    pages[path] = await request(app, path);
    assert.equal(pages[path].status, 200, path); assert.equal(pages[path].headers['x-robots-tag'], 'noindex, nofollow', path);
  }
  assert.match(pages['/character/'].text, /assets\/character\/character\.js/);
  assert.match(pages['/games/avatar/'].text, /assets\/avatar\/studio\.js/);
  assert.match(pages['/village/'].text, /assets\/village\/village\.js/);
  for (const path of PAGES) assert.match(pages[path].text, /<meta name="robots" content="noindex[^"]*">/, path);
  // 게임 목록의 공방 링크는 문구만 두고 화살표 장식을 두지 않는다.
  assert.match(pages['/games/'].text, /<a class="gb-avatar-entry" href="\/games\/avatar\/" data-umami-event="homepage-avatar">/);
  assert.match(pages['/games/'].text, /<span class="gb-avatar-open">공방 열기<\/span>/);
  assert.match(pages['/account/'].text, /account-avatar-link/); assert.match(pages['/account/'].text, /member-character-link/);
  assert.match(pages['/account/admin/'].text, /village-section/);
  // 시험판 화면 폴더 자체는 주소로 열리지 않는다.
  for (const path of ['/preview/', '/preview/character/index.html']) assert.equal((await request(app, path)).status, 404, path);
  for (const path of APIS) {
    const guest = await request(app, path);
    assert.equal(guest.status, 401, path); assert.equal(guest.headers['x-robots-tag'], 'noindex, nofollow', path);
  }
  for (const path of ['/api/character/me', '/api/avatar/me', '/api/village/session', '/api/village/map']) assert.equal((await request(app, path, { cookie })).status, 200, path);
  assert.equal((await request(app, '/api/admin/village/reports', { cookie })).status, 403);
  for (const path of ['/health', '/api/no-such-path', '/assets/character/model.js']) assert.equal((await request(app, path)).headers['x-robots-tag'], 'noindex, nofollow', path);
  // 처리기 앞에서 돌려보내는 호스트 확인 응답(이전 주소 301, 등록하지 않은 주소 403)에도 붙는다.
  const moved = await request(app, '/games/avatar/', { headers: { host: 'legacy.example.test' } });
  assert.equal(moved.status, 301); assert.equal(moved.headers.location, `${app.origin}/games/avatar/`); assert.equal(moved.headers['x-robots-tag'], 'noindex, nofollow');
  const foreign = await request(app, '/games/avatar/', { headers: { host: 'unknown.example.test' } });
  assert.equal(foreign.status, 403); assert.equal(foreign.headers['x-robots-tag'], 'noindex, nofollow');
  assert.equal(await socketResult(app, cookie), 'welcome');
});

test('비공개 시험판 설정은 운영 모드·Fly 기계·바깥에서 닿는 주소에서는 켜지지 않는다', async t => {
  await refused({ privatePreview: true, nodeEnv: 'production', baseURL: 'https://community.gracekingames.com', secret: fixtureKey });
  await refused({ privatePreview: true, host: '0.0.0.0' });
  await refused({ privatePreview: true, baseURL: 'http://preview.example.test' });
  await refused({ privatePreview: '1', baseURL: 'https://community.gracekingames.com' });
  await assert.rejects(startServer({ port: 0, privatePreview: 'yes' }), /^Error: PRIVATE_PREVIEW 값은/);
  const saved = { preview: process.env.PRIVATE_PREVIEW, fly: process.env.FLY_APP_NAME };
  t.after(() => { for (const [key, value] of [['PRIVATE_PREVIEW', saved.preview], ['FLY_APP_NAME', saved.fly]]) { if (value === undefined) delete process.env[key]; else process.env[key] = value; } });
  // 환경변수로 켠 경우도 같은 조건을 따른다.
  process.env.PRIVATE_PREVIEW = '1'; process.env.FLY_APP_NAME = 'gracekin-games-community';
  await refused({});
  delete process.env.FLY_APP_NAME;
  await refused({ nodeEnv: 'production', baseURL: 'https://community.gracekingames.com', secret: fixtureKey });
  const opened = await scenario(t);
  assert.equal(opened.app.privatePreview, true);
  assert.equal((await request(opened.app, '/api/character/me')).status, 401);
  // 끔으로 적은 값은 닫힌 기본값과 같다.
  process.env.PRIVATE_PREVIEW = '0';
  const folder = await mkdtemp(join(tmpdir(), 'gracekin-preview-off-'));
  const closed = await startServer({ port: 0, dataDir: folder, grainRewardsStartTimer: false });
  t.after(async () => { await closed.close(); await rm(folder, { recursive: true, force: true }); });
  assert.equal(closed.privatePreview, false);
  assert.equal((await request(closed, '/api/character/me')).status, 404);
});
