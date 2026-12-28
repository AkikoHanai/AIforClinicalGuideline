// 初回のログイン: 委員が、委員の一覧から氏名を選ぶと、その場で、委員の記録にアカウントが登録される。権限は、委員の記録の内容で決まる。
// 統括委員会が、メールアドレスをあらかじめ登録した委員は、初回のログインで、その場で登録される。統括委員会は、誤った登録を除く。
// 利用者: new(委員の記録への登録の前のアカウント)、pre(アカウントの作成の前)、chair(華井明子)
const L = require('./lib');
(async () => { const T = await L.open('walk_first_login'); const { page, ok, as, go, text, toast, call, done } = T;
  try {
    const shown = async (sel) => !!(await page.$(`${sel}:not(.hidden)`));
    // 1. 登録の前のアカウント: 氏名を選ぶ画面が出る
    await as('new'); let t = await page.innerText('#gate');
    ok('登録の前のアカウントに、氏名を選ぶ画面が出る(ポータルの本体は、出ない)', (await shown('#gate')) && !(await shown('#app')) && /委員の一覧から、このアカウントを使う委員の氏名を選び、「登録する」を押してください。/.test(t), t.slice(0, 120));
    const opts = await page.$$eval('#gMember option', (es) => es.map((e) => e.textContent.trim())); const has = (n) => opts.includes(n);
    ok('一覧は、統括委員会の委員を除いた委員(38名)', opts.length === 39 && !has('華井明子') && !has('吉田陽一郎'), opts.length);
    ok('一覧に、委員の記録を除いた委員の氏名は出ない', !has('松坂和正'));
    ok('一覧に、2026年12月25日に加わった委員が出る。表記は、名簿のとおり', has('街勝憲') && has('藤川直美') && has('渡邊大地') && !has('渡辺大地') && has('鈴木雅雄') && has('船坂知華子'));
    let r = await call('GET', '/cq'); ok('登録の前は、CQ の一覧を取れない', r.status === 403, r.status);
    r = await call('GET', '/screening/P1'); ok('登録の前は、スクリーニングの記録を取れない', r.status === 403, r.status);
    // 2. 氏名を選ぶ前に押す
    await page.locator('#gateReg').click(); ok('氏名を選ぶ前は、登録されない', /氏名を選んでください/.test(await toast()));
    // 3. 氏名を選んで、登録する。ポータルが開く
    await page.selectOption('#gMember', { label: '藤川直美' }); await page.locator('#gateReg').click();
    await page.waitForSelector('#app:not(.hidden)', { timeout: 20000 }); await T.settle(); t = await text();
    ok('登録の後、その場でポータルが開く(最初の画面は Scope)', /^Scope/.test(t.trim()) && /SC-3_スコープ/.test(t), t.slice(0, 60));
    await go('dashboard'); t = await text(); ok('ホームに、氏名と役割が出る', /藤川直美\(SR委員\)/.test(t), t.slice(0, 100));
    const me = (await call('GET', '/me')).body; ok('権限は、委員の記録の内容(役割 SR委員、変更できる項目 F2)', (me.groups || []).includes('SR委員') && JSON.stringify(me.cqs) === '["F2"]' && me.name === '藤川直美', { groups: me.groups, cqs: me.cqs });
    await go('cq'); t = await text(); ok('CQ一覧の担当に、氏名が出る(NSAIDs による治療: 松岡宏・藤川直美)', /非ステロイド性消炎鎮痛薬\(NSAIDs\)による治療\s+非ステロイド性消炎鎮痛薬\(NSAIDs\)\s+松岡宏・藤川直美/.test(t), (t.match(/非ステロイド性消炎鎮痛薬\(NSAIDs\)による治療[^\n]*/) || [''])[0]);
    r = await call('PUT', '/screening/P1/71000001', { stage: 's1', decision: '採用' }); ok('担当の外の項目(牛車腎気丸による予防)には、判定を記録できない', r.status === 403, r);
    // 4. 同じアカウントで、もう一度開く: 氏名を選ぶ画面は出ない
    await as('new', 'dashboard'); ok('2回目からは、そのままポータルが開く', (await shown('#app')) && !(await shown('#gate')));
    // 5. 統括委員会の「利用者」に、登録が出る
    await as('chair', 'users'); t = await text();
    ok('「利用者」に、登録されたアカウントが出る(委員、メールアドレス、経緯)', /藤川直美\s+new@example\.org\s+本人/.test(t), (t.match(/[^\n]*new@example\.org[^\n]*/) || [''])[0]);
    ok('「利用者」に、件数が出る(委員の記録 40件、アカウントの登録がある委員 11名)', /委員の記録 40件。アカウントの登録がある委員 11名。登録されたアカウント 11件。/.test(t), (t.match(/委員の記録 \d+件[^\n]*/) || [''])[0]);
    // 6. あらかじめ登録: 統括委員会が、委員の記録に、メールアドレスを登録する
    const row = (n) => page.locator('#main tr[data-id]', { has: page.locator('td:first-child', { hasText: new RegExp('^' + n + '$') }) });
    await row('街勝憲').locator('button[data-edit]').click(); await page.waitForSelector('#uForm'); await page.fill('#uForm .uE', 'pre@example.org'); await page.locator('#uForm button[data-save]').click();
    const tp = await toast(); ok('アカウントの作成の前のメールアドレスを、あらかじめ登録できる', /メールアドレスを、あらかじめ登録しました。本人の Sign up の後に、その場で使えます/.test(tp), tp); await T.settle();
    t = await row('街勝憲').innerText(); ok('委員の行に、あらかじめ登録したメールアドレスが出る', /pre@example\.org/.test(t) && /あらかじめ登録\(アカウントの作成の前\)/.test(t), t);
    // 7. その委員の初回のログイン: 氏名を選ぶ操作なしで、その場で登録される
    await as('pre'); await page.waitForSelector('#app:not(.hidden)', { timeout: 20000 }); await T.settle(); await go('dashboard'); t = await text();
    ok('あらかじめ登録した委員は、初回のログインで、そのままポータルが開く', /街勝憲\(SR委員\)/.test(t) && !(await shown('#gate')), t.slice(0, 100));
    const me2 = (await call('GET', '/me')).body; ok('権限は、その委員の記録の内容(変更できる項目 N4。運動による治療)', JSON.stringify(me2.cqs) === '["N4"]', me2.cqs);
    // 8. 統括委員会が、誤った登録を除く。そのアカウントは、ポータルを使えなくなる
    await as('chair', 'users'); await row('藤川直美').locator('button[data-edit]').click(); await page.waitForSelector('#uForm');
    await page.waitForTimeout(4200); await page.locator('#uForm button[data-del]').click(); ok('統括委員会が、アカウントの登録を除ける', /登録を除きました/.test(await toast())); await T.settle();
    await as('new'); t = await page.innerText('#gate');
    ok('登録を除かれたアカウントには、その旨と、連絡先(統括委員長)が出る', (await shown('#gate')) && /このアカウント\(new@example\.org\)は、登録を除かれています。統括委員長に連絡してください。/.test(t), t.slice(0, 160));
    r = await call('GET', '/cq'); ok('登録を除かれたアカウントは、CQ の一覧を取れない', r.status === 403, r.status);
    // 9. 作成経過の記録に、登録と、登録を除いた操作が残る(統括委員会だけが見る記録)
    await as('chair', 'audit'); r = (await call('GET', '/audit')).body; const acts = JSON.stringify(r).match(/アカウント[^"]{0,20}/g) || [];
    ok('作成経過の記録に、アカウントの登録の記録が残る', acts.length >= 3, acts.slice(0, 6));
  } catch (e) { return T.fail(e); }
  await done(); })();
