// 画面の通し確認の共通部分。ブラウザ(Chromium)を開き、手元のポータル(server.py)に、指定した利用者で入る。
//   const L = require('./lib'); const { page, ok, done } = await L.open('walk_xxx');
const { chromium } = require('playwright');
const BASE = process.env.E2E_BASE || 'http://localhost:8001';

async function open(name) {
  const b = await chromium.launch(); const ctx = await b.newContext({ locale: 'ja-JP', viewport: { width: 1400, height: 1000 }, acceptDownloads: true }); const page = await ctx.newPage();
  const logs = [], bad = []; let n = 0;
  page.on('pageerror', (e) => logs.push('pageerror: ' + e.message));
  page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) logs.push('console: ' + m.text()); });
  page.on('dialog', (d) => d.accept());   // 確認の窓(confirm)は、承諾する
  // 本番のログイン(Cognito)への移動は、手元では、ポータルの最初の画面に戻す(役割は、委員の記録から決まる)
  await ctx.route('**/oauth2/authorize**', (r) => r.fulfill({ status: 302, headers: { location: BASE + '/' } }));
  await ctx.route(/amazoncognito\.com\/logout/, (r) => r.fulfill({ status: 302, headers: { location: BASE + '/' } }));
  const ok = (label, cond, info) => { n++; console.log((cond ? 'ok   ' : 'NG   ') + label + (cond ? '' : ' ' + JSON.stringify(info === undefined ? '' : info).slice(0, 600))); if (!cond) bad.push(label); };
  // 利用者を切り替えて、画面(hash。例: 'screening?cq=P1')を開く。画面の本体(#main)に内容が出るまで待つ
  const as = async (who, hash) => { await page.goto(`${BASE}/__as/${who}` + (hash ? '?' + encodeURIComponent(hash).replace(/%3F/g, '?').replace(/%3D/g, '=').replace(/%26/g, '&') : ''));
    await page.waitForFunction(() => ['#app', '#gate', '#login'].some((s) => { const e = document.querySelector(s); return e && !e.classList.contains('hidden'); }), null, { timeout: 15000 });
    if (await page.$('#app:not(.hidden)')) await settle(); };
  const settle = async () => { await page.waitForFunction(() => { const m = document.querySelector('#main'); return m && m.innerText.trim().length > 0 && !/^読み込み中/.test(m.innerText.trim()); }, null, { timeout: 15000 }).catch(() => {}); await page.waitForTimeout(250); };
  const go = async (hash) => { await page.evaluate((h) => { location.hash = h; }, hash); await page.waitForTimeout(150); await settle(); };
  const text = async (sel = '#main') => (await page.$(sel)) ? page.innerText(sel) : '';
  const toast = async () => { await page.waitForSelector('#toast:not(.hidden)', { timeout: 8000 }).catch(() => {}); return (await page.$('#toast:not(.hidden)')) ? page.innerText('#toast') : ''; };
  // 画面の中から API を呼ぶ(記録を確かめるため。画面と同じログインの印を使う)
  const call = (method, path, body) => page.evaluate(async ([m, p, bd]) => { const r = await fetch(p, { method: m, headers: { Authorization: 'Bearer ' + sessionStorage.getItem('id_token'), 'Content-Type': 'application/json' }, body: bd === undefined ? undefined : JSON.stringify(bd) });
    return { status: r.status, body: await r.json().catch(() => ({})) }; }, [method, path, body]);
  const done = async () => { ok('画面の誤り(JavaScript)は 0件', logs.length === 0, logs.slice(0, 5)); console.log(bad.length ? `NG ${bad.length}件 / 確認 ${n}件: ${bad.join('、')}` : `ALL OK(${name}: 確認 ${n}件)`); await b.close(); process.exit(bad.length ? 1 : 0); };
  const fail = async (e) => { console.log('NG   台本が途中で止まりました: ' + (e && e.message ? e.message.split('\n')[0] : e)); console.log('     画面: ' + (await text().catch(() => '')).slice(0, 300).replace(/\n/g, ' / ')); await b.close(); process.exit(1); };
  return { b, ctx, page, ok, as, go, settle, text, toast, call, done, fail, logs, BASE };
}
module.exports = { open, BASE };
