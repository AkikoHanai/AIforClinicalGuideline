// 時期⑤ EtD と、時期⑥ 推奨の投票。担当の委員が、原稿(推奨文案)を保存して提出する。統括委員会が、COI を確かめて投票を開始し、投票者が全ての CQ を 1回で投票し、統括委員会が終了して集計する。
// 利用者: sr1(元雄良治)、sr2(菊池健)、chair(華井明子)、g1(古川孝広)、g2(松岡宏)、g3(内藤陽一)、lead(中川夏樹)
const L = require('./lib');
(async () => { const T = await L.open('walk_etd_vote'); const { page, ok, as, go, text, toast, call, done } = T;
  try {
    // 1. EtD: 担当の委員が、推奨文案を記入して、下書き保存する
    await as('sr1', 'etd?cq=P1'); let t = await text();
    ok('EtD に、担当と、2023年版の記述が出る', /担当: 元雄良治・菊池健/.test(t) && /2023年版/.test(t) && /牛車腎気丸を投与しないことを提案する/.test(t), t.slice(0, 200));
    await page.fill('#rec', 'CIPN の予防として、牛車腎気丸を投与しないことを提案する(通し確認)。'); await page.locator('#etdSave').click();
    ok('下書き保存できる', /保存しました/.test(await toast())); await page.waitForTimeout(600); t = await text();
    ok('保存した版と、状態(下書き)が、画面に出る', /第1版/.test(t) && /下書き/.test(t), (t.match(/EtD・推奨を[^\n]*/) || [''])[0]);
    // 2. 提出する。CQ は、投票可能になる
    await page.waitForTimeout(4200); await page.locator('#etdSubmit').click(); ok('提出できる', /提出しました/.test(await toast())); await page.waitForTimeout(600);
    let e = (await call('GET', '/etd/P1')).body.etd; ok('記録: 状態が「提出済み」、推奨文案が保存されている', e.status === '提出済み' && /通し確認/.test(e.rec_draft || ''), { status: e.status, rec: (e.rec_draft || '').slice(0, 30) });
    // 3. もう 1人の担当: 同じ原稿が出る。提出の後は、修正を保存する
    await as('sr2', 'etd?cq=P1'); t = await text();
    ok('もう 1人の担当に、同じ原稿が出る', (await page.inputValue('#rec')).includes('通し確認'));
    ok('提出の後は、ボタンが「修正を保存」になる', (await page.innerText('#etdSave')).trim() === '修正を保存' && !(await page.$('#etdSubmit')) && /状態 提出済み 投票可能/.test(t.replace(/\s+/g, ' ')), await page.innerText('#etdSave'));
    await page.fill('#rec', 'CIPN の予防として、牛車腎気丸を投与しないことを提案する(通し確認。菊池が修正)。'); await page.locator('#etdSave').click(); ok('修正を保存できる', /保存しました/.test(await toast()));
    e = (await call('GET', '/etd/P1')).body.etd; ok('記録: 修正の後も「提出済み」。最後に保存した委員と、版が残る', e.status === '提出済み' && /菊池が修正/.test(e.rec_draft || '') && e.saved_name === '菊池健' && e.rev === 3, { status: e.status, by: e.saved_name, rev: e.rev });

    // 4. 投票の準備(統括委員会): ほかの 9項目の EtD が提出されるまで、開始できない
    await as('chair', 'vote'); t = await text();
    ok('投票の画面に、EtD の提出の前の CQ の数が出る(9件)', /担当の委員が EtD を提出する CQ が 9件あります/.test(t), (t.match(/担当の委員が EtD を提出する CQ が[^\n]{0,40}/) || [''])[0]);
    ok('開始のボタンは、押せない状態', await page.locator('#vOpen').isDisabled());
    const cqs = (await call('GET', '/cq')).body.filter((c) => c.kind !== 'FRQ' && c.id !== 'P1');
    for (const c of cqs) { const r = await call('PUT', `/etd/${c.id}`, { rec_draft: `${c.title}: 推奨文案(通し確認)`, considerations: {}, status: '提出済み' }); if (r.status !== 200) throw new Error('EtD の用意: ' + JSON.stringify(r)); }
    await go('dashboard'); await go('vote'); t = await text();
    ok('全ての CQ の EtD が提出済みになると、提出の前の CQ の文が消える', !/担当の委員が EtD を提出する CQ が/.test(t), t.slice(300, 700));
    // 5. COI の確認: アカウントの登録がある委員(統括委員会・作成グループ)に、印を付ける
    const names = ['華井明子', '古川孝広', '松岡宏', '内藤陽一', '中川夏樹'];
    for (const n of names) await page.locator('#coiTable tr[data-id]', { hasText: n }).locator('.cOk').check();
    await page.locator('#coiSave').click(); ok('COI の確認を保存できる(5名)', /保存しました\(COI を確認した委員 5名\)/.test(await toast())); await T.settle();
    // 6. 開始: 確認の欄に印がないと、開始しない
    await page.waitForTimeout(4200); await page.locator('#vOpen').click(); ok('確認の欄に印がないと、開始しない', /確認の欄に印を付けてください/.test(await toast()));
    await page.waitForTimeout(4200); await page.locator('#vChecked').check(); await page.locator('#vOpen').click(); const ts = await toast();
    ok('投票を開始できる(10項目、投票者 5名)', /投票を開始しました\(10項目、投票者 5名\)/.test(ts), ts); await T.settle();

    // 7. 投票者: 全ての項目を選んで、1回で投票する
    const vote = async (who, choice, expectN) => { await as(who, 'vote'); const sels = page.locator('#vTable select[data-cq]'); const n = await sels.count();
      for (let i = 0; i < n; i++) await sels.nth(i).selectOption(choice); await page.locator('#vGo').click(); const m = await toast(); await T.settle(); return { n, m }; };
    await as('g1', 'vote'); t = await text(); ok('投票者に、投票の表(項目、推奨文案、選択)が出る', /牛車腎気丸による予防/.test(t) && (await page.locator('#vTable select[data-cq]').count()) === 10, t.slice(0, 200));
    await page.locator('#vTable select[data-cq]').first().selectOption('4'); await page.locator('#vGo').click();
    ok('全ての項目を選ぶまで、投票できない', /全ての項目を選んでください\(残り 9項目\)/.test(await toast())); await page.waitForTimeout(4200);
    let v = await vote('g1', '4'); ok('投票できる(古川孝広。10項目)', /投票しました/.test(v.m) && v.n === 10, v);
    v = await vote('g2', '4'); ok('投票できる(松岡宏)', /投票しました/.test(v.m), v);
    v = await vote('g3', '4'); ok('SR担当の項目は、投票の対象から外れる(内藤陽一は 9項目)', /投票しました/.test(v.m) && v.n === 9, v);
    v = await vote('lead', '4'); ok('投票できる(中川夏樹)', /投票しました/.test(v.m), v);
    await as('g1', 'vote'); t = await text(); ok('投票の後は、投票済みと出て、結果は、終了の後に出ると示される', /第1回に投票済みです。結果は、統括委員会が投票を終了した後に、この画面に表示されます。/.test(t) && !(await page.$('#vGo')), t.slice(-200));
    // 8. 統括委員会: 終了して、集計する(華井明子は、投票の前。参加 4名 / 5名 = 80%)
    await as('chair', 'vote'); await page.locator('#vClose').click(); const tc = await toast(); ok('終了して、集計できる(成立 10項目)', /集計しました\(成立 10項目、次の回の対象 0項目\)/.test(tc), tc); await T.settle(); t = await text();
    ok('集計の結果が、画面に出る', /成立/.test(t) && /牛車腎気丸による予防/.test(t), t.slice(0, 300));
    e = (await call('GET', '/etd/P1')).body.etd; ok('成立した強さと、投票の集計が、EtD・推奨に入る(4名が参加し、4名が同じ選択)', /^4 /.test(String(e.strength)) && e.vote.participants === 4 && e.vote.eligible === 5 && e.vote.counts[3] === 4 && e.vote.agreement === 100, { strength: e.strength, vote: e.vote });
  } catch (e) { return T.fail(e); }
  await done(); })();
