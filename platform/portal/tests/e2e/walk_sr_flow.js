// 時期② 二次スクリーニング → 時期③ 論文の登録・研究特性・SR-5 → 時期④ SR-8。担当の 2名が、それぞれ判定・承認し、内容が違う欄は、照合して確定する。
// 利用者: sr1(元雄良治)、sr2(菊池健)。項目: 牛車腎気丸による予防(P1)
const L = require('./lib');
(async () => { const T = await L.open('walk_sr_flow'); const { page, ok, as, go, text, toast, call, done } = T;
  try {
    const row = (pm) => page.locator(`#scrList tr[data-pmid="${pm}"]`); const rowText = async (pm) => (await row(pm).innerText()).replace(/\s+/g, ' ');
    const all = async () => { await page.locator('#scrList button[data-show="all"]').click(); await page.waitForTimeout(250); };
    const gap = () => page.waitForTimeout(4200);   // 前の知らせ(画面の下の帯)が消えるまで
    // 用意: 一次スクリーニングの結果(2名が、2件を採用)。一次の操作は、walk_screening.js が確かめる
    for (const who of ['sr1', 'sr2']) { await as(who, 'dashboard'); for (const pm of ['71000001', '71000002']) { const r = await call('PUT', `/screening/P1/${pm}`, { stage: 's1', decision: '採用' }); if (r.status !== 200) throw new Error('一次の用意: ' + JSON.stringify(r)); } }

    // 1. 時期② 二次スクリーニング(全文)
    await as('sr1', 'screening?cq=P1'); await all(); let t = await rowText('71000001');
    ok('二次の対象の文献に、PDF の用意の前の注意書きが出る', /PDF の用意の前。全文が必要なときは、統括委員長に連絡してください。/.test(t), t.slice(-200));
    await row('71000001').locator('select[data-ft]').selectOption('入手済'); ok('全文の入手の状態を記録できる', /記録しました/.test(await toast())); await gap();
    await row('71000001').locator('select[data-dec="s2"]').selectOption('採用'); ok('二次の判定(採用)を記録できる', /記録しました/.test(await toast())); await gap();
    await row('71000002').locator('select[data-dec="s2"]').selectOption('除外'); ok('二次の除外は、除外理由を選ぶまで、記録されない', /除外理由を選んでください/.test(await toast())); await gap();
    const r2 = await row('71000002').locator('select[data-reason="s2"] option').allInnerTexts(); const r1 = await row('71000002').locator('select[data-reason="s1"] option').allInnerTexts();
    ok('二次の除外理由は、一次の除外理由に、全文で分かる理由を加えた一覧', r2.length > r1.length, { s1: r1.length, s2: r2.length });
    await row('71000002').locator('select[data-reason="s2"]').selectOption({ index: 1 }); ok('二次の判定(除外と理由)を記録できる', /記録しました/.test(await toast()));
    await as('sr2', 'screening?cq=P1'); await all();
    await row('71000001').locator('select[data-dec="s2"]').selectOption('採用'); await toast(); await gap();
    await row('71000002').locator('select[data-dec="s2"]').selectOption('除外'); await toast(); await gap(); await row('71000002').locator('select[data-reason="s2"]').selectOption({ index: 1 }); await toast();
    t = await rowText('71000001'); ok('2名の二次の判定が同じとき、結果が採用になる', /結果: 採用/.test(t.split('全文:')[1] || ''), t.slice(-160));
    await page.locator('#scrReload').click(); await page.waitForFunction(() => /採用した文献: 1件/.test(document.querySelector('#main').innerText), null, { timeout: 15000 }).catch(() => {}); t = await text();
    ok('流れ図: 二次の対象 2件、二次で除外 1件、採用 1件', /二次スクリーニング\(全文\)の対象: 2件/.test(t) && /二次で除外した文献: 1件/.test(t) && /採用した文献: 1件/.test(t), (t.match(/二次スクリーニング\(全文\)の対象[\s\S]{0,160}/) || [''])[0]);
    ok('手順の表示: 採用した文献の PDF を登録する(採用 1件)', /採用した文献の PDF を登録する: 論文\(採用 1件\)/.test(t));

    // 2. 時期③ 論文の登録(PMID と PDF)
    await as('sr1', 'papers?cq=P1'); t = await text();
    ok('「論文」に、二次で採用した文献が、PDF の登録前として出る', /時期③の対象: 二次スクリーニングで採用の文献と、登録した論文\(1件\)/.test(t) && /71000001\s+研究特性を編集 SR-5\s+PDF の登録前 PMID を入力欄に入れる/.test(t) && /二次: 採用/.test(t), (t.match(/時期③の対象: [\s\S]{0,700}/) || [''])[0].slice(-330));
    await page.locator('#regBtn').click(); ok('PMID を入れる前は、登録されない', /PMID を入力してください/.test(await toast())); await gap();
    await page.locator('#main button[data-fill="71000001"]').click(); ok('「PMID を入力欄に入れる」で、PMID が入る', (await page.inputValue('#pmid')) === '71000001');
    const pdf = Buffer.from(await (await page.request.get(T.BASE + '/__sample.pdf')).body());
    await page.setInputFiles('#pdf', { name: 'Kono2024.pdf', mimeType: 'application/pdf', buffer: pdf }); await page.locator('#regBtn').click(); let m = await toast();
    ok('PDF を登録すると、本文(Method・Result)が抽出される', /登録し、本文を抽出しました\(1頁、Method 1・Result 1段落\)/.test(m), m);
    await page.waitForFunction(() => /研究特性: AI下書き/.test(document.querySelector('#main').innerText), null, { timeout: 30000 }).catch(() => {}); t = await text();
    ok('登録の後、行に、研究デザイン、AI下書きの状態、登録した委員が出る', /研究特性: AI下書き\(本文から\)。承認: なし/.test(t) && /SR-5: 提出 0名/.test(t) && /登録: 元雄良治/.test(t), (t.match(/時期③の対象: [\s\S]{0,420}/) || [''])[0]);
    const prow = page.locator('#main tr', { has: page.locator('button[data-act=unreg]') }).first();
    // 「PDF」を押すと、新しいタブが開き、ポータルが返した場所(期限付き)に移る。台本は、その場所を受け取って、ファイルを取りに行く
    const [pop, resp] = await Promise.all([page.waitForEvent('popup'), page.waitForResponse((x) => /\/papers\/P1\/71000001\/pdf-url/.test(x.url())), prow.locator('button[data-act=pdf]').click()]); const purl = (await resp.json()).url; await pop.close().catch(() => {});
    const head = await page.evaluate(async (u) => { const x = await fetch(u); const b = new Uint8Array(await x.arrayBuffer()); return [x.status, String.fromCharCode(...b.slice(0, 4))]; }, purl);
    ok('登録した PDF を開ける', /papers\/P1\/71000001\.pdf/.test(decodeURIComponent(purl)) && head[0] === 200 && head[1] === '%PDF', [purl.slice(0, 80), head]);
    // 3. 研究特性を編集して、承認する
    await prow.locator('button[data-act=chars]').click(); await page.waitForSelector('#main [data-c="n_total"]');
    await page.fill('#main [data-c="n_total"]', '182'); await page.fill('#main [data-c="n_int"]', '89'); await page.selectOption('#main [data-c="chemo_class"]', '白金製剤'); await page.fill('#main [data-c="cancer"]', '大腸がん');
    await gap(); await page.locator('#main button[data-save="approve"]').click(); m = await toast(); await page.waitForTimeout(800); t = await text();
    ok('研究特性を直して、承認できる', /182/.test(t) && /89/.test(t) && /承認: 元雄良治/.test(t), { m, t: (t.match(/時期③の対象: [\s\S]{0,420}/) || [''])[0] });

    // 4. SR-5(個別研究の評価): 1人目が承認する
    const open45 = async (who) => { await as(who, 'f45?cq=P1&pmid=71000001'); await page.waitForSelector('select[data-k="randomization"]', { timeout: 15000 }); };
    await open45('sr1'); t = await text();
    ok('SR-5 に、本文の段落(段落 ID、Method・Result、頁)が出る', /71000001-p002 Method p\.1/.test(t) && /71000001-p003 Result p\.1/.test(t) && /Randomization was performed centrally/.test(t));
    const opts = async (k) => page.$$eval(`td[data-col="mine"] select[data-k="${k}"] option`, (es) => es.map((o) => o.value).join(','));
    ok('評価は 0 / -1 / -2。盲検化の 2項目は、0 と -1 の 2段階', (await opts('randomization')) === ',0,-1,-2' && (await opts('blinding_participants')) === ',0,-1' && (await opts('blinding_assessors')) === ',0,-1', [await opts('randomization'), await opts('blinding_participants'), await opts('blinding_assessors')]);
    ok('AI下書きの値が、自分の欄に入っている', (await page.inputValue('td[data-col="mine"] select[data-k="randomization"]')) === '-1');
    const nums = async () => { await page.fill('#instrument', 'CTCAE v3.0 Grade 2 以上'); await page.fill('#cden', '93'); await page.fill('#cnum', '29'); await page.fill('#iden', '89'); await page.fill('#inum', '45'); };
    await nums(); await page.locator('#save45').click(); ok('一時保存できる', /保存しました/.test(await toast())); await gap();
    await page.waitForSelector('#submit45'); ok('一時保存した値が、画面に残る', (await page.inputValue('#cden')) === '93' && (await page.inputValue('#inum')) === '45');
    await page.locator('#submit45').click(); ok('1人目が承認できる', (await toast()).trim() === '承認しました'); await page.waitForTimeout(800); t = await text();
    ok('相手の判定は、2名の提出の後に出る(1人目の画面には、相手の欄がない)', /提出済み: 1名\(元雄良治\)。相手の判定は、2名の提出後に表示される/.test(t), (t.match(/提出済み: [^\n]*/) || [''])[0]);
    // 5. 2人目: 1項目を直して、理由を書き、承認する。内容が違う欄があると、協議の依頼が出る
    await open45('sr2'); await page.selectOption('td[data-col="mine"] select[data-k="blinding_participants"]', '0');
    ok('AI下書きと違う値にすると、修正の理由の欄が出る', await page.locator('input[data-k="blinding_participants"][data-f="quote"]').isVisible());
    await page.fill('input[data-k="blinding_participants"][data-f="quote"]', '偽薬を用いた二重盲検'); await nums(); await gap(); await page.locator('#submit45').click(); m = await toast();
    ok('2人目の承認で、内容が違う欄の件数と、協議の依頼の知らせが出る', /承認しました。2名の内容が違う欄が 1件あります。2名のホームの「お知らせ」に、協議の依頼を出しました/.test(m), m); await page.waitForTimeout(800);
    await as('sr1', 'dashboard'); t = await text(); ok('相手(元雄良治)のホームに、協議の依頼が出る', /お知らせ\(協議の依頼 1件\)/.test(t) && /SR-5 の協議の依頼: 牛車腎気丸による予防 PMID 71000001/.test(t) && /菊池健 と、内容が違う欄が 1件あります/.test(t), t.slice(0, 300));
    // 6. 照合して、確定する
    await page.locator('#main a', { hasText: '開く' }).first().click(); await page.waitForSelector('#final45', { timeout: 15000 }); t = await text();
    ok('「開く」で、SR-5 の照合の画面に移る(2名の値と、確定の欄)', /照合中/.test(t) && /項目\s+AI下書き\s+自分\(元雄良治\)\s+菊池健\s+確定/.test(t), (t.match(/項目\t[^\n]*/) || [''])[0]);
    ok('確定の欄も、盲検化は 0 と -1 の 2段階', (await page.$$eval('td[data-col="final"] select[data-k="blinding_participants"] option', (es) => es.map((o) => o.value).join(','))) === ',0,-1');
    await page.selectOption('td[data-col="final"] select[data-k="blinding_participants"]', '0'); await page.locator('#final45').click(); ok('照合の結果を確定できる', /確定しました/.test(await toast())); await page.waitForTimeout(800); t = await text();
    ok('確定の後、確定した委員が出る', /確定済み\(元雄良治\)/.test(t), (t.match(/確定済み[^\n]*/) || [''])[0]);
    const f = (await call('GET', '/f45/P1/71000001/CIPN')).body; const fin = f.final || {}; const fv = (k) => ((fin.items || {})[k] || {}).v;
    ok('記録: 確定の値(盲検化 参加者 0、ランダム化 -1)と、確定した委員', fv('blinding_participants') === 0 && fv('randomization') === -1 && fin.fixed_by === '元雄良治', { keys: Object.keys(f), fin: JSON.stringify(fin).slice(0, 300) });
    await as('sr1', 'dashboard'); t = await text(); ok('確定の後、ホームの協議の依頼が消える', !/SR-5 の協議の依頼/.test(t), t.slice(0, 200));
    // 7. 評価シート(全ての研究)
    await go('f45?cq=P1'); await page.waitForFunction(() => /確定 \d+件/.test(document.querySelector('#main').innerText), null, { timeout: 15000 }).catch(() => {}); t = await text();
    ok('評価シート(全ての研究)に、確定 1件と出る', /確定 1件/.test(t) && /Kono 2024\s+PMID 71000001/.test(t), (t.match(/確定 \d+件[^\n]*/) || [''])[0]);

    // 8. 時期④ SR-8(エビデンス総体)
    await go('sr8?cq=P1'); await page.waitForSelector('#main select[data-k="rob"]', { timeout: 15000 }); t = await text();
    ok('SR-8 に、確定した SR-5 の研究数と、各研究の評価が出る', /確定した SR-5: 1 研究/.test(t) && /71000001\s+RCT\s+確定/.test(t), (t.match(/CIPN 確定した SR-5[^\n]*/) || [''])[0] + ' | ' + (t.match(/71000001\tRCT[^\n]*/) || [''])[0]);
    ok('定量的統合の自動計算の値が出る(対照群 29/93、介入群 45/89 から、RR 1.62、95%信頼区間 1.13〜2.34。手計算と同じ値)', /RR 1\.62\(95%信頼区間 1\.13〜2\.34\)、絶対効果 1000人あたり \+194人\(\+39〜\+417\)。RCT 1件/.test(t) && /対照群 29\/93、介入群 45\/89/.test(t), (t.match(/定量的統合の自動計算[^\n]*/) || [''])[0]);
    const set8 = async () => { for (const [k, v] of [['rob', '-1'], ['inconsistency', '0'], ['imprecision', '-1'], ['indirectness', '0'], ['publication_bias', '0'], ['upgrade', '0']]) await page.selectOption(`#main select[data-k="${k}"]`, v);
      await page.selectOption('#main select[data-k="certainty"]', { index: 3 }); await page.fill('#main input[data-k="design_n"]', 'RCT／1'); await page.fill('#main input[data-k="effect_summary"]', '予防の効果は示されていない'); };
    await page.locator('#main button[data-meta-fill]').click(); m = await toast();
    ok('「自動計算の値を入力欄に入れる」で、効果指標の欄に値が入る', /自動計算の値を入力欄に入れました/.test(m) && (await page.inputValue('#main input[data-k="eff_val"]')) === '1.62' && (await page.inputValue('#main input[data-k="ctrl_den"]')) === '93', [m, await page.inputValue('#main input[data-k="eff_val"]')]); await gap();
    await set8(); await page.locator('#main button[data-act="tmp"]').click(); ok('SR-8 を一時保存できる', /一時保存しました/.test(await toast())); await gap();
    await page.waitForSelector('#main select[data-k="rob"]'); await set8(); await page.locator('#main button[data-act="save"]').click(); m = await toast(); ok('1人目が、SR-8 を承認できる', /承認/.test(m), m); await gap();
    await as('sr2', 'sr8?cq=P1'); await page.waitForSelector('#main select[data-k="rob"]', { timeout: 15000 }); await set8(); await page.locator('#main button[data-act="save"]').click(); m = await toast(); ok('2人目が、同じ内容で承認すると、2名の承認になる', /承認/.test(m), m); await page.waitForTimeout(800);
    const s8 = (await call('GET', '/sr8/P1')).body; const o8 = (s8.outcomes || []).find((x) => x.outcome === 'CIPN') || {}; const row8 = o8.row || o8.sr8 || o8;
    ok('記録: SR-8 の値(バイアスリスク -1、不精確性 -1)と、承認した 2名', /"rob": ?"?-1/.test(JSON.stringify(o8)) && /"imprecision": ?"?-1/.test(JSON.stringify(o8)) && /元雄良治/.test(JSON.stringify(o8)) && /菊池健/.test(JSON.stringify(o8)), { keys: Object.keys(o8), row: JSON.stringify(o8).slice(0, 500) });
    await go('etd?cq=P1'); t = await text(); ok('EtD・推奨に、SR-8 の確実性(CIPN: C)が出る', /SR-8 の確実性\s+CIPN: C/.test(t), (t.match(/SR-8 の確実性\n[\s\S]{0,80}/) || [''])[0]);
    // 9. 登録の取り消し: SR-5 の記録がある論文
    await as('sr1', 'audit'); const au = JSON.stringify((await call('GET', '/audit')).body); ok('作成経過の記録に、論文の登録、SR-5 の確定、SR-8 の承認が残る', /71000001/.test(au) && /SR-5|様式4-5|f45/.test(au) && /SR-8|sr8/.test(au));
  } catch (e) { return T.fail(e); }
  await done(); })();
