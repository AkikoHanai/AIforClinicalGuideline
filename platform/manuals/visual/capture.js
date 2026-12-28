// 図解の手順書と動画の材料を作る: 手元のポータル(portal/tests/e2e/server.py)で、委員の操作(初回のログイン、ご担当の項目の一次スクリーニング、総論の原稿の提出)を行い、画面の図(PNG)と、操作の動画(webm)を保存する。
//   node capture.js <委員の氏名>      既定は 宇和川匡。先に server.py を起動しておく(build.sh が、起動から動画の変換までを行う)
// 図の画面は、見本のデータ(本番の記録は使わない)。文献は見本の 4件(server.py の guide_samples)。メールアドレスの表示は「(先生のメールアドレス)」に置き換え、協議の内容と査読コメントは見本の文にする。
const { chromium } = require('playwright'); const fs = require('fs'); const path = require('path');
const BASE = process.env.E2E_BASE || 'http://localhost:8003'; const MEMBER = process.argv[2] || '宇和川匡';
const OUT = path.join(__dirname, 'out'); const SHOTS = path.join(OUT, 'shots'); fs.mkdirSync(SHOTS, { recursive: true });
const ROOT = path.join(__dirname, '..', '..'); const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const T = require('./text');   // 手順の文(手順書「5_総論の執筆者の手順書」の文)

const ctxOf = async (b, opt) => { const ctx = await b.newContext({ locale: 'ja-JP', ...opt });
  await ctx.route('**/oauth2/authorize**', (r) => r.fulfill({ status: 302, headers: { location: BASE + '/' } })); return ctx; };
const ready = (page) => page.waitForFunction(() => ['#app', '#gate', '#login'].some((s) => { const e = document.querySelector(s); return e && !e.classList.contains('hidden'); }), null, { timeout: 20000 });
const settle = async (page) => { await page.waitForFunction(() => { const m = document.querySelector('#main'); return m && m.innerText.trim().length > 0 && !/^読み込み中/.test(m.innerText.trim()); }, null, { timeout: 20000 }).catch(() => {}); await sleep(350); };
const go = async (page, hash) => { await page.evaluate((h) => { location.hash = h; }, hash); await sleep(200); await settle(page); };
// 押す場所に、枠と番号を付ける(図と動画の中だけ。ポータルの画面は変えない)
const mark = (loc, n) => loc.first().evaluate((el, n) => { let r = el.getBoundingClientRect(); if (r.top < 0 || r.bottom > innerHeight) { el.scrollIntoView({ block: 'center' }); r = el.getBoundingClientRect(); } const d = document.createElement('div'); d.className = '__mark';
  d.style.cssText = `position:absolute;left:${r.left + scrollX - 4}px;top:${r.top + scrollY - 4}px;width:${r.width + 8}px;height:${r.height + 8}px;border:3px solid #d81b60;border-radius:9px;box-shadow:0 0 0 5px rgba(216,27,96,.20);z-index:99990;pointer-events:none;box-sizing:border-box`;
  if (n) { const b = document.createElement('div'); b.textContent = n; b.style.cssText = 'position:absolute;right:-16px;top:-16px;width:28px;height:28px;border-radius:50%;background:#d81b60;color:#fff;font:700 16px/28px sans-serif;text-align:center'; d.appendChild(b); }
  document.body.appendChild(d); }, n || '');
const unmark = (page) => page.evaluate(() => document.querySelectorAll('.__mark').forEach((e) => e.remove()));
// 図を保存する。範囲は、指定した要素(複数のときは、全体を囲む範囲)に、余白を付けた範囲
const shot = async (page, name, sels, pad = 16, maxH = 0, xsels = null, maxW = 0) => { const box = async (list) => { const o = []; for (const s of [].concat(list)) { const b = await (typeof s === 'string' ? page.locator(s).first() : s.first()).boundingBox(); if (b) o.push(b); } return o; };
  const boxes = await box(sels), xb = xsels ? await box(xsels) : boxes;   // xsels: 横の範囲を決める要素(省略のときは、sels と同じ)
  const vw = page.viewportSize(); const x0 = Math.max(0, Math.min(...xb.map((b) => b.x)) - pad), y0 = Math.max(0, Math.min(...boxes.map((b) => b.y)) - pad);
  let x1 = Math.min(vw.width, Math.max(...xb.map((b) => b.x + b.width)) + pad); if (maxW) x1 = Math.min(x1, x0 + maxW); let y1 = Math.min(vw.height, Math.max(...boxes.map((b) => b.y + b.height)) + pad); if (maxH) y1 = Math.min(y1, y0 + maxH);
  await page.screenshot({ path: path.join(SHOTS, name + '.png'), clip: { x: x0, y: y0, width: x1 - x0, height: y1 - y0 } }); };
