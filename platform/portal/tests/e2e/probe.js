// 画面の内容を表示する(台本を書くときの下調べ用)。 node probe.js <利用者> <画面> [文字数]
const L = require('./lib');
(async () => { const { as, text, page, done, b } = await L.open('probe'); const [who, hash, n] = process.argv.slice(2);
  await as(who, hash); console.log((await text('#main')).slice(0, Number(n) || 2500)); console.log('--- buttons:', (await page.$$eval('#main button, #main select, #main input, #main a.btn', (es) => es.slice(0, 60).map((e) => (e.tagName + ':' + (e.id || e.name || '') + ':' + (e.innerText || e.value || e.placeholder || '').trim().slice(0, 24) + (e.dataset && Object.keys(e.dataset).length ? JSON.stringify(e.dataset).slice(0, 60) : ''))))).join(' | ')); await b.close(); })();
