// 図解の手順書(PDF)を組む。材料: out/shots の画面の図(capture.js が作る)と、text.js の文。
//   node build_pdf.js      → out/図解_ポータルの手順_<氏名>.pdf
const { chromium } = require('playwright'); const fs = require('fs'); const path = require('path'); const T = require('./text');
const OUT = path.join(__dirname, 'out'); const info = JSON.parse(fs.readFileSync(path.join(OUT, 'info.json'), 'utf8'));
const key = (info.soron || '').replace('_', '-'); const title = info.soronTitle || ''; const S = T.steps;
const img = (n, w) => `<img src="shots/${n}.png" style="width:${w || 100}%">`;
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
// 文の中の「 」の語(画面のボタンと欄の名前)を、太字にする
const hl = (s) => esc(s).replace(/「([^」]+)」/g, '<b class="k">「$1」</b>');
const step = (n, text, body, cls = '') => `<section class="step ${cls}"><div class="num">${n}</div><div class="body"><p class="lead">${hl(text)}</p>${body || ''}</div></section>`;
const chip = (n, t) => `<div class="chip"><span>${n}</span>${esc(t)}</div>`;
const html = `<!doctype html><html lang="ja"><head><meta charset="utf-8"><style>
@page { size: A4; margin: 11mm 12mm 12mm; }
* { box-sizing: border-box; } body { margin: 0; font-family: "Noto Sans CJK JP", sans-serif; color: #152b4a; font-size: 10.5pt; line-height: 1.6; }
.head { background: #152b4a; color: #fff; border-radius: 10px; padding: 12px 18px 14px; display: flex; justify-content: space-between; align-items: flex-end; }
.head small { display: block; font-size: 8.5pt; opacity: .85; } .head h1 { margin: 2px 0 0; font-size: 21pt; line-height: 1.25; letter-spacing: .03em; }
.head .who { text-align: right; font-size: 11pt; font-weight: 700; line-height: 1.45; } .head .who small { font-weight: 400; }
h2 { font-size: 13pt; margin: 13px 0 7px; padding-left: 10px; border-left: 7px solid #d81b60; line-height: 1.3; }
.flow { display: flex; align-items: stretch; gap: 4px; margin-top: 9px; } .chip { flex: 1; background: #eaf0f8; border: 1.5px solid #c3d0e2; border-radius: 9px; padding: 7px 6px 8px; font-size: 9pt; font-weight: 700; text-align: center; line-height: 1.4; }
.chip span { display: block; width: 22px; height: 22px; line-height: 22px; border-radius: 50%; background: #152b4a; color: #fff; margin: 0 auto 4px; font-size: 10pt; }
.arrow { align-self: center; color: #d81b60; font-size: 13pt; font-weight: 700; }
.step { display: flex; gap: 10px; border: 1.5px solid #d5deea; border-radius: 10px; padding: 9px 12px 10px 10px; margin: 0 0 8px; break-inside: avoid; background: #fff; }
.num { flex: 0 0 30px; height: 30px; line-height: 30px; border-radius: 50%; background: #d81b60; color: #fff; font-weight: 700; font-size: 13pt; text-align: center; margin-top: 1px; }
.body { flex: 1; min-width: 0; } .lead { margin: 2px 0 6px; font-size: 11pt; font-weight: 500; } b.k { color: #b0124d; font-weight: 700; }
.shot { border: 1px solid #c3d0e2; border-radius: 6px; overflow: hidden; line-height: 0; margin-top: 4px; background: #f4f7fb; } .shot img { display: block; }
.two { display: flex; gap: 10px; align-items: flex-start; } .two > div { flex: 1; min-width: 0; }
.cap { font-size: 8.5pt; color: #46587a; margin: 3px 0 0; line-height: 1.45; }
.mini { display: flex; gap: 5px; align-items: stretch; margin: 4px 0 2px; } .mini div { flex: 1; background: #f4f7fb; border: 1.5px dashed #9fb2cc; border-radius: 8px; padding: 6px 8px; font-size: 9.5pt; line-height: 1.45; } .mini div b { display: block; color: #b0124d; }
.mini i { align-self: center; font-style: normal; color: #d81b60; font-weight: 700; }
.ask { background: #fff7e6; border: 1.5px solid #f0c36d; border-radius: 10px; padding: 8px 14px; margin-top: 4px; } .ask p { margin: 2px 0; font-weight: 500; }
.minds { border: 2px solid #152b4a; border-radius: 10px; padding: 8px 14px 6px; margin: 6px 0 9px; background: #f4f7fb; break-inside: avoid; } .minds h3 { margin: 0 0 4px; font-size: 12.5pt; color: #b0124d; } .minds b { font-size: 10pt; } .minds ul { margin: 2px 0 4px; padding-left: 1.2em; font-size: 9.5pt; line-height: 1.5; } .minds .two { gap: 16px; }
.fact { margin: 0 0 4px 2px; font-size: 10pt; font-weight: 500; } .step.pb { break-before: page; }
.foot { font-size: 8pt; color: #46587a; margin-top: 7px; } .pb { break-before: page; }
</style></head><body>
<div class="head"><div><small>がん薬物療法に伴う末梢神経障害診療ガイドライン2028年版　／　GL作成ポータル</small><h1>ポータルの手順(図解)</h1></div>
<div class="who">${info.cq ? `${esc(info.kind)}「${esc(info.cqTitle)}」<br>` : ''}${key ? `総論${esc(key)}「${esc(title)}」<br>` : ''}${esc(info.member)} 先生<br><small>${esc(T.date)} 作成</small></div></div>
<div class="flow">${chip(1, 'ログインする(初回は、アカウントを作り、氏名を選ぶ)')}${info.cq ? `<div class="arrow">▶</div>${chip(2, `${info.kind}の一次スクリーニング(文献ごとに、採用・除外・保留を選ぶ)`)}<div class="arrow">▶</div>${chip(3, '判定が分かれた文献の、協議の結論を記録する')}` : ''}${key ? `<div class="arrow">▶</div>${chip(info.cq ? 4 : 2, '総論の原稿(Word)を提出する')}` : ''}</div>
<h2>はじめに(初回だけ)</h2>
${step(1, S.start1, `<div class="two"><div style="flex:0 0 37%"><div class="shot">${img('1_login')}</div></div><div><p class="cap">① 「ログイン」を押す</p><p class="cap">ログインの画面に、パスワードの決め方と、確認コードのメールの差出人が出ます。</p><p class="cap">${esc(T.login.code)}</p></div></div>`)}
${step(2, S.start2, `<div class="mini"><div><b>「Sign up」を押す</b>ログインの次の画面</div><i>▶</i><div><b>メールアドレスとパスワードを決める</b>12文字以上。英大文字・英小文字・数字を含む</div><i>▶</i><div><b>確認コードを入力する</b>英語のメールで届く</div></div>`)}
${step(3, S.start3, `<div class="two"><div style="flex:0 0 36%"><div class="shot">${img('2_gate')}</div></div><div><p class="cap">① 氏名を選ぶ　② 「登録する」を押す</p><p class="cap">2回目からは、「ログイン」で、メールアドレスとパスワードを入力すると、ポータルが開きます。</p></div></div>`)}
${info.cq ? `<h2 class="pb">${esc(info.kind)}「${esc(info.cqTitle)}」の一次スクリーニング</h2>
<p class="fact">担当: ${esc(info.assignees)}${T.facts[info.cq] ? `　／　${esc(T.facts[info.cq])}` : ''}</p>
<div class="minds"><h3>${esc(T.minds.title)}</h3><div class="two"><div><b>Minds と同じ点</b><ul>${T.minds.same.map((x) => `<li>${esc(x)}</li>`).join('')}<li>${esc(T.minds.flow)}</li></ul></div><div style="flex:0 0 38%"><b>ポータルで加わる点</b><ul>${T.minds.added.map((x) => `<li>${esc(x)}</li>`).join('')}</ul></div></div></div>
${step(1, S.f1, `<div class="shot" style="width:90%">${img('f1_menu')}</div><p class="cap">① メニューの「スクリーニング・流れ図」を押す　② 「CQ」で、ご担当の項目(${esc(info.cqTitle)})を選ぶ</p><p class="cap">ホームの「いま行う作業」の「開く」を押すと、ご担当の項目が選ばれた状態で開きます。</p>`)}
${step(2, S.f2, `<div class="shot">${img('f3_row')}</div><p class="cap">① 「AI 採用候補」を押す　② 「抄録」を押して読む　③ 「自分」の欄で、採用・除外・保留のどれかを選ぶ　(図の文献は、見本の 4件)</p>`)}
${step(3, S.f3, T.noneNote[info.cq] ? `<p class="cap">${esc(T.noneNote[info.cq])}</p>` : '', 'pb')}
${step(4, S.f4, `<div class="shot">${img('f4_aiex')}</div><p class="cap">① 「AI 除外」を押す　② 残りの文献を、先生も除外と判定するときに押す(手順 5)</p>`)}
${step(5, S.f5)}
${step(6, S.f6, `<div class="shot">${img('f5_done')}</div><p class="cap">「一次(タイトル・抄録)を判定する: 判定する文献 0件」と出ます。</p>`)}
<h2 class="pb">判定が分かれた文献</h2>
${step(1, S.c1, `<div class="shot">${img('c1_notice')}</div><p class="cap">① ホームの「お知らせ」の「開く」を押す</p>`)}
${step(2, S.c2)}
${step(3, S.c3, `<div class="shot">${img('c2_row')}</div><p class="cap">① 「不一致」を押す　② 文献の行の「協議の結論を記録する」を押す</p>
<div class="shot" style="margin-top:7px">${img('c3_form')}</div><p class="cap">結論、協議の内容、第三者の意見、意見を述べた人を入力して、① 「協議の結論を記録する」を押す(図の入力は、見本)</p>`)}` : ''}
${key ? `<h2 class="pb">総論${esc(key)}「${esc(title)}」の執筆</h2>
${step(1, S.s1, `<div class="shot" style="width:56%">${img('3_menu')}</div><p class="cap">① メニューの「総論の執筆・査読」　② ご担当の行</p>`)}
${step(2, S.s2, `<div class="two"><div style="flex:0 0 52%"><div class="shot">${img('4_button')}</div></div><div><p class="cap">① 行の、タイトルの下の「依頼書・2023年版」を押す</p></div></div>
<div class="shot" style="margin-top:7px">${img('5_request')}</div><p class="cap">② 表の下に出る「依頼書(Word)を開く」を押す</p>`)}
${step(3, S.s3, `<div class="mini"><div><b>「変更履歴の記録」をオンにする</b>Word の「校閲」のタブ</div><i>▶</i><div><b>「2. 2023年版の全文」を直接修正する</b>依頼書(Word)の中</div><i>▶</i><div><b>依頼書の表を記入する</b>改訂の要点、追加・変更する表と図、追加する文献、2023年版から削除する記述</div></div>`)}
${step(4, S.s4, `<div class="shot" style="width:92%">${img('6_choose')}</div><p class="cap">① ファイルを選ぶボタンで、修正した Word のファイルを選ぶ(ボタンの文字は、ブラウザによって違います)　② 「提出」を押す</p>
<div class="shot" style="margin-top:8px">${img('7_note')}</div><div class="shot" style="width:92%;margin-top:5px">${img('7_submitted')}</div><p class="cap">状態が「提出済み」になり、「最新の原稿」に、ファイルの名前、提出の日時、氏名が出ます。</p>`, 'pb')}
${step(5, S.s5, `<div class="shot">${img('8_review')}</div><p class="cap">「査読コメント」の欄に、統括委員会のコメントが出ます(図のコメントは、見本)。</p>`)}` : ''}
<div class="ask"><p>${esc(S.ask1)}</p><p>${esc(S.ask2)}</p></div>
<p class="foot">${esc(T.note)}手順の文は、ポータルの「手順書」にある${info.cq ? '「4_手順書_時期1_一次スクリーニング」' : ''}${info.cq && key ? 'と' : ''}${key ? '「5_総論の執筆者の手順書」' : ''}と同じです。</p>
</body></html>`;
(async () => { fs.writeFileSync(path.join(OUT, 'guide.html'), html); const b = await chromium.launch(); const p = await b.newPage(); await p.goto('file://' + path.join(OUT, 'guide.html')); await p.evaluate(() => document.fonts.ready);
  const name = `図解_ポータルの手順_${info.member}.pdf`; await p.pdf({ path: path.join(OUT, name), format: 'A4', printBackground: true, preferCSSPageSize: true });
  await b.close(); console.log('PDF: ' + path.join(OUT, name)); })();