const maskEmail = (page) => page.evaluate(() => { const p = document.querySelector('#gateBody p'); if (p && p.firstChild && p.firstChild.nodeType === 3) p.firstChild.textContent = '(先生のメールアドレス)'; });

// ---------- 動画の中の字幕と、説明の札 ----------
const cap = (page, text) => page.evaluate((t) => { let c = document.querySelector('#__cap'); if (!c) { c = document.createElement('div'); c.id = '__cap'; document.body.appendChild(c);
    c.style.cssText = 'position:fixed;left:0;right:0;bottom:0;background:rgba(21,43,74,.94);color:#fff;font:700 25px/1.5 "Noto Sans CJK JP",sans-serif;padding:16px 36px;z-index:99995;letter-spacing:.02em'; }
  c.textContent = t; c.style.display = t ? 'block' : 'none'; }, text);
const card = (page, title, lines) => page.evaluate(([title, lines]) => { let c = document.querySelector('#__card'); if (!c) { c = document.createElement('div'); c.id = '__card'; document.body.appendChild(c); }
  c.style.cssText = 'position:fixed;inset:0;background:#f4f7fb;z-index:99996;display:flex;flex-direction:column;justify-content:center;padding:0 110px;font-family:"Noto Sans CJK JP",sans-serif;color:#152b4a';
  c.innerHTML = `<div style="font-size:40px;font-weight:700;line-height:1.4;margin-bottom:26px;border-left:12px solid #d81b60;padding-left:22px">${title}</div>` + lines.map((l) => `<div style="font-size:27px;font-weight:500;line-height:1.7;margin:6px 0 6px 34px">${l}</div>`).join(''); }, [title, lines]);
const uncard = (page) => page.evaluate(() => { const c = document.querySelector('#__card'); if (c) c.remove(); });

