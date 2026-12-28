// 時期① 一次スクリーニング: 担当の 2名が、それぞれ判定する。相手の判定は、自分が判定した後に出る。判定が分かれた文献は、協議の結論を記録する。
// 手順書「時期① 一次スクリーニング」の手順どおりに、画面を操作して確かめる。 利用者: sr1(元雄良治)、sr2(菊池健)。項目: 牛車腎気丸による予防(P1)
const L = require('./lib');
(async () => { const T = await L.open('walk_screening'); const { page, ok, as, go, text, toast, call, done } = T;
  try {
    const row = (pm) => page.locator(`tr[data-pmid="${pm}"]`); const rowText = async (pm) => (await row(pm).innerText()).replace(/\s+/g, ' ');
    const judge = async (pm, dec, reason) => { await row(pm).locator('select[data-dec="s1"]').selectOption(dec); if (reason) await row(pm).locator('select[data-reason="s1"]').selectOption({ label: reason }); return toast(); };

    // 1. ホーム: いま行う作業
    await as('sr1', 'dashboard'); let t = await text();
    ok('ホームに、氏名と役割が出る', /元雄良治\(SR委員・総論の執筆者\)/.test(t), t.slice(0, 120));
    ok('ホームに、時期①の作業と残りの件数が出る', /牛車腎気丸による予防\s+① 一次スクリーニング\s+判定する文献 6件/.test(t), t.slice(0, 300));
    await page.locator('#main a', { hasText: '開く' }).first().click(); await T.settle(); t = await text();
    ok('「開く」で、スクリーニングの画面に移る', /スクリーニング\(一次・二次\)と文献選択の流れ図/.test(t) && /担当: 元雄良治・菊池健/.test(t), t.slice(0, 200));
    ok('AI の一次スクリーニングの件数が出る', /AI 採用候補 3件、AI 判定なし 0件、AI 除外 3件/.test(t));
    ok('AI の除外に、判定の方法と理由が出る(タイトル、抄録、出版の種類)', /除外\(タイトルから。本CQの介入を評価していない/.test(t) && /除外\(AI が抄録を読んだ結果。/.test(t) && /除外\(PubMed の書誌から。.*PubMed の出版の種類: Editorial/s.test(t));

    // 2. 判定を記録する(選ぶと、記録される)。一覧は、最初は「一次 判定する文献」(自分の判定の前の文献)。判定した文献も見るため、「全て」に切り替える
    const all = async () => { await page.locator('#scrList button[data-show="all"]').click(); await page.waitForTimeout(250); };
    t = await text('#scrList'); ok('一覧は、最初に、自分が判定する文献(6件)を示す', /文献\(6件 \/ 対象 6件\)/.test(t), t.slice(0, 80));
    await all();
    ok('採用を選ぶと、記録される', /記録しました/.test(await judge('71000001', '採用')));
    t = await rowText('71000001'); ok('行に、自分の判定と、判定した人数が出る', /結果: 判定 1名/.test(t), t.slice(-200));
    await row('71000002').locator('select[data-dec="s1"]').selectOption('除外');
    ok('除外は、除外理由を選ぶまで、記録されない', /除外理由を選んでください/.test(await toast()));
    const reasons = await row('71000002').locator('select[data-reason="s1"] option').allInnerTexts();
    ok('除外理由の選択肢がある', reasons.length >= 5, reasons);
    await page.waitForTimeout(4200);
    await row('71000002').locator('select[data-reason="s1"]').selectOption({ index: 1 }); ok('除外理由を選ぶと、記録される', /記録しました/.test(await toast()));
    await page.waitForTimeout(4200); ok('保留を選ぶと、記録される', /記録しました/.test(await judge('71000003', '保留')));

    // 3. AI が除外とした文献を、まとめて自分の判定にする
    await page.locator('#scrList button[data-show="aiEx"]').click(); await page.waitForTimeout(300); t = await text('#scrList');
    ok('「AI 除外」で、AI が除外とした 3件が並ぶ', /71000004/.test(t) && /71000005/.test(t) && /71000006/.test(t) && !/71000001/.test(t), t.slice(0, 200));
    await page.locator('#aiConfirm').click(); await page.waitForFunction(() => /として記録しました/.test(document.querySelector('#main').innerText), null, { timeout: 15000 }).catch(() => {}); t = await text();
    ok('AI の除外を、自分の一次の判定として記録できる', /3件を、自分の一次の判定\(除外\)として記録しました/.test(t), t.slice(0, 300));
    let r = (await call('GET', '/screening/P1')).body; const mine = (pm) => (r.rows || r.candidates || []).find((x) => x.pmid === pm);
    ok('記録: 元雄良治の一次の判定が 6件', (r.rows || r.candidates || []).filter((x) => x.mine && x.mine.s1 && x.mine.s1.decision).length === 6, Object.keys(r));
    ok('相手の判定は、相手が判定する前は、0件', (mine('71000001').s1_others || []).length === 0);
    await go('dashboard'); t = await text(); ok('ホームの残りが、0件になり、時期①の行が消える(相手の判定の前)', !/判定する文献 6件/.test(t), t.slice(0, 300));

    // 4. もう 1人の担当(菊池健): 自分が判定した後に、相手の判定が出る
    await as('sr2', 'screening?cq=P1'); await all(); t = await rowText('71000001');
    ok('自分が判定する前は、相手の判定が出ない', !/元雄良治: 採用/.test(t), t.slice(-200));
    await judge('71000001', '採用'); t = await rowText('71000001');
    ok('2名の判定が同じとき、その判定が結果になる', /結果: 採用/.test(t) && /元雄良治/.test(t), t.slice(-240));
    await page.waitForTimeout(4200); await judge('71000002', '採用'); t = await rowText('71000002');
    ok('判定が分かれると、「不一致」と出る', /不一致/.test(t), t.slice(-240));
    await page.waitForTimeout(4200); await judge('71000003', '保留');
    await as('sr2', 'dashboard'); t = await text(); ok('ホームに、協議の依頼(判定が分かれた文献 1件)が出る', /判定が分かれた文献/.test(t) && /1件/.test(t), t.slice(0, 400));

    // 5. 協議の結論を記録する
    await as('sr2', 'screening?cq=P1'); await page.locator('#scrList button[data-show="conflict"]').click(); await page.waitForTimeout(300); t = await text('#scrList');
    ok('「不一致」に、判定が分かれた文献が並ぶ', /71000002/.test(t) && !/71000001/.test(t), t.slice(0, 200));
    await row('71000002').locator('button[data-final="s1"]').click(); await page.waitForSelector('#fBtn');
    await page.selectOption('#fDec', '採用'); await page.fill('#fWhy', '全文で、対象と介入を確かめる'); await page.fill('#fOpinion', '採用として、全文を読む'); await page.locator('#fBtn').click();
    await page.waitForSelector('#savedNote'); t = await text('#finalBox'); ok('協議の結論を記録できる', /協議の結論を記録しました: PMID 71000002\(一次\)/.test(t), t);
    r = (await call('GET', '/screening/P1')).body; const rows = r.rows || r.candidates || [];
    const res = Object.fromEntries(rows.map((x) => [x.pmid, (x.s1 || {}).decision || '']));
    ok('記録: 一次の結果(採用 2件、保留 1件、結果なし 3件)', res['71000001'] === '採用' && res['71000002'] === '採用' && res['71000003'] === '保留' && res['71000004'] === '', res);
    await page.locator('#scrReload').click(); await page.waitForFunction(() => /採用 2件、保留 1件/.test(document.querySelector('#main').innerText), null, { timeout: 15000 }).catch(() => {}); t = await text();   // 「件数を更新」
    ok('流れ図の件数が、記録と同じ(採用 2件、保留 1件)', /採用 2件、保留 1件/.test(t), (t.match(/一次スクリーニング\(タイトル・抄録\)の対象[\s\S]{0,80}/) || [''])[0]);
    ok('二次スクリーニングの対象が 3件(採用と保留)', /二次スクリーニング\(全文\)の対象: 3件/.test(t), (t.match(/二次スクリーニング\(全文\)の対象[^\n]*/) || [''])[0]);
    // 6. 作成経過の記録に、判定と協議の結論が残る
    await go('audit'); t = await text(); ok('作成経過の記録に、協議の結論が残る', /協議/.test(t) && /71000002/.test(t), t.slice(0, 400));
  } catch (e) { return T.fail(e); }
  await done(); })();
