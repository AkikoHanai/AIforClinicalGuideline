// Word・Excel の取り込み: 委員が、ファイルを受け取り、Excel で記入し、ポータルに選ぶ。ポータルが読んだ内容を表示し、「記録する」で、その委員の記録になる。
// スクリーニングの判定(Excel)は、受け取り → 記入 → 読み取り → 記録 までを確かめる。SR-5・SR-8(Excel)と Update版(Word)は、受け取るファイルが届くことを確かめる。
// 利用者: sr1(元雄良治)、chair(華井明子。委員を選んで、代わりに登録する)
const L = require('./lib'); const fs = require('fs'); const os = require('os'); const path = require('path'); const { execFileSync } = require('child_process');
(async () => { const T = await L.open('walk_import'); const { page, ok, as, go, text, toast, call, done } = T;
  try {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'e2e_import_'));
    // ファイルを選ぶ操作。ファイルの名前(日本語)と中身を、ブラウザに直接渡す(作業環境のブラウザは、日本語の名前のパスを受け付けないため。手元のファイルの名前は、英数字にする)
    const XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'; const pick = (kind, file, name) => page.locator(`#impTable input[data-put="${kind}"]`).setInputFiles({ name, mimeType: XLSX, buffer: fs.readFileSync(file) });
    // 「受け取る」を押して、ポータルが用意したファイルを受け取る。戻り値: ファイルの名前と、中身
    const receive = async (kind) => { const [resp] = await Promise.all([page.waitForResponse((x) => /\/import\/P1\/file/.test(x.url())), page.locator(`#impTable button[data-get="${kind}"]`).click()]);
      const r = await resp.json(); const m = await toast(); page.context().pages().slice(1).forEach((p) => p.close().catch(() => {}));
      const got = r.url ? await page.request.get(r.url) : null; return { r, m, status: resp.status(), body: got ? Buffer.from(await got.body()) : Buffer.alloc(0) }; };
    // 1. 画面
    await as('sr1', 'import?cq=P1'); let t = await text();
    ok('取り込みの画面に、4つの作業(スクリーニング、SR-5、SR-8、推奨文・解説)が出る', /① ② スクリーニングの判定\s+判定用の一覧\(Excel\)を受け取る/.test(t) && /③ SR-5 個別研究評価/.test(t) && /④ SR-8 エビデンス総体/.test(t) && /⑤ 推奨文・解説\s+Update版\(Word\)を受け取る/.test(t), t.slice(-300));
    ok('SR委員の画面には、「登録する委員」の選択が出ない(自分の記録として登録する)', !(await page.$('#impWho')));
    // 2. スクリーニングの判定用の一覧(Excel)を受け取る
    let f = await receive('screening');
    ok('判定用の一覧(Excel)を受け取れる(ファイルの名前に、委員の氏名)', f.status === 200 && /元雄良治 のファイルを用意しました: .*元雄良治\.xlsx/.test(f.m) && f.body.slice(0, 2).toString() === 'PK' && f.body.length > 5000, [f.status, f.m, f.body.length]);
    const base = path.join(tmp, 'received.xlsx'); fs.writeFileSync(base, f.body);
    // 3. 記入の前のファイルを選ぶ: 直す箇所が出る
    await pick('screening', base, f.r.name); await page.waitForSelector('#impCard'); t = await text('#impRes');
    ok('記入の前のファイルを選ぶと、記入する列の説明が出て、記録のボタンは出ない', /直す箇所/.test(t) && /記入された内容/.test(t) && (await page.locator('#impModes button').count()) === 0, t.slice(0, 300));
    // 4. Excel で記入する(一次の判定: 採用 1件、除外 1件と理由、保留 1件)
    const mine = path.join(tmp, 'filled.xlsx'); const filled = execFileSync('python3', [path.join(__dirname, 'fill_xlsx.py'), base, mine, '判定', 'I5=採用', 'I6=除外', 'J6=がん患者でない', 'I7=保留']).toString().trim();
    ok('Excel に記入した(一次の判定の列)', filled === 'I5=採用、I6=除外、J6=がん患者でない、I7=保留', filled);
    await pick('screening', mine, '元雄_判定.xlsx'); await page.waitForFunction(() => /一次の判定/.test((document.querySelector('#impRes') || {}).innerText || ''), null, { timeout: 15000 }).catch(() => {}); t = await text('#impRes');
    ok('記入したファイルを選ぶと、ポータルが読んだ内容が出る(採用 1件、除外 1件、保留 1件)', /読んだ内容: スクリーニングの判定/.test(t) && /一次の判定\s+採用 1件\s+除外 1件\s+保留 1件/.test(t), t.slice(0, 400));
    let r = (await call('GET', '/screening/P1')).body; const judged = () => (r.candidates || []).filter((x) => x.mine && x.mine.s1 && x.mine.s1.decision).length;
    ok('「記録する」を押す前は、記録は 0件', judged() === 0, judged());
    // 5. 記録する
    await page.locator('#impModes button[data-mode]').first().click(); await page.waitForSelector('#impOk', { timeout: 20000 }); t = await text('#impDone');
    ok('「記録する」で、3判定が、その委員の記録になる', /3判定を、元雄良治 の記録として記録しました\(記録 3\)/.test(t), t);
    r = (await call('GET', '/screening/P1')).body; const dec = Object.fromEntries((r.candidates || []).filter((x) => x.mine && x.mine.s1 && x.mine.s1.decision).map((x) => [x.pmid, x.mine.s1.decision + (x.mine.s1.reason ? '(' + x.mine.s1.reason + ')' : '')]));
    ok('記録: Excel の行の順の文献に、採用・除外(理由)・保留が入る', Object.keys(dec).length === 3 && Object.values(dec).sort().join('、') === '保留、採用、除外(がん患者でない)', dec);
    await page.locator('#impOk a').click(); await T.settle(); t = await text(); ok('記録の後の入口から、スクリーニングの画面に移り、判定済みの件数が出る', /判定済み: 元雄良治 一次 3 \/ 6/.test(t), (t.match(/判定済み: [^\n]*/) || [''])[0]);
    // 6. 同じファイルをもう一度選ぶ: 記録済みと出る
    await go('import?cq=P1'); await pick('screening', mine, '元雄_判定.xlsx'); await page.waitForSelector('#impCard'); t = await text('#impRes');
    ok('同じファイルをもう一度選ぶと、「記録済み」と出て、記録のボタンは出ない', /記録済みの判定と同じ行/.test(t) && /3件/.test(t) && (await page.locator('#impModes button').count()) === 0, t.slice(0, 300));
    // 7. 別の種類のファイル(Excel でないもの)を選ぶ
    const bad = path.join(tmp, 'memo.xlsx'); fs.writeFileSync(bad, 'これは Excel のファイルではない'); await page.waitForTimeout(4200);
    await pick('screening', bad, 'メモ.xlsx'); await page.waitForFunction(() => !/ファイルを読んでいます/.test(document.querySelector('#impRes').innerText) && document.querySelector('#impRes').innerText.trim().length > 0, null, { timeout: 15000 }).catch(() => {}); const mb = await text('#impRes');
    ok('Excel として読めないファイルは、記録されず、画面に理由が出る', mb.trim().length > 0 && (await page.locator('#impModes button').count()) === 0 && !/記録しました/.test(mb), mb.slice(0, 200));
    // 8. ほかの 3種類のファイルを受け取る
    await page.waitForTimeout(4200); f = await receive('sr5'); ok('SR-5 の様式(Excel)を受け取れる', f.status === 200 && f.body.slice(0, 2).toString() === 'PK' && /\.xlsx/.test(f.m), [f.status, f.m]);
    await page.waitForTimeout(4200); f = await receive('sr8'); ok('SR-8 の様式(Excel)を受け取れる', f.status === 200 && f.body.slice(0, 2).toString() === 'PK' && /\.xlsx/.test(f.m), [f.status, f.m]);
    await page.waitForTimeout(4200); f = await receive('etd'); ok('Update版(Word)を受け取れる', f.status === 200 && f.body.slice(0, 2).toString() === 'PK' && /\.docx/.test(f.m), [f.status, f.m]);
    // 9. 統括委員会: 委員を選んで、その委員のファイルを用意する(委員の代わりに登録する)
    await as('chair', 'import?cq=P1'); ok('統括委員会の画面には、「登録する委員」の選択が出る', !!(await page.$('#impWho')));
    const who = await page.$$eval('#impWho option', (es) => es.map((e) => e.textContent.trim())); ok('選べる委員は、この項目の担当の委員(元雄良治、菊池健)', who.includes('元雄良治') && who.includes('菊池健'), who);
    f = await receive('screening'); ok('委員を選ぶ前は、スクリーニングの一覧は作られない(判定する委員が決まらないため)', f.status === 400, [f.status, f.m]);
    await page.waitForTimeout(4200); await page.selectOption('#impWho', { label: '菊池健' }); await T.settle(); f = await receive('screening');
    ok('委員(菊池健)を選ぶと、その委員の一覧が用意される', f.status === 200 && /菊池健 のファイルを用意しました: .*菊池健\.xlsx/.test(f.m), [f.status, f.m]);
    // 10. 作成経過の記録
    const au = JSON.stringify((await call('GET', '/audit')).body); ok('作成経過の記録に、取り込みの記録が残る(ファイルの名前)', /元雄_判定\.xlsx/.test(au));
    fs.rmSync(tmp, { recursive: true, force: true });
  } catch (e) { return T.fail(e); }
  await done(); })();