(async () => {
  const b = await chromium.launch({ channel: 'chromium', args: ['--lang=ja'], env: { ...process.env, LANGUAGE: 'ja', LANG: 'ja_JP.UTF-8' } }).catch(() => chromium.launch());
  const info = { member: MEMBER }; const post = async (page, p) => { const r = await page.request.post(BASE + p); if (!r.ok()) throw new Error(p + ' ' + r.status()); return r.json(); };
  const list = (page) => page.locator('#scrList tr[data-pmid]'); const filt = (page, k) => page.locator(`#scrList button[data-show="${k}"]`);
  // 操作の流れ(図と動画で、同じ流れを使う)。st: 各場面で呼ぶ関数(図: 保存、動画: 字幕と待ち時間)
  const flow = async (page, st, who) => {
    page.on('dialog', (d) => d.accept());
    await page.goto(BASE + '/'); await ready(page); await st.login(page);
    await page.goto(`${BASE}/__as/${who}`); await ready(page); await page.waitForSelector('#gMember'); await maskEmail(page); await st.gate(page);
    await page.waitForSelector('#app:not(.hidden)', { timeout: 20000 }); await settle(page);
    const me = await page.evaluate(async () => (await fetch('/me', { headers: { Authorization: 'Bearer ' + sessionStorage.getItem('id_token') } })).json()); const cq = (me.cqs || [])[0], key = (me.soron || [])[0]; Object.assign(info, { cq, soron: key });
    // ---------- ご担当の項目の一次スクリーニング ----------
    if (cq) {
      await go(page, 'dashboard'); await st.frqHome(page);
      await page.locator('#main a', { hasText: '開く' }).first().click(); await page.waitForSelector('#scrList tr[data-pmid]', { timeout: 20000 }); await settle(page);
      info.cqTitle = await page.$eval('#cqSel', (e) => e.options[e.selectedIndex].text); info.assignees = ((await page.innerText('#main')).match(/担当: ([^\n]+)/) || [null, ''])[1].trim();
      const cqs = await page.evaluate(async () => (await fetch('/cq', { headers: { Authorization: 'Bearer ' + sessionStorage.getItem('id_token') } })).json()); info.kind = (cqs.find((c) => c.id === cq) || {}).kind === 'FRQ' ? 'FRQ' : 'CQ';
      await st.frqTop(page);
      await filt(page, 'aiIn').click(); await sleep(400); await st.frqIn(page);
      await list(page).nth(0).locator('details[data-abs] summary').click(); await sleep(800); await st.frqRow(page, list(page).nth(0));
      await list(page).nth(0).locator('select[data-dec="s1"]').selectOption('採用'); await sleep(1000); await st.frqSel(page, list(page).nth(0));
      await list(page).nth(1).locator('select[data-dec="s1"]').selectOption('保留'); await sleep(1000);
      await filt(page, 'aiEx').click(); await sleep(400); await st.frqEx(page);
      await page.locator('#aiConfirm').click(); await page.waitForSelector('#savedNote', { timeout: 20000 }); await settle(page); await st.frqDone(page);
      // 相手の担当の委員が判定する(別の利用者の操作。図と動画には、この委員の画面だけを出す)
      const partner = info.assignees.split('・').find((n) => n !== MEMBER); info.partner = partner; await post(page, `/__setup/guide_partner?cq=${cq}&partner=${encodeURIComponent(partner)}`);
      await st.conCard(page); await go(page, 'dashboard'); await page.waitForSelector('#notices', { timeout: 20000 }); await st.conNotice(page);
      await go(page, 'screening?cq=' + cq); await page.waitForSelector('#scrList tr[data-pmid]'); await filt(page, 'conflict').click(); await sleep(400); await st.conRow(page, list(page).first());
      await list(page).first().locator('button[data-final="s1"]').click(); await page.waitForSelector('#fBtn'); await sleep(700);
      await page.selectOption('#fDec', '採用'); await page.fill('#fWhy', T.sampleWhy); await page.fill('#fOpinion', T.sampleOpinion); await sleep(300); await st.conForm(page);
      await page.locator('#fBtn').click(); await page.waitForSelector('#savedNote', { timeout: 20000 }); await sleep(600); await st.conDone(page);
    }
    // ---------- 総論の原稿 ----------
    if (key) {
      const docx = fs.readFileSync(path.join(ROOT, 'soron', 'out', fs.readdirSync(path.join(ROOT, 'soron', 'out')).find((f) => f.startsWith('総論' + key + '_'))));
      await st.soronCard(page); await page.evaluate(() => scrollTo(0, 0)); await st.home(page); await go(page, 'soron'); const row = page.locator(`#main tr[data-key="${key}"]`);
      info.soronTitle = (await row.locator('td').nth(1).innerText()).split('\n')[0].trim(); await st.soron(page, row);
      await row.locator('button[data-gl]').click(); await page.waitForSelector('#gl2023Box .card'); await sleep(1000); await st.request(page);
      await st.word(page); await page.evaluate(() => scrollTo(0, 0)); await sleep(300);
      await row.locator('input[data-up]').setInputFiles({ name: `総論${key.replace('_', '-')}_原稿.docx`, mimeType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', buffer: docx }); await st.choose(page, row);
      await row.locator('button[data-act=upload]').click(); await page.waitForSelector('#savedNote', { timeout: 20000 }); await settle(page); await page.evaluate(() => scrollTo(0, 0)); await sleep(300); await st.submitted(page, row);
      // 統括委員会が、査読コメントを書く(別の利用者の操作)
      const c2 = await ctxOf(b, {}); const p2 = await c2.newPage(); await p2.goto(`${BASE}/__as/chair?soron`); await ready(p2); await settle(p2);
      const r = await p2.evaluate(async ([k, t]) => (await fetch('/soron/' + k, { method: 'PUT', headers: { Authorization: 'Bearer ' + sessionStorage.getItem('id_token'), 'Content-Type': 'application/json' }, body: JSON.stringify({ review: t }) })).status, [key, T.sampleReview]); if (r !== 200) throw new Error('査読コメントの用意: ' + r); await c2.close();
      await page.reload(); await ready(page); await settle(page); await st.review(page, row);
    }
    await st.end(page);
  };
  const none = async () => {};

  // ---------- 図(PNG) ----------
  if (process.env.ONLY !== 'video') { const ctx = await ctxOf(b, { viewport: { width: 1500, height: 1250 }, deviceScaleFactor: 2 }); const page = await ctx.newPage();
    const cols = (row, a, z) => { const out = []; for (let k = a; k <= z; k++) { out.push(page.locator('#main table tr:first-child th').nth(k)); out.push(row.locator('td').nth(k)); } return out; };   // 総論の表の、a 列から z 列まで(見出しと、ご担当の行)
    const W = 1120;   // 図の横幅の上限(画面の点の数)。紙面で読める大きさにする
    await page.goto(BASE + '/'); await post(page, '/__setup/guide_samples?cq=' + (process.env.CQ || 'F4'));
    await flow(page, {
      login: async (p) => { await mark(p.locator('#loginBtn'), '1'); await shot(p, '1_login', '#login', 20); await unmark(p); },
      gate: async (p) => { await p.selectOption('#gMember', { label: MEMBER }); await mark(p.locator('#gMember'), '1'); await mark(p.locator('#gateReg'), '2'); await shot(p, '2_gate', '#gate', 20); await unmark(p); await p.locator('#gateReg').click(); },
      frqHome: async (p) => { const a = p.locator('#main a', { hasText: '開く' }).first(); await mark(a, '1'); await shot(p, 'f1_home', ['#main h2', a, p.locator('#main table').first()], 20, 420, null, W); await unmark(p); },
      frqTop: async (p) => { await mark(p.locator('#cqSel'), '1'); await shot(p, 'f2_top', ['#main h2', '#cqSel', '#scrSteps'], 20, 0, null, W); await unmark(p); },
      frqIn: none,
      frqRow: async (p, row) => { await mark(filt(p, 'aiIn'), '1'); await mark(row.locator('details[data-abs] summary'), '2'); await mark(row.locator('select[data-dec="s1"]'), '3'); await shot(p, 'f3_row', ['#scrList h3', filt(p, 'aiIn'), row], 20, 0, null, W); await unmark(p); },
      frqSel: none,
      frqEx: async (p) => { await mark(filt(p, 'aiEx'), '1'); await mark(p.locator('#aiConfirm'), '2'); await shot(p, 'f4_aiex', ['#scrList h3', '#aiConfirm', list(p).nth(1)], 20, 0, null, W); await unmark(p); },
      frqDone: async (p) => { await p.evaluate(() => scrollTo(0, 0)); await sleep(300); await mark(p.locator('#scrSteps a[data-show="my1"]'), ''); await shot(p, 'f5_done', ['#savedNote', '#scrSteps'], 16, 0, null, W); await unmark(p); },
      conCard: none,
      conNotice: async (p) => { const a = p.locator('#notices a', { hasText: '開く' }).first(); await mark(a, '1'); await shot(p, 'c1_notice', ['#main h2', '#notices'], 20, 0, null, W); await unmark(p); },
      conRow: async (p, row) => { await mark(filt(p, 'conflict'), '1'); await mark(row.locator('button[data-final="s1"]'), '2'); await shot(p, 'c2_row', ['#scrList h3', filt(p, 'conflict'), row], 20, 0, null, W); await unmark(p); },
      conForm: async (p) => { await mark(p.locator('#fBtn'), '1'); await shot(p, 'c3_form', '#finalBox', 12, 0, null, W); await unmark(p); },
      conDone: none, soronCard: none, home: none,
      soron: async (p, row) => { await mark(p.locator('nav a[data-page="soron"]'), '1'); await mark(row.locator('td').nth(0), '2'); await shot(p, '3_menu', ['nav a[data-page="scope"]', 'nav a[data-page="soron"]', '#main h2', row], 26, 0, ['nav'].concat(cols(row, 0, 3))); await unmark(p);
        await mark(row.locator('button[data-gl]'), '1'); await shot(p, '4_button', cols(row, 0, 3), 22); await unmark(p); },
      request: async (p) => { await mark(p.locator('#gl2023Box a[target=_blank]'), '2'); await shot(p, '5_request', '#gl2023Box .card', 14, 230, null, 900); await unmark(p); },
      word: none,
      choose: async (p, row) => { await mark(row.locator('input[data-up]'), '1'); await mark(row.locator('button[data-act=upload]'), '2'); await shot(p, '6_choose', cols(row, 0, 4), 22); await unmark(p); },
      submitted: async (p, row) => { await mark(row.locator('td').nth(3), ''); await shot(p, '7_note', '#savedNote', 6, 0, null, 1000); await shot(p, '7_submitted', cols(row, 0, 4), 22); await unmark(p); },
      review: async (p, row) => { await mark(row.locator('td').nth(5), ''); await shot(p, '8_review', cols(row, 0, 5), 22); await unmark(p); },
      end: none,
    }, 'new');
    await ctx.close(); fs.writeFileSync(path.join(OUT, 'info.json'), JSON.stringify(info, null, 1)); console.log('図: ' + fs.readdirSync(SHOTS).filter((f) => f.endsWith('.png')).length + '枚', JSON.stringify(info)); }

  // ---------- 動画(webm)。図と別の利用者(pre)で、同じ流れを行う(1つの利用者は、1人の委員の記録に登録されるため)。先に、手元のポータルを起動し直す(build.sh) ----------
  if (process.env.ONLY !== 'shots') { const VID = path.join(OUT, 'video_raw'); fs.rmSync(VID, { recursive: true, force: true }); const x = JSON.parse(fs.readFileSync(path.join(OUT, 'info.json'), 'utf8')); x.key = (x.soron || '').replace('_', '-'); const V = T.video(x);
    const ctx = await ctxOf(b, { viewport: { width: 1280, height: 720 }, recordVideo: { dir: VID, size: { width: 1280, height: 720 } } }); const page = await ctx.newPage();
    await page.goto(BASE + '/'); await post(page, '/__setup/guide_samples?cq=' + (process.env.CQ || 'F4')); await ready(page); await card(page, V.title[0], V.title.slice(1)); await sleep(4500);
    const say = async (p, text, loc, ms) => { await cap(p, text); if (loc) await mark(loc); await sleep(ms); await unmark(p); };   // 字幕を出し、押す場所に枠を付けて、ms ミリ秒 見せる
    const slide = async (p, lines, ms) => { await cap(p, ''); await card(p, lines[0], lines.slice(1)); await sleep(ms); await uncard(p); };
    await flow(page, {
      login: async (p) => { await card(p, V.title[0], V.title.slice(1)); await sleep(500); await uncard(p); await say(p, V.login, p.locator('#loginBtn'), 4800); await card(p, V.signup[0], V.signup.slice(1)); await cap(p, ''); await sleep(9000); },
      gate: async (p) => { await cap(p, V.gate); await sleep(1800); await p.selectOption('#gMember', { label: MEMBER }); await mark(p.locator('#gMember')); await sleep(2400); await unmark(p); await mark(p.locator('#gateReg')); await sleep(2200); await p.locator('#gateReg').click(); },
      frqHome: async (p) => { await slide(p, V.frqCard, 7500); await say(p, V.frqHome, p.locator('#main a', { hasText: '開く' }).first(), 4800); },
      frqTop: async (p) => { await say(p, V.frqTop, p.locator('#cqSel'), 4500); },
      frqIn: async (p) => { await say(p, V.frqIn, filt(p, 'aiIn'), 4500); },
      frqRow: async (p, row) => { await say(p, V.frqAbs, row.locator('details[data-abs]'), 5000); await say(p, V.frqSel, row.locator('select[data-dec="s1"]'), 3200); },
      frqSel: async (p, row) => { await say(p, V.frqSel, row.locator('select[data-dec="s1"]'), 3800); },
      frqEx: async (p) => { await say(p, V.frqEx, filt(p, 'aiEx'), 5500); await say(p, V.frqConfirm, p.locator('#aiConfirm'), 5500); },
      frqDone: async (p) => { await p.evaluate(() => scrollTo(0, 0)); await sleep(300); await say(p, V.frqDone, p.locator('#scrSteps a[data-show="my1"]'), 6000); },
      conCard: async (p) => { await slide(p, V.conCard, 8500); },
      conNotice: async (p) => { await say(p, V.conNotice, p.locator('#notices a', { hasText: '開く' }).first(), 5500); },
      conRow: async (p, row) => { await say(p, V.conRow, row.locator('button[data-final="s1"]'), 5500); },
      conForm: async (p) => { await p.locator('#fBtn').scrollIntoViewIfNeeded(); await say(p, V.conForm, p.locator('#fBtn'), 6500); },
      conDone: async (p) => { await say(p, V.conDone, p.locator('#savedNote'), 5000); },
      soronCard: async (p) => { await slide(p, V.soronCard, 8000); },
      home: async (p) => { await say(p, V.home, p.locator('nav a[data-page="soron"]'), 4500); },
      soron: async (p, row) => { await say(p, V.soron, row.locator('button[data-gl]'), 4500); },
      request: async (p) => { await say(p, V.request, p.locator('#gl2023Box a[target=_blank]'), 5200); },
      word: async (p) => { await slide(p, V.word, 9000); },
      choose: async (p, row) => { await cap(p, V.choose); await mark(row.locator('input[data-up]')); await sleep(3400); await unmark(p); await mark(row.locator('button[data-act=upload]')); await sleep(3000); await unmark(p); },
      submitted: async (p, row) => { await say(p, V.submitted, row.locator('td').nth(3), 6000); },
      review: async (p, row) => { await say(p, V.review, row.locator('td').nth(5), 7000); },
      end: async (p) => { await cap(p, ''); await card(p, V.end[0], V.end.slice(1)); await sleep(6500); },
    }, 'new');
    const v = page.video(); await ctx.close(); const src = await v.path(); fs.renameSync(src, path.join(OUT, 'video.webm')); fs.rmSync(VID, { recursive: true, force: true }); console.log('動画: ' + path.join(OUT, 'video.webm')); }
  await b.close(); })().catch((e) => { console.error('NG ' + (e && e.stack ? e.stack.split('\n').slice(0, 5).join(' | ') : e)); process.exit(1); });
