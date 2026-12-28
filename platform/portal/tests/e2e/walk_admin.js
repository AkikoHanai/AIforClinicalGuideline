// 統括委員会の画面: 「利用者」の「初期データの作成」で、設定が、企画書の機械可読版の指示(辞退、担当の交代、担当の追加、氏名の表記)を、委員の記録に反映する。
// 辞退と担当の変更の記録は、統括委員会だけが閲覧できる(統括委員長の指摘 2026-12-25)。ほかの委員の画面には、出ない。
// 利用者: chair(華井明子)、sr1(元雄良治)、suzuki(鈴木雅雄)、new(登録の前のアカウント)
const L = require('./lib');
(async () => { const T = await L.open('walk_admin'); const { page, ok, as, go, text, toast, call, done } = T;
  try {
    const OLD = '渡' + '辺大地';   // 以前の字体(名簿の表記は 渡邊大地)
    const pre = await page.request.post(T.BASE + '/__setup/before_december_25'); if (!pre.ok()) throw new Error('用意: ' + pre.status());
    const urow = (n) => page.locator('#main tr[data-id]', { has: page.locator('td:first-child', { hasText: new RegExp('^' + n + '$') }) });
    const cells = async (n) => (await urow(n).locator('td').allInnerTexts()).map((x) => x.replace(/\s+/g, ' ').trim());
    const cqRow = async (title) => { const t = await text(); return (t.split('\n').find((l) => l.includes(title + '\t')) || '').replace(/\t/g, ' | '); };

    // 1. 反映の前(2026-12-24 までの版で作った記録)
    await as('chair', 'users'); let t = await text();
    ok('反映の前: 委員の記録 39件。辞退した委員の記録と、以前の字体の氏名がある', /委員の記録 39件/.test(t) && (await urow('松坂和正').count()) === 1 && (await urow(OLD).count()) === 1 && (await urow('街勝憲').count()) === 0, (t.match(/委員の記録 \d+件[^\n]*/) || [''])[0]);
    // 2. 「初期データの作成」を押す(本番では、setup_portal.sh が同じ処理を呼ぶ)
    await page.locator('#seedBtn').click(); let m = await toast(); ok('「初期データの作成」で、委員の記録 2件が作られる', /2件を作成しました/.test(m), m); await T.settle(); await page.waitForTimeout(500); t = await text();
    ok('反映の後: 委員の記録 40件。辞退した委員の記録は除かれ、氏名は名簿の表記になる', /委員の記録 40件/.test(t) && (await urow('松坂和正').count()) === 0 && (await urow(OLD).count()) === 0 && (await urow('渡邊大地').count()) === 1, (t.match(/委員の記録 \d+件[^\n]*/) || [''])[0]);
    let c = await cells('街勝憲'); ok('街勝憲の記録: 役割 SR委員、変更できる項目 運動による治療', c[2] === 'SR委員' && c[3] === '運動による治療', c);
    c = await cells('藤川直美'); ok('藤川直美の記録: 役割 SR委員、変更できる項目 NSAIDs による治療', c[2] === 'SR委員' && c[3] === '非ステロイド性消炎鎮痛薬(NSAIDs)による治療', c);
    c = await cells('荒尾晴惠'); ok('荒尾晴惠の記録: 変更できる項目は 0件(SR の辞退)。役割と総論(J-4)は、そのまま', c[3] === '' && /作成グループ/.test(c[2]) && c[4] === '総論J-4', c);
    c = await cells('山本瀬奈'); ok('山本瀬奈の記録: 変更できる項目は、運動による予防', c[3] === '運動による予防' && c[4] === '総論L', c);
    c = await cells('鈴木雅雄'); ok('鈴木雅雄の記録: 役割に 総論の執筆者、変更できる総論に K が加わる', /SR委員/.test(c[2]) && /総論の執筆者/.test(c[2]) && c[4] === '総論K', c);
    c = await cells('華井明子'); ok('華井明子の記録: 変更できる項目は 0件。総論は M', c[3] === '' && c[4] === '総論M', c);
    // 3. CQ一覧の担当
    await go('cq');
    ok('CQ一覧: 運動による治療は 街勝憲・大岩彩乃', / \| 街勝憲・大岩彩乃 \| /.test(await cqRow('運動による治療')), await cqRow('運動による治療'));
    ok('CQ一覧: 運動による予防は 山本瀬奈・鈴木克喜', / \| 山本瀬奈・鈴木克喜 \| /.test(await cqRow('運動による予防')), await cqRow('運動による予防'));
    ok('CQ一覧: NSAIDs による治療は 松岡宏・藤川直美', / \| 松岡宏・藤川直美 \| /.test(await cqRow('非ステロイド性消炎鎮痛薬(NSAIDs)による治療')), await cqRow('非ステロイド性消炎鎮痛薬(NSAIDs)による治療'));
    ok('CQ一覧: ガバペンチノイドによる治療は 渡邊大地・釆野優', / \| 渡邊大地・釆野優 \| /.test(await cqRow('ガバペンチノイド(プレガバリン、ミロガバリン)による治療')), await cqRow('ガバペンチノイド(プレガバリン、ミロガバリン)による治療'));
    t = await text(); ok('CQ一覧に、辞退した委員の氏名と、以前の字体は出ない', !/松坂/.test(t) && !t.includes(OLD) && !/荒尾/.test(t));
    // 4. 作成経過の記録(統括委員会): 反映の記録を、語で探せる
    const find = async (q) => { await page.fill('#audQ', q); await page.locator('#audFind').click(); await page.waitForTimeout(700); return text(); };
    await go('audit'); await page.locator('#main button[data-view="all"]').click(); await page.waitForTimeout(500);
    t = await find('辞退'); ok('統括委員会の記録に、辞退の反映が残る(松坂和正、荒尾晴惠)', /辞退の反映/.test(t) && /松坂和正/.test(t) && /荒尾晴惠/.test(t), t.slice(-300));
    t = await find('担当の交代'); ok('統括委員会の記録に、担当の交代の反映が残る(山本瀬奈)', /担当の交代の反映/.test(t) && /山本瀬奈/.test(t), t.slice(-200));
    t = await find('担当の追加'); ok('統括委員会の記録に、担当の追加の反映が残る(鈴木雅雄)', /担当の追加の反映/.test(t) && /鈴木雅雄/.test(t), t.slice(-200));
    t = await find('氏名の表記'); ok('統括委員会の記録に、氏名の表記の変更が残る', /委員の記録の氏名の表記/.test(t) && /渡邊大地/.test(t), t.slice(-200));
    const adminAll = JSON.stringify((await call('GET', '/audit')).body);
    // 5. ほかの委員の画面には、辞退と担当の変更の記録が出ない
    await as('sr1', 'audit'); await page.locator('#main button[data-view="all"]').click(); await page.waitForTimeout(500);
    t = await find('辞退'); ok('SR委員の「作成経過の記録」で「辞退」を探すと、0件', !/辞退の反映/.test(t) && !/松坂/.test(t), t.slice(-200));
    const memberAll = JSON.stringify((await call('GET', '/audit')).body);
    ok('SR委員が受け取る記録に、辞退・担当の交代・担当の追加・氏名の表記の記録が入っていない', /辞退の反映/.test(adminAll) && !/辞退の反映|担当の交代の反映|担当の追加の反映|委員の記録の氏名の表記/.test(memberAll) && !/松坂/.test(memberAll) && !memberAll.includes(OLD));
    ok('SR委員が受け取る記録に、項目の担当を変えた記録(企画書に合わせて更新: 担当)が入っていない', /担当 /.test(adminAll) && !/"detail": ?"[^"]*担当 [^"]*(荒尾|山本|松坂)/.test(memberAll));
    for (const pg of ['dashboard', 'cq', 'screening?cq=P1', 'etd?cq=P1', 'docs']) { await go(pg); t = await text(); if (/松坂|辞退/.test(t)) { ok(`SR委員の画面(${pg})に、辞退した委員の氏名と「辞退」の語が出ない`, false, (t.match(/[^\n]*(松坂|辞退)[^\n]*/) || [''])[0]); } }
    ok('SR委員の画面(ホーム、CQ一覧、スクリーニング、EtD、手順書)に、辞退した委員の氏名と「辞退」の語が出ない', true);
    const u = await call('GET', '/users'); ok('SR委員は、委員の記録の一覧を取れない', u.status === 403, u.status);
    // 6. 権限が、委員の記録の内容に従う
    await as('suzuki', 'soron'); ok('鈴木雅雄が、総論 K を提出できる画面になる', (await page.locator('#main tr[data-key="K"] button[data-act=upload]').count()) === 1, await text());
    await as('new'); const opts = await page.$$eval('#gMember option', (es) => es.map((e) => e.textContent.trim()));
    ok('初回のログインの一覧に、辞退した委員の氏名と、以前の字体は出ない。加わった委員は出る', !opts.includes('松坂和正') && !opts.includes(OLD) && opts.includes('渡邊大地') && opts.includes('街勝憲') && opts.includes('藤川直美'), opts.length);
    // 7. もう一度「初期データの作成」を押す: 同じ指示は、1回だけ反映される
    const n1 = (adminAll.match(/辞退の反映/g) || []).length;
    await as('chair', 'users'); await page.locator('#seedBtn').click(); m = await toast(); ok('もう一度押すと、0件を作成(委員の記録は変わらない)', /0件を作成しました/.test(m), m); await T.settle();
    const n2 = (JSON.stringify((await call('GET', '/audit')).body).match(/辞退の反映/g) || []).length; ok('同じ指示は、1回だけ反映される(辞退の反映の記録の件数が同じ)', n1 > 0 && n1 === n2, [n1, n2]);
    // 8. 統括委員会が、画面で直した内容は、次の設定の後も残る
    await urow('荒尾晴惠').locator('button[data-edit]').click(); await page.waitForSelector('#uForm'); const box = page.locator('#uForm input[type=checkbox][value="N2"]');
    if (await box.count()) { await box.check(); await page.waitForTimeout(4200); await page.locator('#uForm button[data-save]').click(); const m1 = await toast(); await page.waitForSelector('#uForm', { state: 'detached' }); await T.settle();
      c = await cells('荒尾晴惠'); ok('統括委員会が、委員の記録に、変更できる項目を加えられる', /保存しました/.test(m1) && c[3] === '運動による予防', [m1, c]); await page.waitForTimeout(4200);
      await page.locator('#seedBtn').click(); const m2 = await toast(); await page.waitForTimeout(1200); await T.settle(); c = await cells('荒尾晴惠');
      ok('統括委員会が画面で加えた項目は、次の「初期データの作成」の後も残る', /0件を作成しました/.test(m2) && c[3] === '運動による予防', [m2, c]); }
    else ok('委員の記録の変更の画面に、項目の選択の欄がある', false, await page.innerText('#uForm'));
  } catch (e) { return T.fail(e); }
  await done(); })();
