// 総論の執筆・査読: 執筆者が、依頼書・2023年版を開き、原稿(Word)を提出する。統括委員会が、査読コメントを書き、「完了」にする。
// 利用者: writer(船坂知華子。総論 H)、sr1(元雄良治。総論 K)、suzuki(鈴木雅雄。総論 K)、sr2(菊池健。総論 J-3)、sr3(大岩彩乃。SR委員。総論の担当なし)、chair(華井明子)
const L = require('./lib'); const fs = require('fs'); const path = require('path');
(async () => { const T = await L.open('walk_soron'); const { page, ok, as, go, text, toast, call, done } = T;
  try {
    const dir = path.join(__dirname, '..', '..', '..', 'soron', 'out'); const src = path.join(dir, fs.readdirSync(dir).find((f) => f.startsWith('総論H_')));
    const docx = (name) => ({ name, mimeType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', buffer: fs.readFileSync(src) });
    const row = (k) => page.locator(`#main tr[data-key="${k}"]`); const rowText = async (k) => (await row(k).innerText()).replace(/\s+/g, ' ').replace(' 依頼書・2023年版 Update 版', '');   // タイトルの下の入口(依頼書・2023年版、Update 版)の文字を除いて、列の内容を比べる
    // 1. 執筆者: 担当の総論だけが出る
    await as('writer', 'dashboard'); let t = await text();
    ok('ホームに、担当の総論と、状態が出る', /船坂知華子\(総論の執筆者\)/.test(t) && /総論H CIPNの評価\s+提出前/.test(t), t.slice(0, 200));
    await go('soron'); t = await text();
    ok('「総論の執筆・査読」に、担当の総論(H)だけが出る', (await page.locator('#main tr[data-key]').count()) === 1 && /H CIPNの評価 船坂知華子 提出前/.test(await rowText('H')), await rowText('H'));
    // 2. 依頼書・2023年版を開く
    const vw = page.viewportSize(); await page.setViewportSize({ width: 1280, height: 800 }); const bb = await row('H').locator('button[data-gl]').boundingBox(); const ub = await row('H').locator('button[data-act=upload]').boundingBox(); await page.setViewportSize(vw);
    ok('ノートパソコンの幅(1280)で、「依頼書・2023年版」と「提出」のボタンが、画面の中にある(横に動かさずに押せる)。ボタンの文字は 1行', bb.x + bb.width <= 1280 && ub.x + ub.width <= 1280 && bb.height < 45, { gl: bb, upload: ub });
    await row('H').locator('button[data-gl]').click(); await page.waitForSelector('#gl2023Box .card'); t = await text('#gl2023Box');
    ok('依頼書(Word)への入口と、2023年版の本文(段落 ID 付き)が出る', /総論H CIPNの評価/.test(t) && /依頼書\(Word\)を開く/.test(t) && /依頼書に、2023年版の全文が入っています/.test(t) && (await page.locator('#gl2023Box .paras > *').count()) > 5, t.slice(0, 200));
    const href = await page.getAttribute('#gl2023Box a[target=_blank]', 'href'); const head = await page.evaluate(async (u) => { const r = await fetch(u); const b = new Uint8Array(await r.arrayBuffer()); return [r.status, b.length, String.fromCharCode(b[0], b[1])]; }, href);
    ok('依頼書(Word)を開ける(ファイルが届く)', head[0] === 200 && head[1] > 10000 && head[2] === 'PK', head);
    // 3. 原稿を提出する
    await row('H').locator('button[data-act=upload]').click(); ok('ファイルを選ぶ前は、提出されない', /原稿のファイルを選んでください/.test(await toast()));
    await page.waitForTimeout(4200); await row('H').locator('input[data-up]').setInputFiles(docx('総論H_船坂_初稿.docx')); await row('H').locator('button[data-act=upload]').click();
    ok('原稿(Word)を提出できる', /原稿を提出しました/.test(await toast())); await page.waitForSelector('#savedNote'); await T.settle(); t = await text();
    ok('提出の後、記録の場所が出る', /総論の原稿を提出しました: 総論H_船坂_初稿\.docx\(状態 提出済み\)/.test(t), (t.match(/総論の原稿を提出しました[^\n]*/) || [''])[0]);
    t = await rowText('H'); ok('行に、状態(提出済み)、提出の日時と委員、最新の原稿が出る', /提出済み 提出 \d{4}-\d\d-\d\d \d\d:\d\d 船坂知華子/.test(t) && /総論H_船坂_初稿\.docx/.test(t), t);
    let r = (await call('GET', '/soron/H/download-url')).body; const got = await page.evaluate(async (u) => { const x = await fetch(u); return [x.status, (await x.arrayBuffer()).byteLength]; }, r.url);
    ok('提出した原稿を、開ける(同じ大きさのファイルが届く)', got[0] === 200 && got[1] === fs.statSync(src).size, got);
    r = await call('PUT', '/soron/A', { note: '担当の外' }); ok('担当の外の総論(A)は、変更できない', r.status === 403, r.status);
    // 4. 統括委員会: 全ての総論が出る。査読コメントを書く
    await as('chair', 'soron'); const n = await page.locator('#main tr[data-key]').count(); t = await text();
    ok('統括委員会には、全ての総論(19件)が出る', n === 19, n);
    ok('総論 L のタイトルは「ガイドライン2023年版の効果検証」', /L ガイドライン2023年版の効果検証 山本瀬奈/.test(await rowText('L')) && !/手引き\s*2023/.test(t), await rowText('L'));
    ok('総論 K の担当は、元雄良治・鈴木雅雄', /K 漢方・鍼灸治療 元雄良治・鈴木雅雄/.test(await rowText('K')), await rowText('K'));
    await row('H').locator('textarea[data-review]').fill('評価尺度の表に、2023年版の後の文献を加えてください。'); await row('H').locator('button[data-act=save]').click(); ok('査読コメントを保存できる', /保存しました/.test(await toast())); await T.settle();
    // 5. 執筆者: 査読コメントを読み、修正版を提出する
    await as('writer', 'soron'); t = await rowText('H'); ok('執筆者に、査読コメントと、書いた委員が出る', /評価尺度の表に、2023年版の後の文献を加えてください。/.test(t) && /華井明子/.test(t), t);
    await row('H').locator('input[data-up]').setInputFiles(docx('総論H_船坂_修正版.docx')); await row('H').locator('button[data-act=upload]').click(); ok('提出の後も、修正版を提出できる', /原稿を提出しました/.test(await toast())); await T.settle();
    t = await rowText('H'); ok('最新の原稿が、修正版になる(状態は 提出済み)', /総論H_船坂_修正版\.docx/.test(t) && /提出済み/.test(t), t);
    // 6. 統括委員会が「完了」にする
    await as('chair', 'soron'); await row('H').locator('select[data-status]').selectOption('完了'); await page.waitForTimeout(4200); await row('H').locator('button[data-act=save]').click(); ok('統括委員会が「完了」にできる', /保存しました/.test(await toast())); await T.settle();
    await as('writer', 'soron'); t = await rowText('H'); ok('「完了」の後は、執筆者の行に、提出のボタンが出ない', /完了/.test(t) && (await row('H').locator('button[data-act=upload]').count()) === 0, t);
    // 7. 総論 K: 元雄良治と鈴木雅雄の 2名が、提出できる
    await as('sr1', 'soron'); ok('元雄良治に、総論 K が出て、提出できる', (await page.locator('#main tr[data-key]').count()) === 1 && (await row('K').locator('button[data-act=upload]').count()) === 1, await text());
    await as('suzuki', 'dashboard'); t = await text(); ok('鈴木雅雄のホームに、役割(SR委員・総論の執筆者)と、総論 K が出る', /鈴木雅雄\(SR委員・総論の執筆者\)/.test(t) && /総論K 漢方・鍼灸治療/.test(t), t.slice(0, 200));
    await go('soron'); await row('K').locator('input[data-up]').setInputFiles(docx('総論K_鈴木_初稿.docx')); await row('K').locator('button[data-act=upload]').click(); ok('鈴木雅雄が、総論 K の原稿を提出できる', /原稿を提出しました/.test(await toast())); await T.settle();
    await as('sr1', 'soron'); t = await rowText('K'); ok('元雄良治の画面に、鈴木雅雄が提出した原稿が出る', /総論K_鈴木_初稿\.docx/.test(t) && /鈴木雅雄/.test(t) && /提出済み/.test(t), t);
    // 8. 総論の担当が 0件の委員
    await as('sr2', 'soron'); ok('菊池健には、担当の総論(J-3)だけが出る', (await page.locator('#main tr[data-key]').count()) === 1 && /J-3 誘発性急性神経障害 菊池健/.test(await rowText('J_3')), await text());
    await as('sr3', 'soron'); t = await text(); const nav = await page.$$eval('nav a[data-page]', (es) => es.filter((e) => e.offsetParent).map((e) => e.dataset.page));
    ok('総論の担当がない SR委員(大岩彩乃)には、メニューに「総論の執筆・査読」が出ず、画面に「SRの流れの画面だけを利用できます」と出る', !nav.includes('soron') && nav.includes('screening') && /SRの流れの画面だけを利用できます/.test(t), { nav, t: t.slice(0, 80) });
    r = await call('POST', '/soron/K/upload-url', { filename: 'x.docx', content_type: 'application/octet-stream' }); ok('担当の外の委員は、総論 K に提出できない', r.status === 403, r.status);
    // 9. 作成経過の記録
    await as('chair', 'audit'); r = JSON.stringify((await call('GET', '/audit')).body); ok('作成経過の記録に、原稿の提出が残る', /総論H_船坂_修正版\.docx/.test(r) && /総論K_鈴木_初稿\.docx/.test(r));
  } catch (e) { return T.fail(e); }
  await done(); })();
