// 手順書・Scope の表示、検索の記録、お知らせの送信(統括委員長が、メールソフトで送る。ポータルは、メールを送らない)。
// 利用者: sr1(元雄良治)、sr2(菊池健)、lead(中川夏樹。SR委員長)、g2(松岡宏。作成グループ)、writer(船坂知華子)、chair(華井明子)
const L = require('./lib');
(async () => { const T = await L.open('walk_docs'); const { page, ok, as, go, text, toast, call, done } = T;
  try {
    const names = async () => page.$$eval('#main table tr td:first-child', (es) => es.map((e) => e.innerText.trim()));
    const mailCalls = []; page.on('request', (q) => { if (/^mailto:|amazonses|\/ses\b|sendmail|smtp/i.test(q.url())) mailCalls.push(q.url().slice(0, 60)); });
    // 1. 手順書の一覧は、役割ごと
    await as('sr1', 'docs'); let n = await names(); let t = await text();
    ok('SR委員・総論の執筆者(元雄良治)の手順書: 操作マニュアル、時期①〜⑤、PDF の手順、総論の手順書、用語の定義(9件)', n.length === 9 && n.includes('4_手順書_時期1_一次スクリーニング') && n.includes('5_総論の執筆者の手順書') && n.includes('6_用語の定義') && !n.includes('3_SR委員長の業務手順') && !n.includes('4_手順書_時期6_推奨の投票'), n);
    ok('書名の表記: 手順書の一覧に、誤った書名(ガイドラインを、別の語で書いた表記)は 0件', !/手引き\s*20(23|28)/.test(t));
    // 2. 「開く」で、文書の内容が画面に出る。「ダウンロード」で、ファイルが届く
    const r1 = page.locator('#main tr', { hasText: '4_手順書_時期1_一次スクリーニング' }); const href = await r1.locator('a', { hasText: 'ダウンロード' }).getAttribute('href');
    const head = await page.evaluate(async (u) => { const x = await fetch(u); const b = new Uint8Array(await x.arrayBuffer()); return [x.status, b.length, String.fromCharCode(b[0], b[1])]; }, href);
    ok('手順書(Word)をダウンロードできる', head[0] === 200 && head[1] > 10000 && head[2] === 'PK', head);
    await r1.locator('a', { hasText: '開く' }).click(); await page.waitForSelector('#main .docview', { timeout: 20000 }); t = await text();
    ok('「開く」で、手順書の本文が画面に出る(見出し、担当表、改訂日)', /^4_手順書_時期1_一次スクリーニング/.test(t.trim()) && /一覧に戻る/.test(t) && /2026年12月25日 改訂/.test(t) && /街勝憲・大岩彩乃/.test(t) && /松岡宏・藤川直美/.test(t) && t.length > 3000, [t.length, t.slice(0, 120)]);
    ok('手順書の本文に、辞退した委員の氏名がない', !/松坂/.test(t));
    await page.locator('#main a', { hasText: '一覧に戻る' }).click(); await T.settle(); ok('「一覧に戻る」で、手順書の一覧に戻る', /^手順書/.test((await text()).trim()));
    // 3. 作業の画面の「手順書」の入口から、その時期の手順書が開く
    await go('screening?cq=P1'); await page.locator('#main a', { hasText: '手順書 ① 一次' }).click(); await page.waitForSelector('#main .docview', { timeout: 20000 }); t = await text();
    ok('スクリーニングの画面の「手順書 ① 一次」から、時期①の手順書が開く', /4_手順書_時期1_一次スクリーニング/.test(t), t.slice(0, 80));
    // 4. Scope
    await go('scope'); n = await names(); ok('Scope の一覧: SC-1、SC-2、SC-3 と、15項目の SC-4(18件)', n.length === 18 && n.includes('SC-3_スコープ') && n.filter((x) => x.startsWith('SC-4_')).length === 15 && n.includes('SC-4_運動による治療'), n.length);
    await page.locator('#main tr', { hasText: 'SC-3_スコープ' }).locator('a', { hasText: '開く' }).click(); await page.waitForSelector('#main .docview table.xl', { timeout: 20000 }); t = await text();
    ok('「開く」で、Scope(Excel)の表が画面に出る(タイトルは、ガイドライン2028年版)', /がん薬物療法に伴う末梢神経障害診療ガイドライン2028年版/.test(t) && !/手引き\s*20(23|28)/.test(t) && t.length > 1500, [t.length, t.slice(0, 100)]);
    // 5. ほかの役割の一覧
    await as('lead', 'docs'); n = await names(); ok('SR委員長(中川夏樹)の一覧に、SR委員長の業務手順がある', n.includes('3_SR委員長の業務手順'), n);
    await as('g2', 'docs'); n = await names(); ok('作成グループ(松岡宏)の一覧に、時期⑥ 推奨の投票の手順書がある', n.includes('4_手順書_時期6_推奨の投票'), n);
    // SR の担当がある作成グループの委員には、PDF の手順書も出る(統括委員長の選択 2026-12-28「表示する」)
    const PDFDOC = '7_論文PDFの入手と登録の手順';
    ok('SR の担当がある作成グループの委員(松岡宏。NSAIDs による治療)の一覧に、時期①〜⑤の手順書と、PDF の手順書がある', n.includes(PDFDOC) && n.includes('4_手順書_時期3_論文の登録・研究特性・SR-5') && n.length === 10, n);
    await page.locator('#main tr', { hasText: PDFDOC }).locator('a', { hasText: '開く' }).click(); await page.waitForSelector('#main .docview', { timeout: 20000 }); t = await text();
    ok('その委員が、PDF の手順書を画面で開ける', t.trim().startsWith(PDFDOC) && /PDF は、統括委員長が入手して、ポータルに付けます。/.test(t), t.slice(0, 80));
    await as('sr2', 'docs'); n = await names(); ok('菊池健(作成グループ。牛車腎気丸による予防の担当)の一覧にも、PDF の手順書がある', n.includes(PDFDOC), n);
    await as('g1', 'docs'); n = await names(); const me1 = (await call('GET', '/me')).body;
    ok('SR の担当が 0件の作成グループの委員(古川孝広)の一覧は、これまでと同じ(PDF の手順書は、一覧の外)', (me1.cqs || []).length === 0 && !n.includes(PDFDOC) && n.includes('4_手順書_時期6_推奨の投票'), { cqs: me1.cqs, n });
    const v1 = await call('GET', '/docs/view?name=' + encodeURIComponent(PDFDOC + '.docx')); ok('その委員は、PDF の手順書の表示を取れない', v1.status === 404, v1.status);
    await as('writer', 'docs'); n = await names(); ok('総論の執筆者(船坂知華子)の一覧: 操作マニュアル、総論の執筆者の手順書、用語の定義(3件)', n.length === 3 && n.includes('5_総論の執筆者の手順書') && n.includes('1_操作マニュアル') && n.includes('6_用語の定義'), n);
    await as('chair', 'docs'); n = await names(); ok('統括委員会の一覧は、全ての手順書(11件)', n.length === 11, n);
    // 6. 検索の記録(担当の委員が、自分で検索した場合)
    await as('sr1', 'search?cq=P1'); const det = page.locator('#main details').filter({ has: page.locator('#sSave') }); if (!(await page.locator('#sSave').isVisible())) await det.locator('summary').click();
    await page.fill('#sDb', 'PubMed'); await page.fill('#sDate', '2026-12-28'); await page.fill('#sPeriod', '2021-07-01〜2026-12-28'); await page.fill('#sHits', '6'); await page.fill('#sQuery', 'goshajinkigan AND neuropathy'); await page.fill('#sNote', '通し確認');
    await page.locator('#sSave').click(); ok('検索の記録を、記録できる', /記録しました/.test(await toast())); await T.settle(); t = await text();
    ok('記録した検索(検索日、データベース、検索式、件数)が、表に出る', /2026-12-28\s+PubMed/.test(t) && /goshajinkigan AND neuropathy/.test(t) && /件数の合計 6件/.test(t), (t.match(/検索の記録[^\n]*件数の合計[^\n]*/) || [t.slice(300, 500)])[0]);
    // 7. お知らせの送信: 判定が分かれた文献を作る(2名の一次の判定が違う)
    await call('PUT', '/screening/P1/71000001', { stage: 's1', decision: '採用' }); await as('sr2', 'dashboard'); await call('PUT', '/screening/P1/71000001', { stage: 's1', decision: '除外', reason: 'がん患者でない' });
    let r = await call('GET', '/admin/mail'); ok('SR委員は、「お知らせの送信」の一覧を取れない', r.status === 403, r.status);
    await as('chair', 'notify'); t = await text();
    ok('「お知らせの送信」に、送る人(統括委員長)と、送り方(メールソフト)が出る', /統括委員長が、委員にメールで知らせる内容の一覧です。/.test(t) && /「メールを作る」を押すと、メールソフトが、宛先・件名・本文の入った状態で開きます。送信の後に、「送信済みにする」を押してください。/.test(t), t.slice(0, 200));
    await page.locator('#mailRun').click(); await page.waitForSelector('#main .mailcard', { timeout: 20000 }).catch(() => {}); t = await text(); const cards = await page.locator('#main .mailcard').count();
    ok('「一覧を作り直す」で、知らせる相手 2名(元雄良治、菊池健)の文案が出る', cards === 2 && /元雄良治 先生/.test(t) && /菊池健 先生/.test(t), [cards, t.slice(0, 400)]);
    const card = page.locator('#main .mailcard', { hasText: '元雄良治 先生' }); const body = await card.locator('.mailtext').innerText(); const sub = await card.locator('.mSub').innerText(); const to = await card.locator('.mTo').innerText();
    ok('文案に、宛先、件名、本文(項目の名称と、協議の依頼)が入る', /@example\.org/.test(to) && sub.length > 5 && /牛車腎気丸による予防/.test(body) && /判定が分かれ|協議/.test(body), { to, sub, body: body.slice(0, 200) });
    const mt = await card.locator('a.mailbtn').getAttribute('href'); ok('「メールを作る」は、メールソフトを開く入口(mailto:)。宛先・件名・本文が入っている', /^mailto:[^?]*@example\.org\?subject=.+&body=.+/.test(mt), mt.slice(0, 80));
    const before = (await (await page.request.get(T.BASE + '/__log')).json()).length;
    await card.locator('button[data-sent]').click(); await page.waitForFunction(() => document.querySelectorAll('#main .mailcard').length === 1, null, { timeout: 15000 }).catch(() => {}); t = await text();
    ok('「送信済みにする」で、その委員の文案が一覧から消え、送信の記録に残る', (await page.locator('#main .mailcard').count()) === 1 && /送信の記録/.test(t) && /元雄良治/.test((t.split('送信の記録')[1] || '')), (t.split('送信の記録')[1] || '').slice(0, 200));
    const log = (await (await page.request.get(T.BASE + '/__log')).json()).slice(before).map((x) => x[0] + ' ' + x[1]);
    ok('ポータルは、メールを送らない(この通し確認の間、メールの送信の呼び出しは 0件)', mailCalls.length === 0 && !log.some((x) => /send|ses/i.test(x)), { mailCalls, log });
  } catch (e) { return T.fail(e); }
  await done(); })();
