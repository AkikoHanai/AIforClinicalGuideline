/* GL作成ポータルの画面。Cognito(認可コード + PKCE)でログインし、API を呼ぶ。
   CIPN診療ガイドライン2023年版の手順(Minds)を踏襲する。判断は委員が行い、画面は本文の該当箇所を示し、記録する。 */
(function () {
  const C = window.PORTAL_CONFIG || {};
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const S = { token: null, me: null, meta: null, cqs: [] };
  const Q = () => Object.fromEntries(new URLSearchParams((location.hash.split("?")[1] || "")));
  const go = (page, q) => (location.hash = page + (q ? "?" + new URLSearchParams(q) : ""));

  // ---------- ログイン ----------
  const authBase = () => `https://${C.domain}.auth.${C.region}.amazoncognito.com`;
  const redirect = () => location.origin + "/";
  const b64url = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  async function login() {
    const verifier = b64url(crypto.getRandomValues(new Uint8Array(32)));
    sessionStorage.setItem("pkce", verifier);
    const challenge = b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)));
    const q = new URLSearchParams({ response_type: "code", client_id: C.clientId, redirect_uri: redirect(), scope: "openid email profile", code_challenge: challenge, code_challenge_method: "S256" });
    location.href = `${authBase()}/oauth2/authorize?${q}`;
  }
  async function exchange(code) {
    const body = new URLSearchParams({ grant_type: "authorization_code", client_id: C.clientId, code, redirect_uri: redirect(), code_verifier: sessionStorage.getItem("pkce") || "" });
    let r;
    try { r = await fetch(`${authBase()}/oauth2/token`, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body }); }
    catch (e) { const er = new Error(`ログインの確認で、通信に失敗しました(${e.message})`); er.status = 0; throw er; }
    if (!r.ok) { const er = new Error("ログインの確認に失敗しました。もう一度ログインしてください"); er.status = r.status; throw er; }
    const t = await r.json(); sessionStorage.setItem("id_token", t.id_token);
    history.replaceState({}, "", redirect() + (location.hash || "#scope"));
  }
  function logout() { sessionStorage.clear(); location.href = `${authBase()}/logout?${new URLSearchParams({ client_id: C.clientId, logout_uri: redirect() })}`; }
  function tokenValid(t) { try { const p = JSON.parse(atob(t.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))); return p.exp * 1000 > Date.now() + 60000; } catch { return false; } }

  // ---------- API ----------
  async function api(path, method = "GET", body) {
    let r;
    try { r = await fetch(C.apiUrl + path, { method, headers: { Authorization: "Bearer " + S.token, "Content-Type": "application/json" }, body: body !== undefined ? JSON.stringify(body) : undefined }); }
    catch (e) { const er = new Error(`通信に失敗しました(${e.message})`); er.status = 0; er.path = path; throw er; }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { const er = new Error(j.error || j.message || `エラー(${r.status})`); er.status = r.status; er.path = path; er.body = j; throw er; }
    return j;
  }
  // ログイン後の読み込みに失敗したとき、理由を画面に残す(消えるメッセージだけにしない)。自動で再読み込みしない
  function claims(t) { try { return JSON.parse(decodeURIComponent(escape(atob(t.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))))); } catch { return {}; } }
  function bootFail(step, e) {
    const c = claims(S.token || sessionStorage.getItem("id_token") || ""), g = c["cognito:groups"];
    $("#login").classList.remove("hidden"); $("#app").classList.add("hidden"); $("#gate").classList.add("hidden");
    let box = $("#bootErr"); if (!box) { box = document.createElement("div"); box.id = "bootErr"; box.className = "note need"; $("#login").appendChild(box); }
    box.innerHTML = `<b>ポータルの読み込みに失敗しました。</b>下の内容を、統括委員長に送ってください。<br>処理: ${esc(step)}<br>内容: ${esc(e.message || e)}${e.status !== undefined ? `(HTTP ${esc(e.status)})` : ""}<br>
      利用者: ${esc(c.email || "(不明)")} / 役割: ${esc(Array.isArray(g) ? roleNames(g) : g || "(なし)")}<br>ログインの期限: ${c.exp ? esc(new Date(c.exp * 1000).toLocaleString("ja-JP")) : "(不明)"}<br>接続先: ${esc(C.apiUrl || "(設定なし)")}<br>${e.status === 0 ? "別のネットワークでも試してください。<br>" : ""}
      <button id="bootRetry">再読み込み</button> <button id="bootOut">ログインし直す</button>`;
    $("#bootRetry").addEventListener("click", () => location.reload()); $("#bootOut").addEventListener("click", logout);
  }
  function toast(msg, bad) { const t = $("#toast"); t.textContent = msg; t.className = "toast" + (bad ? " bad" : ""); setTimeout(() => t.classList.add("hidden"), 4000); }
  // 論文の PDF を、新しいタブで開く。タブは、ボタンを押した時点で開き、PDF のアドレスを受け取った後に、PDF を表示する(ボタンを押した後に、時間を置いて開くタブを、止めるブラウザがあるため)
  async function openPdf(cqid, pmid) {
    const w = window.open("", "_blank");
    try { const r = await api(`/papers/${cqid}/${pmid}/pdf-url`); if (w) w.location.href = r.url; else toast("新しいタブを開く許可が必要です。ブラウザの設定で、このサイトのポップアップを許可してください", true); }
    catch (e) { if (w) w.close(); throw e; }
  }
  const AUDIT_LINK = '<a href="#audit">作成経過の記録</a>';
  const saved = (html, id) => { S.saved = { page: (location.hash || "#scope").slice(1).split("?")[0], html, id }; };   // 記録した内容と、記録が残る場所を、次に画面を表示するとき、タイトルの下に出す
  const can = (...gs) => S.me && S.me.groups.some((g) => gs.includes(g));
  const isAdmin = () => can("統括委員会", "事務局");
  const isLead = () => can("統括委員会", "事務局", "SR委員長");
  const isGroup = () => can("統括委員会", "作成グループ", "SR委員長", "事務局");
  const own = (c) => (S.me.cqs || []).includes(c?.id);   // この CQ・FRQ の記録を変更できるか(委員の記録に、統括委員会が設定した内容。氏名や担当表の表記では決めない)
  const ownSoron = (s) => (S.me.soron || []).includes(s?.key);   // この総論の原稿を変更できるか(同上)
  const roleName = (g) => (g === "総説執筆者" ? "総論の執筆者" : g);   // 役割の表示用の名称(記録とログインの役割の名前は、変えない)
  const roleNames = (gs) => (gs || []).map(roleName).join("・");
  const pick = (cls, items, on) => items.map(([v, t]) => `<label class="tag"><input type="checkbox" class="${cls}" value="${esc(v)}" ${(on || []).includes(v) ? "checked" : ""}> ${esc(t)}</label>`).join("");   // 選択の欄(役割、CQ・FRQ、総論)
  const picked = (el, cls) => [...el.querySelectorAll("." + cls + ":checked")].map((c) => c.value);
  const cqItems = () => S.cqs.map((c) => [c.id, c.title]), cqNames = (ids) => (ids || []).map((i) => (S.cqs.find((c) => c.id === i) || {}).title || i).join("、");
  const tag = (v, cls) => `<span class="tag ${cls || (v === "完了" || v === "確定" ? "ok" : v ? "run" : "")}">${esc(v)}</span>`;
  const sel = (opts, cur, attrs = "", blank = false) => `<select class="sm" ${attrs}>${blank ? '<option value="">—</option>' : ""}${opts.map((o) => `<option value="${esc(o)}" ${String(o) === String(cur) ? "selected" : ""}>${esc(o)}</option>`).join("")}</select>`;
  const selL = (opts, labels, cur, attrs = "") => `<select class="sm" ${attrs}><option value="">—</option>${opts.map((o) => `<option value="${esc(o)}" ${String(o) === String(cur) ? "selected" : ""}>${esc(labels[o] || o)}</option>`).join("")}</select>`;   // 値と表示名が違う選択肢
  const DESIGN = { RCT: "RCT", non_RCT: "非ランダム化比較試験", meta_analysis: "メタアナリシス", other: "その他" };
  const okLine = (names, state, c) => `承認: ${(names || []).map((n) => esc(sei(n, c))).join("・") || "なし"}${state ? `(${state})` : ""}`;   // 担当の委員の承認の状況
  const diffs = (mine, others, labels, c) => Object.entries(others || {}).map(([n, o]) => { const d = Object.keys(labels).filter((k) => String((o || {})[k] ?? "") !== String((mine || {})[k] ?? "")); return d.length ? `<div>${esc(sei(n, c))} との違い: ${d.map((k) => `${esc(labels[k])} ${esc(String((o || {})[k] ?? "") || "空欄")}`).join("、")}</div>` : ""; }).join("");
  const vsel = (cur, attrs = "") => sel([0, -1, -2], cur === null || cur === undefined ? "" : cur, attrs, true);
  const full = (a) => (S.meta?.names || {})[a] || String(a || "");   // 企画書の担当表の表記(姓)を、名簿の氏名で表示する(統括委員長の指摘 2026-12-09。表示用)
  const fulls = (t) => String(t || "").split("・").map(full).join("・");
  const tanto = (c) => [...(c?.assignees || []).map(full), ...(Number(c?.open_call) ? ["公募"] : [])].join("・");   // 担当(企画書の担当表。名簿の氏名で表示する)。決まっていない枠は「公募」
  const kubun = (c) => String(c?.category || "").replace(/\(監修:.*\)$/, ""), kanshu = (c) => full((String(c?.category || "").match(/\(監修:(.+?)\)$/) || [])[1] || "");   // 企画書 2_1 の区分と、監修
  const groups = (list) => list.reduce((g, c) => { const k = kubun(c), last = g[g.length - 1]; if (last && last.k === k) last.rows.push(c); else g.push({ k, sup: kanshu(c), rows: [c] }); return g; }, []);   // 区分ごとにまとめる(順は、企画書の順のまま)
  const kubunCells = (g, i) => i ? "" : `<td rowspan="${g.rows.length}">${esc(g.k)}</td><td rowspan="${g.rows.length}">${esc(g.sup || "—")}</td>`;   // 区分と監修の欄(区分の最初の行に、まとめて出す)
  const cqSelect = (cur, id) => `<select id="${id}">${groups(S.cqs).map((g) => `<optgroup label="${esc(g.k)}">${g.rows.map((c) => `<option value="${esc(c.id)}" ${c.id === cur ? "selected" : ""}>${esc(c.title)}</option>`).join("")}</optgroup>`).join("")}</select> <span class="small">担当: ${esc(tanto(S.cqs.find((c) => c.id === cur)))}</span>`;
  const sup = (t) => esc(t).replace(/\^([^^]{1,24})\^/g, "<sup>$1</sup>");   // 2023年版の本文の、上付きの文献番号(^1)^ の形)
  const para23 = (p) => {   // 2023年版の総論の 1段落。見出し(段落 ID なし)、表・図(行ごと)、署名、文献
    const hd = (p.head || []).map((h) => `<div class="phead">${esc(h)}</div>`).join(""), fig = p.kind === "fig" || (!p.kind && /^［[^］]*\(2023年版 p\.\d+\)］/.test(p.text)), i = p.text.indexOf("］");
    const body = fig ? `<div class="pfig"><b>${esc(p.text.slice(1, i))}</b>${p.text.slice(i + 1).split(" ／ ").filter((r) => r.trim()).map((r) => `<div>${esc(r)}</div>`).join("")}</div>`
      : `<div class="${p.kind === "sign" ? "psign" : p.kind === "ref" ? "pref" : ""}">${sup(p.text)}</div>`;
    return `${hd}<div class="para"><span class="pid">${esc(p.id)}</span>${body}</div>`; };
  const sei = (n) => String(n || "");   // 表の中でも、委員の氏名(名簿の氏名)で出す(以前は、企画書の担当表の表記(姓)に縮めていた)
  const impLink = (cqid) => `<a class="tag" href="#import?cq=${esc(cqid)}">Word・Excel で作業する</a>`;   // Word・Excel で直したファイルを取り込む画面(統括委員長の指示 2026-12-09)
  const manual = (h, period, label) => { const doc = /^[1-6]$/.test(String(period)) ? "手順書_時期" + period : period; return `<a class="tag" href="#view?doc=${encodeURIComponent(doc)}&h=${encodeURIComponent(h)}">${label || "手順書"}</a>`; };   // 手順書の該当の章を、画面に表示する
  const docLinks = (d) => d.available === false ? "登録前" : `<a href="#view?name=${encodeURIComponent(d.name)}">開く</a>${d.drive ? ` <a href="${esc(d.drive)}" target="_blank" rel="noopener">Google Drive</a>` : ""} <a href="${esc(d.url)}">ダウンロード</a>`;
  const auditTable = (list) => `<table><tr><th>日時</th><th>操作者</th><th>操作</th><th>対象</th><th>内容</th></tr>${list.map((a) => `<tr><td class="small">${esc(a.at.slice(0, 16).replace("T", " "))}</td><td>${esc(a.actor)}</td><td>${esc(a.action)}</td><td>${esc(a.target)}</td><td class="small">${esc(a.detail)}</td></tr>`).join("") || "<tr><td colspan=5 class='muted'>なし</td></tr>"}</table>`;

  // ---------- 本文の参照ウィンドウ ----------
  function paraPanel(text, highlight) {
    const hl = new Set(highlight || []);
    const secJa = { abstract: "抄録", methods: "Method", results: "Result", discussion: "Discussion", other: "その他", references: "文献" };
    const abs = String(text.source || "").startsWith("抄録");   // 抄録は、全ての区分を表示する
    const hasMR = !abs && text.paragraphs.some((p) => p.section === "methods" || p.section === "results");
    const note = abs ? "" : !text.paragraphs.length ? '<p class="muted">画像の PDF です。本文は、「PDF」を押して確認してください。</p>' : (!hasMR ? '<p class="muted">Method・Result の見出しが見つかる論文では、その部分を表示します。この論文は、全文を表示しています。</p>' : "");
    return `<div class="paras">${note}<div class="row"><label><input type="checkbox" id="onlyMR" ${hasMR ? "checked" : ""}> Method・Result だけ表示</label><input id="paraFind" placeholder="本文を検索" size="20"> ${text.source && text.source !== "pypdf" ? `<span class="tag">${esc(text.source)}</span>` : ""}</div>
      ${text.paragraphs.map((p) => `<div class="para ${hl.has(p.id) ? "hl" : ""}" data-sec="${p.section}" data-id="${esc(p.id)}"><span class="pid">${esc(p.id)}</span> <span class="tag">${secJa[p.section] || p.section}${p.page ? " p." + esc(p.page) : ""}</span><div>${esc(p.text)}</div></div>`).join("")}</div>`;
  }
  function wireParas(root) {
    const apply = () => { const only = root.querySelector("#onlyMR")?.checked; const q = (root.querySelector("#paraFind")?.value || "").toLowerCase();
      root.querySelectorAll(".para").forEach((d) => { const okSec = d.classList.contains("hl") || (d.dataset.sec !== "references" && (!only || d.dataset.sec === "methods" || d.dataset.sec === "results")); const okQ = !q || d.textContent.toLowerCase().includes(q); d.style.display = okSec && okQ ? "" : "none"; }); };
    root.querySelector("#onlyMR")?.addEventListener("change", apply); root.querySelector("#paraFind")?.addEventListener("input", apply); apply();
  }

  // ---------- 画面 ----------
  // SR-5 の評価シート(Minds の様式【SR-5 評価シート 介入研究】の列の順)。1つのアウトカムの全ての研究を行に並べ、AI下書きを入れて表示する。担当の委員が、行ごとに直して承認する(統括委員長の指摘 2026-12-07)
  const sr5Sheet = async (m, cqid, c, outcome) => {
    const K = S.meta.item_keys, NB = K.indexOf("bias_summary");   // バイアスリスクの個別の項目は NB 件。その次が「まとめ」
    const H3 = ["ランダム化", "コンシールメント", "盲検化", "盲検化", "ITT", "アウトカム不完全報告", "選択的アウトカム報告", "早期試験中止", "その他のバイアス"];
    const TWO = new Set(["blinding_participants", "blinding_assessors"]);   // 盲検化の 2項目は、0 と -1 の 2段階
    const NUM = ["ctrl_den", "ctrl_num", "int_den", "int_num"], EFF = ["measure", "value", "ci_low", "ci_high"], MEAS = ["RR", "OR", "HR", "MD", "SMD"];
    const edits = {};   // 保存の前の修正(PMID → { v: 項目 → 値, why: 項目 → 理由, n: 欄 → 値 })。1行を承認しても、ほかの行の修正を残す
    const dv = (...xs) => { const x = xs.find((v) => v !== null && v !== undefined && v !== "" && v !== "null"); return x === undefined ? "" : x; };
    const pct = (n, d) => { const a = parseFloat(n), b = parseFloat(d); return isFinite(a) && isFinite(b) && b > 0 ? (Math.round(1000 * a / b) / 10).toFixed(1) : ""; };
    const vcls = (v) => (v === 0 || v === "0" ? "v0" : v === -1 || v === "-1" ? "v1" : v === -2 || v === "-2" ? "v2" : "");
    const scr = (r) => { const sc = r.screen || {}; return sc.s2 ? `二次: ${sc.s2}` : sc.s1 ? `一次: ${sc.s1}` : sc.ai ? `AI ${sc.ai}(委員の判定前)` : ""; };
    let d = null, openPrep = false;
    const canRow = (r) => d.can_edit && r.stage3 && !r.final && !r.reconcile && !(r.submitted_me && !d.lead);   // 修正と承認ができる行
    const src = (r) => (r.final ? { rec: r.final, ai: null } : { rec: r.mine || {}, ai: r.ai || null });   // 表に出す内容: 確定。確定の前は、自分の評価(なければ AI下書き)
    const val = (r, k) => { const e = edits[r.pmid]; if (e && e.v && k in e.v) return e.v[k]; const { rec, ai } = src(r), it = (rec.items || {})[k]; return it && it.v !== null && it.v !== undefined ? it.v : ai ? dv((ai.items[k] || {}).v) : ""; };
    const num = (r, k) => { const e = edits[r.pmid]; if (e && e.n && k in e.n) return e.n[k]; const { rec, ai } = src(r), g = NUM.includes(k) ? "counts" : "effect"; return dv((rec[g] || {})[k], ai ? (ai[g] || {})[k] : ""); };
    const draftV = (r, k) => (r.ai ? dv((r.ai.items[k] || {}).v) : "");
    const changed = (r, k) => !r.final && !!r.ai && String(val(r, k)) !== String(draftV(r, k));   // AI下書きと違う値の欄
    const quote = (r, k) => { const e = edits[r.pmid]; if (e && e.why && k in e.why) return e.why[k]; const { rec, ai } = src(r), it = (rec.items || {})[k]; return changed(r, k) || !ai ? (it ? it.quote || "" : "") : (ai.items[k] || {}).quote || ""; };
    const state = (r) => r.final ? tag("確定", "ok") : r.reconcile ? `<span class="tag warn">2名の内容が違う</span>` : r.submitted_me ? tag("承認済み", "ok") : edits[r.pmid] ? `<span class="tag run">修正中(保存前)</span>` : r.mine ? tag("一時保存", "run")
      : r.ai ? `<span class="tag">AI下書き${r.basis === "抄録" ? "(抄録から)" : ""}</span>` : r.ai_status === "作成中" ? `<span class="tag run">AI下書きを作成中</span>` : r.ai_status === "失敗" ? `<span class="tag warn">AI下書き: 作成できず</span>` : `<span class="tag">下書きなし</span>`;
    const link = (r) => `#f45?cq=${esc(cqid)}&pmid=${esc(r.pmid)}&outcome=${encodeURIComponent(outcome)}`;
    const head = `<colgroup><col style="width:7%"><col style="width:4.6%">${K.map(() => '<col style="width:3.2%">').join("")}${NUM.concat(["p1", "p2"]).map(() => '<col style="width:3.1%">').join("")}<col style="width:3.6%"><col style="width:3.6%"><col style="width:7.2%"><col style="width:7.4%"></colgroup>
      <tr><th colspan="2" class="stick">個別研究</th><th colspan="${NB + 1}">バイアスリスク</th><th colspan="${K.length - NB - 1}">非直接性</th><th colspan="6">リスク人数(アウトカム率)</th><th rowspan="3">効果指標(種類)</th><th rowspan="3">効果指標(値)</th><th rowspan="3">信頼区間</th><th rowspan="3">状態と承認</th></tr>
      <tr><th rowspan="2" class="stick">研究コード</th><th rowspan="2">研究デザイン</th><th colspan="2">選択バイアス</th><th>実行バイアス</th><th>検出バイアス</th><th colspan="2">症例減少バイアス</th><th colspan="3">その他</th><th rowspan="2">まとめ</th>
        <th rowspan="2">対象</th><th rowspan="2">介入</th><th rowspan="2">対照</th><th rowspan="2">アウトカム</th><th rowspan="2">まとめ</th><th rowspan="2">対照群分母</th><th rowspan="2">対照群分子</th><th rowspan="2">(%)</th><th rowspan="2">介入群分母</th><th rowspan="2">介入群分子</th><th rowspan="2">(%)</th></tr>
      <tr>${H3.map((h) => `<th>${h}</th>`).join("")}</tr>`;
    const row = (r) => { const ed = canRow(r), pm = esc(r.pmid), a = (k, f) => `data-pm="${pm}" data-k="${k}" data-f="${f}"`;
      const item = (k) => { const v = val(r, k); return `<td class="c ${vcls(v)} ${ed && changed(r, k) ? "chg" : ""}" data-cell="${pm}|${k}">${ed ? (TWO.has(k) ? sel([0, -1], v, a(k, "v"), true) : vsel(v === "" ? null : v, a(k, "v"))) : `<b>${v === "" ? "—" : esc(v)}</b>`}</td>`; };
      const box = (k) => `<td class="num">${ed ? `<input ${a(k, "n")} value="${esc(num(r, k))}">` : esc(num(r, k))}</td>`;
      const meas = num(r, "measure"), opts = MEAS.includes(meas) || meas === "" ? MEAS : MEAS.concat([meas]);
      return `<tr data-row="${pm}" class="${edits[r.pmid] ? "dirty" : ""}"><td class="stick"><a href="${link(r)}" title="${esc(r.title || "")}">${esc(r.code || r.pmid)}</a><div class="small">PMID ${pm}</div></td><td>${esc(DESIGN[r.design] || r.design || "")}</td>
        ${K.map(item).join("")}${box("ctrl_den")}${box("ctrl_num")}<td class="num" data-pct="${pm}|ctrl">${pct(num(r, "ctrl_num"), num(r, "ctrl_den"))}</td>${box("int_den")}${box("int_num")}<td class="num" data-pct="${pm}|int">${pct(num(r, "int_num"), num(r, "int_den"))}</td>
        <td>${ed ? sel(opts, meas, a("measure", "n"), true) : esc(meas)}</td>${box("value")}<td class="num">${ed ? `<input class="half" ${a("ci_low", "n")} value="${esc(num(r, "ci_low"))}">〜<input class="half" ${a("ci_high", "n")} value="${esc(num(r, "ci_high"))}">` : num(r, "ci_low") !== "" ? `${esc(num(r, "ci_low"))}〜${esc(num(r, "ci_high"))}` : ""}</td>
        <td data-state="${pm}">${state(r)}${ed ? `<br><button class="approve" data-approve="${pm}">承認する</button>` : ""}${r.reconcile ? `<br><a href="${link(r)}">照合する</a>` : ""}${r.stage3 ? "" : `<div class="small">${esc(scr(r))}</div>`}</td></tr>`; };
    const crow = (r) => { const ed = canRow(r), pm = esc(r.pmid);
      return `<tr><td class="stick"><a href="${link(r)}">${esc(r.code || r.pmid)}</a><div class="small">本文と根拠</div></td>${K.map((k) => { const q_ = quote(r, k), ask = ed && (changed(r, k) || !r.ai);
        return `<td data-ccell="${pm}|${k}">${ask ? `<input data-pm="${pm}" data-k="${k}" data-f="why" value="${esc(q_)}" placeholder="修正の理由">` : `<span class="small" title="${esc(q_)}">${esc(q_.length > 46 ? q_.slice(0, 46) + "…" : q_)}</span>`}</td>`; }).join("")}</tr>`; };
    const chead = `<colgroup><col style="width:7%">${K.map(() => '<col style="width:6.2%">').join("")}</colgroup><tr><th class="stick">研究コード</th>${H3.map((h, i) => `<th>${h}${i === 2 ? "(実行)" : i === 3 ? "(検出)" : ""}</th>`).join("")}<th>バイアスリスク まとめ</th>${["対象", "介入", "対照", "アウトカム", "まとめ"].map((h) => `<th>非直接性 ${h}</th>`).join("")}</tr>`;
    const payload = (r, submitted) => { const e = edits[r.pmid] || {}, mine = r.mine || {}, ai = r.ai || {}, items = {};
      K.forEach((k) => { const raw = val(r, k), v = raw === "" || raw === null || raw === undefined ? null : Number(raw), a = (ai.items || {})[k], it = (mine.items || {})[k], why = e.why && k in e.why ? e.why[k] : null;
        items[k] = a && v !== null && v === a.v ? { v, evidence: a.evidence || [], quote: a.quote || "" } : it && v === it.v ? { v, evidence: it.evidence || [], quote: why === null ? it.quote || "" : why } : { v, evidence: [], quote: why || "" }; });   // 下書きのまま承認した項目は、下書きの根拠と引用を記録する
      return { items, instrument: mine.instrument || ai.instrument || "", note: mine.note || "", counts: Object.fromEntries(NUM.map((k) => [k, String(num(r, k))])),
        effect: { ...Object.fromEntries(EFF.map((k) => [k, String(num(r, k))])), ci_level: String(dv((mine.effect || {}).ci_level, (ai.effect || {}).ci_level)) }, submitted }; };
    const draw = async () => { const keep = [...m.querySelectorAll(".scroll")].map((x) => x.scrollLeft), y = window.scrollY;
      d = await api(`/f45/${cqid}?outcome=${encodeURIComponent(outcome || "")}`); outcome = d.outcome;
      const A = d.rows.filter((r) => r.stage3), B = d.rows.filter((r) => !r.stage3), nFin = A.filter((r) => r.final).length, nMe = A.filter((r) => !r.final && r.submitted_me).length, nWait = A.filter(canRow).length, nDirty = Object.keys(edits).length;
      const tbl = (rows, cls) => `<div class="scroll"><table class="sheet sr5 ${cls}">${head}${rows.map(row).join("")}</table></div><h4>コメント(該当するセルに記入)</h4><div class="scroll"><table class="sheet sr5c">${chead}${rows.map(crow).join("")}</table></div>`;
      m.innerHTML = `<h2>SR-5 個別研究評価シート(介入研究)</h2><div class="row">CQ ${cqSelect(cqid, "cqSel")} アウトカム <select id="outSel">${d.outcomes.map((o) => `<option ${o === outcome ? "selected" : ""}>${esc(o)}</option>`).join("")}</select> ${manual("個別研究の評価(SR-5)", 3)} <button id="sr5Forms">Minds の様式(公式テンプレートの書式)を出力</button> ${impLink(cqid)}</div>
        <ol class="steps"><li>表に、全ての研究の AI下書きが入っている。研究コードを押すと、本文の該当箇所と根拠を表示する</li><li>違う欄を直す。直した欄は、下の「コメント」の表に、修正の理由を書く</li><li>行の「承認する」を押す。担当の委員 2名の内容が一致すると、確定する</li></ol>
        <table class="form sr5head"><tr><th>診療ガイドライン</th><td>${esc(d.guideline)}</td><th>CQ・FRQ</th><td>${esc(d.title)}</td></tr><tr><th>対象</th><td>${esc(d.pico.P)}</td><th>介入</th><td>${esc(d.pico.I)}</td></tr><tr><th>対照</th><td>${esc(d.pico.C)}</td><th>アウトカム</th><td><b>${esc(outcome)}</b></td></tr></table>
        <p class="small">各項目の評価は「高(-2)」「中／疑い(-1)」「低(0)」の 3段階。盲検化の 2項目は、0 と -1 の 2段階。</p>
        <h3>時期③の対象: 二次スクリーニングで採用の文献と、登録した論文(${A.length}件)</h3>
        <p class="note" id="sr5Count">確定 ${nFin}件、自分が承認済み ${nMe}件、これから承認する ${nWait}件。枠で囲んだ欄は、AI下書きから直した欄。</p>
        ${A.length ? tbl(A, "") : `<p class="muted">時期③の対象の文献は 0件です。<a href="#papers?cq=${esc(cqid)}">論文</a>で、二次スクリーニングで採用の文献を登録すると、ここに並びます。</p>`}
        ${d.can_edit && A.length ? `<div class="row"><button id="sr5Save" ${nDirty ? "" : "disabled"}>直した行を一時保存する(${nDirty}行)</button></div>` : ""}
        ${B.length ? `<details id="sr5Prep" ${openPrep ? "open" : ""}><summary>スクリーニングの途中の文献(時期①②): ${B.length}件。AI下書きを、先に用意してあります</summary><p class="small">二次スクリーニングで採用になると、上の表に移り、修正と承認ができます。</p>${tbl(B, "ro")}</details>` : ""}`;
      m.querySelectorAll(".scroll").forEach((x, i) => { x.scrollLeft = keep[i] || 0; }); window.scrollTo(0, y);
      const nav = () => go("f45", { cq: $("#cqSel").value, outcome: $("#outSel").value }); $("#cqSel").addEventListener("change", () => go("f45", { cq: $("#cqSel").value })); $("#outSel").addEventListener("change", nav);
      $("#sr5Prep")?.addEventListener("toggle", (ev) => { openPrep = ev.target.open; });
      $("#sr5Forms").addEventListener("click", async () => { try { const r = await api(`/export/${cqid}/forms`), f = (r.forms || []).find((x) => (x.sheets || []).includes("SR-5-1")); if (f && f.url) window.open(f.url, "_blank"); else toast("SR-5 の様式の出力は 0件です", true); } catch (e) { toast(e.message, true); } });
      const by = Object.fromEntries(d.rows.map((r) => [r.pmid, r]));
      const touch = (el) => { const pm = el.dataset.pm, k = el.dataset.k, f = el.dataset.f, r = by[pm]; if (!r) return; const e = (edits[pm] = edits[pm] || { v: {}, why: {}, n: {} });
        if (f === "v") { e.v[k] = el.value; const td = el.closest("td"); td.className = `c ${vcls(el.value)} ${changed(r, k) ? "chg" : ""}`;
          const cc = m.querySelector(`[data-ccell="${pm}|${k}"]`); if (cc) { const q_ = quote(r, k); cc.innerHTML = changed(r, k) || !r.ai ? `<input data-pm="${esc(pm)}" data-k="${k}" data-f="why" value="${esc(e.why[k] || "")}" placeholder="修正の理由">` : `<span class="small" title="${esc(q_)}">${esc(q_.length > 46 ? q_.slice(0, 46) + "…" : q_)}</span>`; } }
        else if (f === "why") e.why[k] = el.value;
        else { e.n[k] = el.value; ["ctrl", "int"].forEach((g) => { const c_ = m.querySelector(`[data-pct="${pm}|${g}"]`); if (c_) c_.textContent = pct(num(r, g + "_num"), num(r, g + "_den")); }); }
        m.querySelector(`tr[data-row="${pm}"]`)?.classList.add("dirty"); const st = m.querySelector(`[data-state="${pm}"] .tag`); if (st) st.outerHTML = '<span class="tag run">修正中(保存前)</span>';
        const sv = $("#sr5Save"); if (sv) { sv.disabled = false; sv.textContent = `直した行を一時保存する(${Object.keys(edits).length}行)`; } };
      m.querySelectorAll("table.sr5, table.sr5c").forEach((t) => { t.addEventListener("change", (ev) => ev.target.dataset.pm && touch(ev.target)); t.addEventListener("input", (ev) => ev.target.dataset.pm && ev.target.tagName === "INPUT" && touch(ev.target)); });
      const put = (r, submitted) => api(`/f45/${cqid}/${r.pmid}/${encodeURIComponent(outcome)}`, "PUT", payload(r, submitted));
      m.querySelectorAll("button[data-approve]").forEach((b) => b.addEventListener("click", async () => { const r = by[b.dataset.approve]; b.disabled = true;
        try { const x = await put(r, true); delete edits[r.pmid]; toast(x.final ? "承認しました。2名の内容が一致し、確定しました" : x.reconcile ? `承認しました。2名の内容が違う欄が ${x.diff}件あります。2名のホームの「お知らせ」に、協議の依頼を出しました(統括委員長が、メールでも知らせます)` : "承認しました"); await draw(); } catch (e) { b.disabled = false; toast(e.message, true); } }));
      $("#sr5Save")?.addEventListener("click", async () => { let n = 0; try { for (const pm of Object.keys(edits)) { await put(by[pm], false); delete edits[pm]; n += 1; } toast(`${n}行を一時保存しました`); } catch (e) { toast(e.message, true); } await draw(); }); };
    await draw();
  };

  const pages = {
    async dashboard(m) {
      // ホーム: 項目ごとに、いま行う作業(残りがある最初の時期の作業)を 1つだけ示す(統括委員長の決定 2026-12-07: 作業の時期は 6つ。画面は全て出したまま、順番を示す)
      const d = await api("/dashboard"); const showSr = can("統括委員会", "事務局", "SR委員長", "SR委員", "作成グループ"), showSoron = can("統括委員会", "事務局", "総説執筆者");
      const href = (page, q) => "#" + page + (q && Object.keys(q).length ? "?" + new URLSearchParams(q) : "");
      const link = (t, page, q) => `<a href="${href(page, q)}">${t}</a>`;
      const P = Object.fromEntries((d.periods || []).map((x) => [x.no, x])); const pname = (no) => (P[no] ? `${P[no].mark} ${P[no].name}` : "");
      const nowRows = (d.now || []).map((r) => `<tr><td>${esc(r.title)}</td><td class="nw">${esc(pname(r.period))}</td>
        <td>${r.items.map((it) => `${esc(it.label)}${it.n ? ` <b>${it.n}</b>${esc(it.unit || "件")}` : ""} ${link("開く", it.page, it.q)}`).join("<br>")}</td></tr>`);
      const soronTodo = (d.approvals || []).filter((a) => a.can && a.page === "soron");
      const soronTable = !showSoron || !((d.my_soron || []).length || soronTodo.length) ? "" : `<table><tr><th>総論</th><th>状態</th><th></th></tr>${(d.my_soron || []).map((x) => `<tr><td>総論${esc(x.label)} ${esc(x.title)}</td><td>${esc(x.status)}</td><td class="nw">${link("開く", "soron")}</td></tr>`).join("")}
        ${soronTodo.map((a) => `<tr><td>${esc(a.target)}</td><td>${esc(a.kind)}</td><td class="nw">${link("開く", "soron")}</td></tr>`).join("")}</table>`;
      const nothing = !nowRows.length && !soronTable;
      const order = (d.periods || []).map((x) => `${x.mark} ${x.name}`).join(" → ");
      const cellNow = (c) => (c.now ? `${esc(pname(c.now))}` : "—");
      const on = (c, no) => (c.now === no ? ' class="num now"' : ' class="num"');
      const overview = !(showSr && can("統括委員会", "事務局", "SR委員長", "作成グループ")) ? "" : `<div class="card"><h3>全 CQ・FRQ の記録(件数)</h3>
        <p class="small">列は、作業の時期の順です。「いまの時期」は、残りがある最初の時期です(記録から数えます)。</p>
        <div class="scroll"><table><tr><th>区分</th><th>CQ・FRQ</th><th>担当</th><th>いまの時期</th><th>① 一次<br><span class="small">結果あり / 対象</span></th><th>② 二次<br><span class="small">結果あり / 対象</span></th><th class="nw">採用</th><th>③ SR-5<br><span class="small">確定 / 対象</span></th><th>④ SR-8<br><span class="small">記入 / アウトカム</span></th><th>⑤ EtD<br><span class="small">状態</span></th></tr>
        ${groups(d.cq).map((g) => g.rows.map((c, i) => { const n = c.counts, f = n.flow, nc = f.s1_conflict + f.s2_conflict; return `<tr class="${c.mine ? "mine" : ""}">${i ? "" : `<td rowspan="${g.rows.length}">${esc(g.k)}</td>`}<td>${link(esc(c.title), "papers", { cq: c.id })}</td><td class="nw">${esc(tanto(c))}</td>
          <td class="nw">${cellNow(c)}</td><td${on(c, "1")}>${f.s1_target - f.s1_open} / ${f.s1_target}</td><td${on(c, "2")}>${f.s2_target - f.s2_open} / ${f.s2_target}${nc ? ` <a href="${href("screening", { cq: c.id, show: "conflict" })}">不一致 ${nc}</a>` : ""}</td>
          <td class="num">${link(f.s2_include, "screening", { cq: c.id })}</td><td${on(c, "3")}>${n.f45_fixed} / ${n.f45_need}</td><td${on(c, "4")}>${n.sr8} / ${n.outcomes}</td><td${on(c, "5")}>${esc(n.etd_status || "記録なし")}</td></tr>`; }).join("")).join("")}</table></div></div>`;
      S.noticeN = (d.notices || []).length; S.mailN = d.mail_wait || 0; S.noticeAt = Date.now();   // メニューの赤い件数(協議の依頼)と、統括委員会の「お知らせの送信」の人数
      m.innerHTML = `<h2>ホーム</h2><p class="small">${esc(S.me.name || S.me.email)}(${esc(roleNames(S.me.groups))})</p>
        ${(d.notices || []).length ? `<div class="card alert" id="notices"><h3>お知らせ(協議の依頼 ${d.notices.length}件)</h3><p class="small">相手の委員と、判定・内容が違うものです。統括委員長が、メールでも知らせます。</p><table><tr><th>内容</th><th></th></tr>
          ${d.notices.map((n) => `<tr><td><b>${esc(n.kind)}</b>: ${esc(n.text)}</td><td class="nw">${link("開く", n.page, n.q)}</td></tr>`).join("")}</table></div>` : ""}
        ${d.mail_wait ? `<div class="card" id="mailWait"><h3>委員へのお知らせ(メール) ${d.mail_wait}名</h3><p class="small">統括委員長が、メールで知らせる相手です。「開く」を押すと、相手ごとの宛先・件名・本文が出ます。</p><p>${link("開く", "notify")}</p></div>` : ""}
        ${showSr ? `<div class="card"><h3>いま行う作業</h3>
          ${nowRows.length ? `<table><tr><th>項目</th><th>時期</th><th>作業と、残りの件数</th></tr>${nowRows.join("")}</table>` : `<p class="muted">${S.me.name ? "いま行う作業は、0件です。" : "氏名の登録が必要です。統括委員長に連絡してください。"}</p>`}
          <p class="small">作業の順番: ${esc(order)}</p>
          <p class="small">項目ごとに、残りがある最初の時期の作業を表示します。残りが 0件になると、次の時期の作業に替わります。</p></div>` : ""}
        ${soronTable ? `<div class="card"><h3>担当の総論</h3>${soronTable}</div>` : ""}
        ${can("統括委員会", "事務局", "SR委員長", "作成グループ") ? '<div class="row"><button id="glBtn">ガイドライン草案(Word)を出力</button></div>' : ""}
        ${!showSr && nothing ? `<div class="card"><p class="muted">${S.me.name ? "担当の総論は、0件です。" : "氏名の登録が必要です。統括委員長に連絡してください。"}</p></div>` : ""}
        ${overview}`;
      $("#glBtn")?.addEventListener("click", async () => { try { const r = await api("/export/guideline"); if (r.url) window.open(r.url, "_blank"); toast("出力しました"); } catch (e) { toast(e.message, true); } });
    },

    async cq(m) {
      const list = await api("/cq"); S.cqs = list; const p0 = (list[0] || {}).pico || {};
      m.innerHTML = `<h2>CQ一覧</h2>
        <div class="card">P: <b>${esc(p0.P)}</b> / I: 下表の介入(I) / C: <b>${esc(p0.C)}</b> / O: <b>${esc(p0.O)}</b>(全 CQ・FRQ で共通)</div>
        <table style="margin-top:12px"><tr><th>区分</th><th>監修</th><th>CQ・FRQ</th><th>介入(I)</th><th>担当</th><th>画面</th></tr>
        ${groups(list).map((g) => g.rows.map((c, i) => `<tr class="${own(c) ? "mine" : ""}">${kubunCells(g, i)}<td>${esc(c.title)}${c.pico.O !== p0.O ? ` <span class="small">(アウトカム: ${esc(c.pico.O)})</span>` : ""}</td><td>${esc(c.pico.I)}</td><td>${esc(tanto(c))}</td>
          <td class="nw"><a href="#search?cq=${esc(c.id)}">検索の記録</a> <a href="#screening?cq=${esc(c.id)}">スクリーニング</a> <a href="#papers?cq=${esc(c.id)}">論文</a> <a href="#f45?cq=${esc(c.id)}">SR-5</a> <a href="#sr8?cq=${esc(c.id)}">SR-8</a> <a href="#etd?cq=${esc(c.id)}">EtD</a></td></tr>`).join("")).join("")}</table>`;
    },

    async papers(m) {
      const q = Q(); const cqid = q.cq || S.cqs[0]?.id; const c = S.cqs.find((x) => x.id === cqid);
      const [list, ad] = await Promise.all([api("/papers/" + cqid), api(`/papers/${cqid}/adopted`)]); const ed = own(c) || isLead(); const n = ad.counts;
      const cite = (p) => esc([String(p.authors || "").split(/[,;]/)[0], p.journal, p.year].filter(Boolean).join(". "));
      const prep = ad.prep || {}, hm = (t) => String(t || "").slice(11, 16);   // 書類の用意(AI下書き)の状態
      const AIS = { "作成中": "作成中(数分後に表示)", "作成前": "作成前", "作成できず": "作成できず", "抄録なし": "抄録なし(PDF の登録の後に、本文から作る)", "除外": "下書きの対象外(スクリーニングで除外)" };
      const CL = { design: "研究デザイン", cancer: "がん種", chemo_class: "化学療法の分類", chemo_drugs: "薬剤名", n_total: "対象者数", n_int: "介入群の人数", intervention_detail: "介入", comparator_detail: "対照", followup: "評価時点" };
      const has = (o) => Object.values(o || {}).some(Boolean);   // 値が 1つでもあるか(全ての欄が空の記録は、ないものとして扱う)
      // 表に出す研究特性: 2名の承認が一致した内容。なければ、自分が承認した内容。なければ、下書き(委員が直した下書き、または AI の候補)
      const view = (p) => has(p.chars) ? [p.chars, ""] : has(p.chars_mine) ? [p.chars_mine, "自分の承認"] : has(p.chars_ai) ? [p.chars_ai, has(p.chars_draft?.chars) ? `下書き(${sei(p.chars_draft.by_name, c)} が修正)` : `AI下書き(${p.info_basis === "本文" || p.has_pdf ? "本文" : "抄録"}から)`] : [{}, ""];
      const cnt = (s) => list.filter((p) => !has(view(p)[0]) && p.ai_state === s).length, noInfo = list.filter((p) => !has(view(p)[0])).length;
      const todoN = list.filter((p) => (["作成前", "作成できず"].includes(p.ai_state) && !has(view(p)[0])) || p.sr5.ai === "失敗").length + (prep.running ? 0 : ad.unregistered.length);   // 研究特性、または SR-5 の AI下書きがない文献
      const busy = prep.running || list.some((p) => p.ai_state === "作成中");
      const rowHtml = (p) => { const [ch, from] = view(p);
          const sc = p.screen || {}, scr = sc.s2 ? `二次: ${sc.s2}` : sc.s1 ? `一次: ${sc.s1}` : sc.ai ? `AI ${sc.ai}(委員の判定前)` : "";
          return `<tr data-pmid="${esc(p.pmid)}"><td><a href="https://pubmed.ncbi.nlm.nih.gov/${esc(p.pmid)}/" target="_blank" rel="noopener">${esc(p.pmid)}</a>
            <div>${ed ? '<button data-act="chars" class="primary">研究特性を編集</button> ' : ""}<a class="tag" href="#f45?cq=${esc(cqid)}&pmid=${esc(p.pmid)}">SR-5</a></div>
            <div>${p.has_pdf ? '<button data-act="pdf">PDF</button> ' : '<span class="small">PDF の登録前</span> '}${ed && !p.has_pdf ? `<button data-fill="${esc(p.pmid)}" data-title="${esc(p.title)}">PMID を入力欄に入れる</button> ` : ""}${ed && p.has_pdf && !String(p.status || "").startsWith("本文抽出済") ? '<button data-act="extract">本文を抽出する</button>' : ""}</div>
            ${ed && !p.prepared ? '<div><button data-act="unreg">登録を取り消す</button></div>' : ""}</td>
          <td>${esc(p.title)}<div class="small">${cite(p)}</div></td><td>${esc(DESIGN[ch.design] || ch.design || "")}</td>
          <td class="num">${esc(ch.n_total || "")}${ch.n_int ? " / " + esc(ch.n_int) : ""}</td><td class="small">${esc(ch.intervention_detail || "")}</td><td class="small">${esc(ch.comparator_detail || "")}</td><td class="small">${esc(ch.followup || "")}</td>
          <td class="small">${scr ? esc(scr) + "<br>" : ""}${!has(ch) && p.ai_state ? `AI下書き: ${esc(AIS[p.ai_state] || p.ai_state)}${p.ai_error ? `<br>${esc(p.ai_error)}` : ""}<br>` : ""}研究特性: ${from ? esc(from) + "。" : ""}${okLine(p.chars_ok_by, p.chars_state, c)}<br>SR-5: 提出 ${p.sr5.submitted.length}名${p.sr5.final ? "、確定" : ""}${p.sr5.ai === "失敗" ? "。AI下書き: 作成できず" : p.sr5.ai === "作成中" ? "。AI下書き: 作成中" : ""}${p.prepared ? "" : `<br>登録: ${esc(sei(p.registered_by, c) || "—")}`}</td></tr>`; };
      const unregHtml = (p) => `<tr data-pmid="${esc(p.pmid)}"><td><a href="https://pubmed.ncbi.nlm.nih.gov/${esc(p.pmid)}/" target="_blank" rel="noopener">${esc(p.pmid)}</a>
            <div><span class="small">PDF の登録前</span> ${ed ? `<button data-fill="${esc(p.pmid)}" data-title="${esc(p.title)}">PMID を入力欄に入れる</button>` : ""}</div></td><td>${esc(p.title)}<div class="small">${cite(p)}</div></td><td colspan="5"></td>
          <td class="small">二次で採用(${esc(p.by)})<br>AI下書き: ${prep.running ? "作成中(数分後に表示)" : "作成前"}</td></tr>`;
      // 時期で分ける(統括委員長の指摘 2026-12-07): 上の表は、時期③の対象(二次スクリーニングで採用の文献、委員が登録した論文)。スクリーニングの途中の文献(AI下書きを先に用意した文献)は、下の枠に分ける
      const stage3 = (p) => !p.prepared || (p.screen || {}).s2 === "採用"; const A = list.filter(stage3), B = list.filter((p) => !stage3(p));
      const THEAD = `<colgroup>${[15, 20, 10, 8, 12, 8, 9, 18].map((w) => `<col style="width:${w}%">`).join("")}</colgroup>
          <tr><th>PMID・操作</th><th>文献</th><th>研究デザイン</th><th>対象者数<br><span class="small">全体 / 介入群</span></th><th>介入</th><th>対照</th><th>評価時点</th><th>担当の記録</th></tr>`;
      const openB = (() => { try { return sessionStorage.getItem("papers-screening-open") === "1"; } catch (e) { return false; } })();
      m.innerHTML = `<h2>論文</h2><div class="row">CQ ${cqSelect(cqid, "cqSel")} ${manual("採用した論文の登録", 3)}</div>
        <p class="small">二次スクリーニングで採用した論文を、PMID と PDF で登録する。</p>
        <p class="small">一次の結果が採用・保留の文献と、追加・登録した文献は、数分後に、抄録から AI下書きが作られる。</p>
        ${busy ? `<p class="note need" id="prepNote">AI下書きを作成中${prep.running ? `(${esc(hm(prep.kicked_at) || hm(prep.at))} 開始)` : ""}。この画面は、30秒ごとに読み直す。</p>` : prep.status === "失敗" ? `<p class="note need">AI下書きの作成が止まった(${esc(hm(prep.at))}): ${esc(prep.error)}</p>` : ""}
        ${ed && todoN && !prep.running ? `<div class="row"><button id="prepBtn">AI下書きを作る(対象の文献 ${todoN}件)</button></div>` : ""}
        <p><a href="#screening?cq=${esc(cqid)}">スクリーニング</a>の記録: 一次の対象 ${n.s1_target}件、二次の対象 ${n.s2_target}件、二次で採用 ${n.s2_include}件(うち登録済み ${n.registered}件)。「論文」の登録 ${n.papers}件。AI 採用候補 ${n.ai_include}件(抄録から、研究特性と SR-5 の下書きを用意した文献 ${n.prepared}件)。</p>
        <p id="infoLine">文献 ${list.length}件(時期③の対象 ${A.length}件、スクリーニングの途中または除外 ${B.length}件)のうち、研究特性がある文献 ${list.length - noInfo}件、空の文献 ${noInfo}件${noInfo ? `(作成中 ${cnt("作成中")}、作成前 ${cnt("作成前")}、作成できず ${cnt("作成できず")}、抄録なし ${cnt("抄録なし")}、除外 ${cnt("除外")})` : ""}。</p>
        ${ed ? `<div class="card"><div class="row"><input id="pmid" placeholder="PMID" size="10"><input id="ptitle" placeholder="タイトル(任意)" size="40"><input type="file" id="pdf" accept="application/pdf"><button id="regBtn" class="primary">登録する</button></div></div>` : ""}
        <h3 style="margin-top:12px">時期③の対象: 二次スクリーニングで採用の文献と、登録した論文(${A.length + ad.unregistered.length}件)</h3>
        <div class="scroll"><table class="papers">${THEAD}
        ${A.map(rowHtml).join("")}${ad.unregistered.map(unregHtml).join("")}
        ${A.length + ad.unregistered.length ? "" : "<tr><td colspan=8 class='muted'>時期③の対象の文献は 0件です</td></tr>"}</table></div>
        ${B.length ? `<details id="screeningRows" ${openB ? "open" : ""}><summary>スクリーニングの途中または除外の文献(時期①②): ${B.length}件。AI下書きを、先に用意してあります</summary>
          <p class="small">二次スクリーニングで採用になった文献は、上の表に移ります。</p>
          <div class="scroll"><table class="papers">${THEAD}${B.map(rowHtml).join("")}</table></div></details>` : ""}`;
      $("#cqSel").addEventListener("change", () => go("papers", { cq: $("#cqSel").value }));
      $("#screeningRows")?.addEventListener("toggle", (e) => { try { sessionStorage.setItem("papers-screening-open", e.target.open ? "1" : "0"); } catch (e2) { /* 覚えられないときは、閉じた状態から始める */ } });
      $("#prepBtn")?.addEventListener("click", async () => { try { await api(`/papers/${cqid}/0/prepare`, "POST", {}); toast("AI下書きの作成を始めました(数分かかります)"); render(); } catch (e) { toast(e.message, true); } });
      if (busy) setTimeout(() => { if ($("#prepNote") && !m.querySelector("tr.edit") && !$("#pmid")?.value) render(); }, 30000);   // 作成中は、入力の途中でなければ、30秒後に読み直す
      m.querySelectorAll("button[data-fill]").forEach((b) => b.addEventListener("click", () => { $("#pmid").value = b.dataset.fill; $("#ptitle").value = b.dataset.title; $("#pdf").focus(); $("#pmid").scrollIntoView({ block: "center" }); }));   // 二次で採用した文献の PMID とタイトルを、登録の欄に入れる
      $("#regBtn")?.addEventListener("click", async () => {
        const pmid = $("#pmid").value.replace(/\D/g, ""); const f = $("#pdf").files[0];
        if (!pmid) return toast("PMID を入力してください", true);
        try {
          const r = await api(`/papers/${cqid}/${pmid}/upload-url`, "POST", { title: $("#ptitle").value });
          if (f) { const u = await fetch(r.url, { method: "PUT", headers: { "Content-Type": "application/pdf" }, body: f }); if (!u.ok) throw new Error("PDF の送信に失敗しました");
            const x = await api(`/papers/${cqid}/${pmid}/extract`, "POST", {}); toast(`登録し、本文を抽出しました(${x.pages}頁、Method ${x.sections.methods}・Result ${x.sections.results}段落)。AI下書きを、本文から作ります`); }
          else toast("登録しました。抄録から AI下書きを作ります(PDF は後で追加できます)");
          render();
        } catch (e) { toast(e.message, true); }
      });
      // 研究特性の編集: 行のすぐ下に、入力欄を開く。欄には、表に出ている内容(承認した内容、または下書き)が入っている。欄の下に、AI の候補(AI が返した語のまま)と、根拠にした原文の引用を示す。
      // AI は、候補と根拠を示すだけで、決めるのは委員(統括委員長の指示 2026-12-07)。研究デザインと化学療法の分類は、委員が選択肢から選ぶ(AI の語が選択肢でないときは、欄を空にして、候補として示す)
      const openEditor = (tr, p) => { m.querySelectorAll("tr.edit").forEach((x) => x.remove());
        const cur = has(p.chars_mine) ? p.chars_mine : has(p.chars_ai) ? p.chars_ai : has(p.chars) ? p.chars : {}; const src = p.chars_src || {}, cand = p.chars_cand || {};
        const q = (k) => { const s = src[k] || {}, t = []; if (cand[k]) t.push(`AI の候補: ${esc(k === "design" ? DESIGN[cand[k]] || cand[k] : cand[k])}`); if (s.quote && s.quote !== "記載なし") t.push(`原文: ${esc(s.quote)}`); return t.length ? `<div class="small">${t.join("<br>")}</div>` : ""; };
        const inp = (k, size) => `<label class="small fld">${CL[k]} <input data-c="${k}" value="${esc(cur[k] || "")}" size="${size}">${q(k)}</label>`;
        const e = document.createElement("tr"); e.className = "edit"; e.dataset.for = p.pmid;
        e.innerHTML = `<td colspan="8"><h3>研究特性 PMID ${esc(p.pmid)} <span class="small">${okLine(p.chars_ok_by, p.chars_state, c)}</span></h3>
          <p class="small">${has(p.chars_mine) ? "自分が承認した内容" : has(p.chars_ai) ? `${esc(view(p)[1] || "AI下書き")}。論文で確かめ、違う欄を直す` : `AI下書きなし(${esc(AIS[p.ai_state] || "作成前")})。論文を読んで、欄に入力する`}。研究デザインと化学療法の分類は、選択肢から選ぶ。</p>
          ${p.chars_state === "不一致" ? `<div class="note need">${diffs(p.chars_mine, p.chars_others, CL, c)}</div>` : ""}
          <div class="row"><label class="small fld">タイトル <input data-c="title" value="${esc(p.title)}" size="60"></label>
            <label class="small fld">研究デザイン ${selL(["RCT", "non_RCT", "meta_analysis", "other"], DESIGN, cur.design, 'data-c="design"')}${q("design")}</label>
            ${inp("cancer", 18)}<label class="small fld">化学療法の分類 ${sel(S.meta.chemo_classes, cur.chemo_class, 'data-c="chemo_class"', true)}${q("chemo_class")}</label>${inp("chemo_drugs", 26)}${inp("n_total", 6)}${inp("n_int", 6)}</div>
          <div class="row">${inp("intervention_detail", 44)}${inp("comparator_detail", 30)}${inp("followup", 24)}</div>
          <div class="row"><button data-save="draft" class="primary">下書きを修正する</button><button data-save="approve" class="approve">承認する</button>
            ${p.has_text ? '<button data-save="reextract">論文情報を抽出し直す</button>' : ""}<button data-save="close">閉じる</button></div>
          <p class="small">下書きを修正する: 直した内容を、表の下書きにする。承認する: この内容に同意する(担当の 2名の承認が一致すると、確定)。</p></td>`;
        tr.after(e); e.scrollIntoView({ behavior: "smooth", block: "center" });
        e.addEventListener("click", async (ev) => { const b = ev.target.closest("button[data-save]"); if (!b) return; const mode = b.dataset.save;
          if (mode === "close") return e.remove();
          try {
            if (mode === "reextract") { if (!confirm(`PMID ${p.pmid} の研究特性を、${p.has_pdf ? "PDF の本文" : "抄録"}から、AI で読み取り直します。${has(p.chars_draft?.chars) ? "直した下書きは、読み取り直した内容に置き換わります。" : ""}`)) return;
              await api(`/papers/${cqid}/${p.pmid}/reextract`, "POST", {}); toast("読み取り直しています(1分ほどで、表に出ます)"); return render(); }
            const chars = {}; let title = p.title; e.querySelectorAll("[data-c]").forEach((i) => { if (i.dataset.c === "title") title = i.value; else chars[i.dataset.c] = i.value; });
            const unset = ["design", "chemo_class"].filter((k) => !chars[k] && cand[k]);   // AI の候補があるのに、委員が選んでいない欄
            if (unset.length && !confirm(`${unset.map((k) => `${CL[k]}(AI の候補: ${cand[k]})`).join("、")} の欄が、空欄です。このまま記録しますか。`)) return;
            const r = await api(`/papers/${cqid}/${p.pmid}`, "PUT", { title, chars, mode });
            const msg = mode === "draft" ? "下書きを修正しました" : r.chars_state === "一致" ? "2名の承認が一致しました" : r.chars_state === "不一致" ? "相手の承認と内容が違います" : "承認しました";
            toast(msg); saved(`${msg}: PMID ${esc(p.pmid)}。表のこの文献の行と、${AUDIT_LINK}に残ります。`, ""); render();
          } catch (er) { toast(er.message, true); } }); };
      m.querySelectorAll("button[data-act]").forEach((b) => b.addEventListener("click", async () => {
        const tr = b.closest("tr"), pmid = tr.dataset.pmid, p = list.find((x) => x.pmid === pmid);
        try {
          if (b.dataset.act === "pdf") await openPdf(cqid, pmid);
          if (b.dataset.act === "extract") { const x = await api(`/papers/${cqid}/${pmid}/extract`, "POST", {}); toast(`本文を抽出しました(${x.pages}頁、${x.paragraphs}段落)`); render(); }
          if (b.dataset.act === "chars") openEditor(tr, p);
          if (b.dataset.act === "unreg") { if (!confirm(`PMID ${pmid} の「論文」への登録を取り消します。登録した PDF、PDF から取り出した本文、その本文から作った AI下書き、研究特性の承認を除きます。`)) return;
            const r = await api(`/papers/${cqid}/${pmid}`, "DELETE"); const msg = r.kept ? "登録を取り消しました(行は残り、抄録から下書きを作り直します)" : "登録を取り消しました";
            toast(msg); saved(`${msg}: PMID ${esc(pmid)}。${AUDIT_LINK}に残ります。`, ""); render(); }
        } catch (e) { toast(e.message, true); }
      }));
      if (q.edit) { const tr = m.querySelector(`tr[data-pmid="${CSS.escape(q.edit)}"]`), p = list.find((x) => x.pmid === q.edit); if (tr && p && ed) openEditor(tr, p); }
    },

    async f45(m) {
      const q = Q(); const cqid = q.cq || S.cqs[0]?.id; const c = S.cqs.find((x) => x.id === cqid);
      if (!q.pmid) return sr5Sheet(m, cqid, c, q.outcome || (c.outcomes || [])[0]);   // 論文を選ぶ前は、評価シート(全ての研究)
      const papers = await api("/papers/" + cqid); const pmid = q.pmid || papers[0]?.pmid; const outcome = q.outcome || (c.outcomes || [])[0];
      m.innerHTML = `<h2>SR-5 個別研究評価シート(介入研究)</h2><div class="row"><a class="tag" href="#f45?cq=${esc(cqid)}&outcome=${encodeURIComponent(outcome || "")}">評価シート(全ての研究)に戻る</a> CQ ${cqSelect(cqid, "cqSel")} 論文 <select id="pmSel">${papers.map((p) => `<option value="${esc(p.pmid)}" ${p.pmid === pmid ? "selected" : ""}>${esc(p.pmid)} ${esc((p.title || "").slice(0, 40))}</option>`).join("")}</select>
        アウトカム <select id="outSel">${(c.outcomes || []).map((o) => `<option ${o === outcome ? "selected" : ""}>${esc(o)}</option>`).join("")}</select> ${manual("個別研究の評価(SR-5)", 3)}</div><div id="f45body"></div>`;
      const nav = () => go("f45", { cq: $("#cqSel").value, pmid: $("#pmSel").value, outcome: $("#outSel").value });
      ["#cqSel", "#pmSel", "#outSel"].forEach((s) => $(s).addEventListener("change", nav));
      if (!pmid) return ($("#f45body").innerHTML = `<p class="muted">この CQ に登録された論文は 0件です。<a href="#papers?cq=${esc(cqid)}">論文</a>で登録してください。</p>`);
      if (!outcome) return ($("#f45body").innerHTML = '<p class="muted">アウトカムの登録は 0件です。統括委員長に連絡してください。</p>');
      const d = await api(`/f45/${cqid}/${pmid}/${encodeURIComponent(outcome)}`);
      let text = null; try { text = await api(`/papers/${cqid}/${pmid}/text`); } catch {}
      const fromAbs = String(text?.source || "").startsWith("抄録");   // 先に用意した文献(AI 採用候補)は、PDF の登録の前は、抄録が本文
      const mine = d.mine || { items: {} }; const ai = d.ai; const fin = d.final; const ed = (own(c) || isLead()) && !(mine.submitted && !isLead());
      const K = S.meta.item_keys, JA = S.meta.item_ja;
      const vsel2 = (k, cur, attrs) => (k === "blinding_participants" || k === "blinding_assessors") ? sel([0, -1], cur === null || cur === undefined ? "" : cur, attrs, true) : vsel(cur, attrs);   // 盲検化の 2項目は、0 と -1 の 2段階(評価シートの画面と同じ選択肢)
      const cell = (rec, k, editable, prefix) => { const it = (rec?.items || {})[k] || {}; return editable
        ? `${vsel2(k, it.v, `data-k="${k}" data-f="v"`)}<br><input data-k="${k}" data-f="evidence" value="${esc((it.evidence || []).join(","))}" placeholder="段落ID" size="12"><br><input data-k="${k}" data-f="quote" value="${esc(it.quote || "")}" placeholder="引用 / 記載なし" size="22">`
        : `<b>${it.v === null || it.v === undefined ? "—" : it.v}</b> <span class="small">${(it.evidence || []).map((e) => `<a href="#" data-para="${esc(e)}" data-q="${esc(it.quote || "")}" data-item="${esc(JA[K.indexOf(k)] || "")}">${esc(e)}</a>`).join(" ")}</span><div class="small">${esc(it.quote || "")}</div>`; };
      const mineCell = (k) => {
        if (!ai?.items || !ed) return cell(mine, k, ed);   // 下書きがない、または編集できない: 従来の表示
        const a = ai.items[k] || {}, it = (mine.items || {})[k] || {}, has = it.v !== null && it.v !== undefined, cur = has ? it.v : a.v, same = cur === a.v;
        return `${vsel2(k, cur, `data-k="${k}" data-f="v" data-draft="${a.v === null || a.v === undefined ? "" : a.v}"`)}<input type="hidden" data-k="${k}" data-f="evidence" value="${esc((has ? it.evidence || [] : a.evidence || []).join(","))}"><span class="chg ${same ? "hidden" : ""}"><br><input data-k="${k}" data-f="quote" value="${esc(has && !same ? it.quote || "" : "")}" placeholder="修正の理由" size="22"></span>`;
      };
      const dv = (...xs) => { const x = xs.find((v) => v !== null && v !== undefined && v !== "" && v !== "null"); return x === undefined ? "" : x; };
      const nz = (v) => (v === null || v === undefined || v === "" ? "—" : esc(v));
      const hl = new Set(); (ai?.numbers?.evidence || []).forEach((e) => hl.add(e)); [mine, ai, fin, ...Object.values(d.others || {})].forEach((r) => Object.values(r?.items || {}).forEach((it) => (it.evidence || []).forEach((e) => hl.add(e))));
      const otherCols = Object.entries(d.others || {});
      $("#f45body").innerHTML = `<div class="split">
        <div class="card" id="paraBox"><h3>本文の該当箇所 ${d.paper?.s3_key ? '<button id="pdfBtn">PDF</button>' : ""}</h3>${fromAbs ? `<p class="note">下の本文は、抄録(PubMed)です。AI下書きは、抄録から作っています。<a href="#papers?cq=${esc(cqid)}">論文</a>で PDF を登録すると、本文から作り直します。</p>` : ""}${text ? paraPanel(text, [...hl]) : `<p class="muted">本文は、PDF の登録の後に表示されます。<a href="#papers?cq=${esc(cqid)}">論文</a>で PDF を登録してください。</p>`}</div>
        <div class="card"><h3>判定(0 / -1 / -2) ${mine.submitted ? tag("提出済み", "ok") : ""} ${fin ? tag("確定", "ok") : d.reconcile_open ? tag("照合中", "run") : ""}</h3>
          <ol class="steps">${ai?.items
            ? `<li>AI下書きを確認する(段落 ID を押すと、本文の該当箇所に移る)</li><li>判定が異なる項目だけ修正し、理由を書く</li><li>「承認する」を押す。2名の内容が一致すると、確定する</li>`
            : `<li>${ai?.status === "作成中" ? "AI下書きを作成中(再読み込みで表示)" : "「AI下書きを作る」を押す、または自分で判定する"}</li><li>「承認する」を押す。2名の内容が一致すると、確定する</li>`}
            ${d.reconcile_open ? "<li>2名の内容が違う。照合し、「照合の結果を確定する」を押す</li>" : ""}</ol>
          <p class="note">${fin ? `確定済み(${esc(fin.fixed_by || "")})` : d.reconcile_open ? "2名が提出済み" : `提出済み: ${d.submitted.length}名(${esc(d.submitted.join("・")) || "なし"})。相手の判定は、2名の提出後に表示される`}。盲検化の 2項目は、0 と -1 の 2段階。</p>
          <div class="row">${ed && text && !ai?.items ? `<button id="draftBtn">AI下書きを作る</button>` : ""}  ${ai && ai.status !== "下書き" ? `<span class="small">AI下書き: ${esc(ai.status || "")} ${ai.error ? esc(ai.error) : ""}</span>` : ""}</div>
          <div class="scroll"><table class="f45"><tr><th>項目</th>${ai?.items ? "<th>AI下書き</th>" : ""}<th>自分(${esc(S.me.name || "—")})</th>${otherCols.map(([n]) => `<th>${esc(n)}</th>`).join("")}${d.reconcile_open || fin || isLead() ? "<th>確定</th>" : ""}</tr>
            ${K.map((k, i) => `<tr><td>${esc(JA[i])}</td>${ai?.items ? `<td>${cell(ai, k, false)}</td>` : ""}<td data-col="mine">${mineCell(k)}</td>${otherCols.map(([, r]) => `<td>${cell(r, k, false)}</td>`).join("")}
              ${d.reconcile_open || fin || isLead() ? `<td data-col="final">${cell(fin || mine, k, (d.reconcile_open && d.submitted_me) || isLead())}</td>` : ""}</tr>`).join("")}</table></div>
          ${ai?.items ? `<p class="note">AI下書き: 測定尺度 <b>${esc(ai.study?.instrument || "記載なし")}</b>。対照群 ${nz(ai.counts?.ctrl_num)} / ${nz(ai.counts?.ctrl_den)}、介入群 ${nz(ai.counts?.int_num)} / ${nz(ai.counts?.int_den)}。効果 ${ai.effect?.measure && ai.effect.measure !== "null" ? `${esc(ai.effect.measure)} ${nz(ai.effect.value)} [${nz(ai.effect.ci_low)}, ${nz(ai.effect.ci_high)}]${ai.effect.ci_level ? `(${esc(ai.effect.ci_level)}%信頼区間)` : ""}` : "記載なし"}。
            根拠 ${(ai.numbers?.evidence || []).map((e) => `<a href="#" data-para="${esc(e)}" data-q="${esc(ai.numbers?.quote || "")}" data-item="測定尺度・人数・効果">${esc(e)}</a>`).join(" ") || "なし"} ${esc(ai.numbers?.quote || "")}</p>` : ""}
          <div class="row"><label class="small">測定尺度 <input id="instrument" value="${esc(mine.instrument || ai?.study?.instrument || "")}" size="24"></label>
            <label class="small">対照群 分子/分母 <input id="cnum" value="${esc(dv(mine.counts?.ctrl_num, ai?.counts?.ctrl_num))}" size="4">/<input id="cden" value="${esc(dv(mine.counts?.ctrl_den, ai?.counts?.ctrl_den))}" size="4"></label>
            <label class="small">介入群 分子/分母 <input id="inum" value="${esc(dv(mine.counts?.int_num, ai?.counts?.int_num))}" size="4">/<input id="iden" value="${esc(dv(mine.counts?.int_den, ai?.counts?.int_den))}" size="4"></label>
            <label class="small">効果指標 ${sel(["RR", "OR", "HR", "MD", "SMD"], dv(mine.effect?.measure, ai?.effect?.measure), 'id="emeas"', true)} <input id="eval" value="${esc(dv(mine.effect?.value, ai?.effect?.value))}" size="6"> 信頼区間 [<input id="elo" value="${esc(dv(mine.effect?.ci_low, ai?.effect?.ci_low))}" size="6">, <input id="ehi" value="${esc(dv(mine.effect?.ci_high, ai?.effect?.ci_high))}" size="6">] 水準 <input id="elev" value="${esc(dv(mine.effect?.ci_level, ai?.effect?.ci_level))}" size="3">%</label></div>
          <div class="row"><label class="small">備考 <input id="note45" value="${esc(mine.note || "")}" size="60"></label></div>
          <div class="row">${ed ? `<button id="save45">一時保存</button> <button id="submit45" class="approve">承認する</button>` : ""} ${(d.reconcile_open && d.submitted_me) || isLead() ? `<button id="final45" class="approve">照合の結果を確定する</button>` : ""}</div>
          ${ai?.paragraphs_used ? `<p class="small">AI下書きの根拠: ${ai.paragraphs_used.length}段落(${ai.basis === "抄録" ? "抄録" : "Method・Result"})。モデル ${esc(ai.model)}</p>` : ""}</div></div>`;
      if (text) wireParas($("#paraBox"));
      $("#pdfBtn")?.addEventListener("click", async () => { try { await openPdf(cqid, pmid); } catch (e) { toast(e.message, true); } });
      // 段落 ID を押すと、本文の該当の段落に移り、色を付ける。引用の文が段落の中にあれば、その文に印を付ける。押すたびに、色を付け直す
      const plain = (el) => { const d = el.querySelector(":scope > div"); if (d && d.querySelector("mark")) d.textContent = d.textContent; el.querySelector(".here")?.remove(); el.classList.remove("flash"); };
      const markQuote = (el, q) => { const d = el.querySelector(":scope > div"); const t = d ? d.textContent : ""; q = String(q || "").replace(/\s+/g, " ").trim(); if (!d || !q || q === "記載なし") return;
        const low = t.toLowerCase(); let i = -1, n = 0; for (const len of [q.length, 60, 30]) { const part = q.slice(0, len).toLowerCase(); if (part.length >= 12 || len === q.length) { i = low.indexOf(part); n = part.length; if (i >= 0) break; } }
        if (i >= 0) d.innerHTML = esc(t.slice(0, i)) + "<mark>" + esc(t.slice(i, i + n)) + "</mark>" + esc(t.slice(i + n)); };
      m.querySelectorAll("a[data-para]").forEach((a) => a.addEventListener("click", (ev) => { ev.preventDefault(); const el = [...m.querySelectorAll(".para")].find((x) => x.dataset.id === a.dataset.para);
        if (!el) return toast(`段落 ${a.dataset.para} は、表示している本文の外にあります`, true);
        m.querySelectorAll(".para.flash").forEach(plain); el.style.display = ""; markQuote(el, a.dataset.q);
        if (a.dataset.item) el.querySelector(".pid").insertAdjacentHTML("afterend", ` <span class="tag run here">「${esc(a.dataset.item)}」の根拠</span>`);
        void el.offsetWidth; el.classList.add("flash"); el.scrollIntoView({ behavior: "smooth", block: "center" }); }));
      const toggleChg = (sel_) => { const td = sel_.closest("td"), chg = td && td.querySelector(".chg"); if (chg) chg.classList.toggle("hidden", sel_.value === sel_.dataset.draft); };
      m.querySelectorAll('td[data-col="mine"] select[data-draft]').forEach((x) => x.addEventListener("change", () => toggleChg(x)));
      const collect = (col) => { const items = {}; K.forEach((k) => { const g = (f) => m.querySelector(`td[data-col="${col}"] [data-k="${k}"][data-f="${f}"]`); const v = g("v")?.value === "" ? null : Number(g("v")?.value), dr = col === "mine" && ai?.items ? ai.items[k] : null, sameAsDraft = dr && v !== null && v === dr.v;
          items[k] = { v, evidence: (g("evidence")?.value || "").split(/[,\s]+/).filter(Boolean), quote: g("quote")?.value || (sameAsDraft ? dr.quote || "" : "") }; });   // 下書きのまま確認した項目は、下書きの根拠・引用を記録する
        return { items, instrument: $("#instrument").value, counts: { ctrl_num: $("#cnum").value, ctrl_den: $("#cden").value, int_num: $("#inum").value, int_den: $("#iden").value }, effect: { measure: $("#emeas").value, value: $("#eval").value, ci_low: $("#elo").value, ci_high: $("#ehi").value, ci_level: $("#elev").value }, note: $("#note45").value }; };
      const path = `/f45/${cqid}/${pmid}/${encodeURIComponent(outcome)}`;
      $("#save45")?.addEventListener("click", async () => { try { await api(path, "PUT", { ...collect("mine"), submitted: false }); toast("保存しました"); render(); } catch (e) { toast(e.message, true); } });
      $("#submit45")?.addEventListener("click", async () => { const b = collect("mine"); if (K.some((k) => b.items[k].v === null)) return toast("空欄の項目があります。全ての項目を選んでください。評価の対象外の項目は -1 とし、備考に理由を書いてください", true);
        try { const r = await api(path, "PUT", { ...b, submitted: true }); toast(r.final ? "2名の承認が一致し、確定しました" : r.reconcile ? `承認しました。2名の内容が違う欄が ${r.diff}件あります。2名のホームの「お知らせ」に、協議の依頼を出しました(統括委員長が、メールでも知らせます)` : "承認しました"); render(); } catch (e) { toast(e.message, true); } });
      $("#final45")?.addEventListener("click", async () => { try { await api(path + "/final", "PUT", collect("final")); toast("確定しました"); render(); } catch (e) { toast(e.message, true); } });
      $("#draftBtn")?.addEventListener("click", async () => { try { await api(path + "/draft", "POST", {}); toast("AI下書きを作成中です(再読み込みで表示)"); setTimeout(render, 60000); } catch (e) { toast(e.message, true); } });
    },

    async sr8(m) {
      const q = Q(); const cqid = q.cq || S.cqs[0]?.id; const c = S.cqs.find((x) => x.id === cqid); const d = await api("/sr8/" + cqid); const ed = own(c) || isLead();
      const K = S.meta.item_keys, JA = S.meta.item_ja, NB = K.indexOf("bias_summary") + 1;   // SR-5 の項目(バイアスリスク NB 項目、非直接性)
      const short = (ja) => ja.replace(/^(バイアスリスク|非直接性) /, "");   // 項目名(上の段の見出しと重なる語を省く)
      const W1 = [8, 9, 6, 7, ...K.map(() => 70 / K.length)];   // 各研究の表の列の幅(%)
      const pct = (n, d) => { const a = parseFloat(n), b = parseFloat(d); return isFinite(a) && isFinite(b) && b > 0 ? (Math.round(1000 * a / b) / 10).toFixed(1) : ""; };
      const inp = (k, v, ph = "") => `<input data-k="${k}" value="${esc(v ?? "")}" ${ph ? `placeholder="${esc(ph)}"` : ""} ${ed ? "" : "readonly"}>`;
      m.innerHTML = `<h2>SR-8 エビデンス総体評価シート</h2><div class="row">CQ ${cqSelect(cqid, "cqSel")} ${impLink(cqid)}</div>
        <div class="row">${manual("エビデンス総体の評価(SR-8)", 4)}</div>
        ${d.outcomes.map((o) => { const ai = o.ai && o.ai.status === "下書き" ? o.ai : null, mt = o.meta || {}, mf = mt.ok ? mt.fields : {}, r = ed ? (o.mine || o.tmp || { ...mf, ...(ai || o.sr8 || {}) }) : (o.sr8 || {}); /* 担当の委員には、自分の承認(なければ AI下書き)。それ以外には、2名の承認が一致した内容 */ const SL = { rob: "バイアスリスク", inconsistency: "非一貫性", imprecision: "不精確性", indirectness: "非直接性", publication_bias: "その他", upgrade: "上昇要因", certainty: "確実性", eff_val: "統合値", eff_ci: "95%信頼区間", abs_val: "絶対効果" };
          const studies = Object.entries(o.by_chemo_class);
          return `<div class="card" style="margin-bottom:12px" data-o="${esc(o.outcome)}"><h3>${esc(o.outcome)} <span class="small">確定した SR-5: ${o.n_studies} 研究${o.n_drafts ? `、SR-5 の AI下書き(委員の確定前): ${o.n_drafts} 研究` : ""}。${okLine(o.approved_by, o.state, c)}</span></h3>
          <p class="small">${o.mine ? "自分が承認した内容" : o.tmp ? `自分が一時保存した内容(${esc(String(o.tmp.at || "").slice(0, 16).replace("T", " "))})。確かめて承認する` : ai ? `AI下書き(${ai.drafts ? `SR-5 の AI下書き ${esc(ai.drafts)} 研究${ai.finals ? `と、確定した SR-5 ${esc(ai.finals)} 研究` : ""}から。委員の確定前` : "確定した SR-5 から"})。確かめ、違う欄を直して承認する` : o.ai?.status === "作成中" ? "AI下書きを作成中(再読み込みで表示)" : o.ai?.status === "失敗" ? "AI下書きに失敗: " + esc(o.ai.error || "") : "AI下書きなし"}${ed && !ai && (o.n_studies || o.n_drafts) && o.ai?.status !== "作成中" ? ' <button data-act="draft">AI下書きを作る</button>' : ""}</p>
          ${ai && !o.mine ? `<details><summary>AI下書きの理由</summary>${Object.entries(ai.reasons || {}).filter(([, v]) => v).map(([k, v]) => `<div class="small"><b>${esc(SL[k] || k)}</b> ${esc(v)}</div>`).join("")}</details>` : ""}
          ${o.state === "不一致" ? `<div class="note need">${diffs(o.mine, o.others, SL, c)}</div>` : ""}
          <h4>各研究の評価(SR-5) <a class="tag" href="#f45?cq=${esc(cqid)}&outcome=${encodeURIComponent(o.outcome)}">SR-5 の評価シートで修正・承認する</a></h4>
          <table class="sheet"><colgroup>${W1.map((w) => `<col style="width:${w}%">`).join("")}</colgroup><tr><th rowspan="2">化学療法の分類</th><th rowspan="2">研究(PMID)</th><th rowspan="2">研究デザイン</th><th rowspan="2">状態</th><th colspan="${NB}">バイアスリスク</th><th colspan="${K.length - NB}">非直接性</th></tr>
            <tr>${JA.map((ja) => `<th>${esc(short(ja))}</th>`).join("")}</tr>
            ${studies.map(([cls, rows]) => rows.map((x, i) => `<tr>${i ? "" : `<td rowspan="${rows.length}">${esc(cls)}</td>`}<td><a href="#f45?cq=${esc(cqid)}&pmid=${esc(x.pmid)}">${esc(x.pmid)}</a></td><td>${esc(DESIGN[x.design] || x.design || "")}</td><td>${esc(x.state || "")}</td>${K.map((k) => `<td class="c">${esc((x.items || {})[k] ?? "")}</td>`).join("")}</tr>`).join("")).join("") || `<tr><td colspan="${K.length + 4}" class="muted">SR-5 の記録は 0件です</td></tr>`}</table>
          ${studies.length ? `<table class="sheet" style="margin-top:6px"><colgroup>${[16, 9, 9, 8, 9, 9, 8, 9, 9, 14].map((w) => `<col style="width:${w}%">`).join("")}</colgroup><tr><th rowspan="2">研究(PMID)</th><th colspan="3">対照群</th><th colspan="3">介入群</th><th colspan="3">効果指標</th></tr>
            <tr><th>分母</th><th>分子</th><th>(%)</th><th>分母</th><th>分子</th><th>(%)</th><th>種類</th><th>値</th><th>信頼区間</th></tr>
            ${studies.map(([, rows]) => rows.map((x) => { const n = x.counts || {}, e = x.effect || {};
              return `<tr><td>${esc(x.pmid)}</td><td class="num">${esc(n.ctrl_den ?? "")}</td><td class="num">${esc(n.ctrl_num ?? "")}</td><td class="num">${pct(n.ctrl_num, n.ctrl_den)}</td><td class="num">${esc(n.int_den ?? "")}</td><td class="num">${esc(n.int_num ?? "")}</td><td class="num">${pct(n.int_num, n.int_den)}</td>
                <td>${esc(e.measure || "")}</td><td class="num">${esc(e.value ?? "")}</td><td>${e.ci_low != null && e.ci_low !== "" ? `${esc(e.ci_low)}〜${esc(e.ci_high ?? "")}${e.ci_level ? `(${esc(e.ci_level)}%)` : ""}` : ""}</td></tr>`; }).join("")).join("")}</table>` : ""}
          <h4>エビデンス総体(SR-8)</h4>
          <table class="sheet"><colgroup>${[6, 7.5, 5.3, 5.3, 5.3, 5.3, 5.3, 5.3, 5, 5, 4.3, 5, 5, 4.3, 4.2, 5.3, 8.6, 8].map((w) => `<col style="width:${w}%">`).join("")}</colgroup><tr><th rowspan="2">アウトカム</th><th rowspan="2">研究デザイン／研究数</th>${["rob", "inconsistency", "imprecision", "indirectness", "publication_bias"].map((k, i) => `<th rowspan="2">${esc(S.meta.sr8_ja[i])}</th>`).join("")}<th rowspan="2">上昇要因</th>
              <th colspan="3">対照群</th><th colspan="3">介入群</th><th colspan="3">効果指標</th><th rowspan="2">エビデンスの確実性</th></tr>
            <tr><th>分母</th><th>分子</th><th>(%)</th><th>分母</th><th>分子</th><th>(%)</th><th>種類</th><th>統合値</th><th>95%信頼区間</th></tr>
            <tr><td>${esc(o.outcome)}</td><td>${inp("design_n", r.design_n ?? o.design_n)}</td>${["rob", "inconsistency", "imprecision", "indirectness", "publication_bias"].map((k) => `<td class="c">${ed ? vsel(r[k], `data-k="${k}"`) : `<b>${esc(r[k] ?? "—")}</b>`}</td>`).join("")}
              <td class="c">${ed ? selL([0, 1, 2], { 1: "+1", 2: "+2" }, r.upgrade ?? "", 'data-k="upgrade"') : `<b>${esc(r.upgrade ?? "—")}</b>`}</td>
              <td>${inp("ctrl_den", r.ctrl_den)}</td><td>${inp("ctrl_num", r.ctrl_num)}</td><td class="num" data-pct="ctrl">${pct(r.ctrl_num, r.ctrl_den)}</td><td>${inp("int_den", r.int_den)}</td><td>${inp("int_num", r.int_num)}</td><td class="num" data-pct="int">${pct(r.int_num, r.int_den)}</td>
              <td>${inp("eff_type", r.eff_type, "RR")}</td><td>${inp("eff_val", r.eff_val)}</td><td>${inp("eff_ci", r.eff_ci)}</td>
              <td>${ed ? sel(S.meta.cert, r.certainty, 'data-k="certainty"', true) : `<b>${esc(r.certainty || "—")}</b>`}</td></tr></table>
          <table class="sheet" style="margin-top:6px"><colgroup>${[12, 16, 27, 27, 18].map((w) => `<col style="width:${w}%">`).join("")}</colgroup><tr><th>絶対効果</th><th>絶対効果の95%信頼区間</th><th>化学療法の分類ごとの結論</th><th>効果の要約</th><th>備考</th></tr>
            <tr><td>${inp("abs_val", r.abs_val)}</td><td>${inp("abs_ci", r.abs_ci)}</td><td>${inp("strata", r.strata)}</td><td>${inp("effect_summary", r.effect_summary)}</td><td>${inp("note", r.note)}</td></tr></table>
          <div class="note" data-meta><b>定量的統合の自動計算</b>(下書き。担当の委員が、確かめ、直し、消せる): ${mt.ok ? `${esc(mf.eff_type)} ${esc(mf.eff_val)}(95%信頼区間 ${esc(mf.eff_ci)})、絶対効果 ${esc(mf.abs_val)}(${esc(mf.abs_ci)})。${esc(mt.label)}。対照群 ${esc(mf.ctrl_num)}/${esc(mf.ctrl_den)}、介入群 ${esc(mf.int_num)}/${esc(mf.int_den)}` : esc(mt.reason || "")}
            ${(mt.by_class || []).length ? `<br>化学療法の分類ごと: ${mt.by_class.map((x) => `${esc(x.class)} ${x.ok ? `${esc(x.fields.eff_type)} ${esc(x.fields.eff_val)}(${esc(x.fields.eff_ci)})、${esc(x.label)}` : esc(x.reason || "")}`).join(" / ")}` : ""}
            <br><span class="small">方法: ${esc(mt.method || "")}。SR-5 の分母・分子から計算する。(%)は、分子 ÷ 分母。</span></div>
          ${ed ? `<div class="row">${mt.ok ? `<button data-meta-fill='${esc(JSON.stringify(mf))}'>自動計算の値を入力欄に入れる</button>` : ""}<button data-act="tmp">一時保存</button><button data-act="save" class="approve">承認する</button></div>` : ""}</div>`; }).join("") || '<p class="muted">アウトカムの登録は 0件です。</p>'}`;
      const fill = (card) => ["ctrl", "int"].forEach((g) => { card.querySelector(`[data-pct="${g}"]`).textContent = pct(card.querySelector(`[data-k="${g}_num"]`).value, card.querySelector(`[data-k="${g}_den"]`).value); });   // (%)を、入力に合わせて表示し直す
      m.querySelectorAll(".card[data-o]").forEach((card) => card.addEventListener("input", () => fill(card)));
      $("#cqSel").addEventListener("change", () => go("sr8", { cq: $("#cqSel").value }));
      m.querySelectorAll("button[data-meta-fill]").forEach((b) => b.addEventListener("click", () => { const s = JSON.parse(b.dataset.metaFill), c = b.closest(".card"); Object.entries(s).forEach(([k, v]) => { c.querySelector(`[data-k="${k}"]`).value = v; }); fill(c); toast("自動計算の値を入力欄に入れました。確かめて、一時保存または承認してください"); }));
      m.querySelectorAll("button[data-act=draft]").forEach((b) => b.addEventListener("click", async () => { try { await api(`/sr8/${cqid}/${encodeURIComponent(b.closest(".card").dataset.o)}/draft`, "POST", {}); toast("AI下書きを作成中です(再読み込みで表示)"); setTimeout(render, 60000); render(); } catch (e) { toast(e.message, true); } }));
      m.querySelectorAll("button[data-act=save], button[data-act=tmp]").forEach((b) => b.addEventListener("click", async () => { const d2 = b.closest(".card"); const body = {}, tmp = b.dataset.act === "tmp"; d2.querySelectorAll("[data-k]").forEach((i) => (body[i.dataset.k] = i.value));
        try { const r2 = await api(`/sr8/${cqid}/${encodeURIComponent(d2.dataset.o)}`, "PUT", { ...body, ...(tmp ? { draft: true } : {}) }); toast(tmp ? "一時保存しました" : (r2.agreed_by || []).length ? "2名の承認が一致しました" : "承認しました");
          if (tmp) saved(`SR-8 を一時保存しました: ${esc(d2.dataset.o)}。この画面の入力欄と、${AUDIT_LINK}に残ります。承認は、「承認する」で行います。`); render(); } catch (e) { toast(e.message, true); } }));
    },

    async etd(m) {
      const q = Q(); const cqid = q.cq || S.cqs[0]?.id; const d = await api("/etd/" + cqid); const e = d.etd; const g = d.gl2023; const st = e.status || "下書き", frq = S.cqs.find((c) => c.id === cqid)?.kind === "FRQ"; const ed = (isGroup() || own({ id: cqid })) && (st !== "確定" || can("統括委員会")); let rev = e.rev || 0; const hist = d.history || [];   // 確定した記録を変えるのは、統括委員会
      const cons = S.meta.etd_considerations;
      const at = (s) => esc(String(s || "").slice(0, 16).replace("T", " ")), cqNow = S.cqs.find((c) => c.id === cqid);
      const version = (v, head) => `<div class="card" style="margin-top:10px"><h3>${head}</h3><p><b>推奨文案</b> ${esc(v.rec_draft || "")}</p><p>推奨の強さ ${esc(v.strength || "—")} / エビデンスの確実性 ${esc(v.certainty || "—")} / 状態 ${esc(v.status || "下書き")}</p><p><b>適用範囲・2023年版からの変更点</b> ${esc(v.scope_note || "")}</p>
        ${cons.map(([k, ja]) => `<p><b>${esc(ja)}</b> ${esc(v.considerations?.[k]?.text || "")} <span class="small">${(v.considerations?.[k]?.evidence || []).map((x) => "PMID " + esc(x)).join("、")}</span></p>`).join("")}<p><b>解説</b></p>${String(v.narrative || "").split(/\n{2,}/).filter((x) => x.trim()).map((x) => `<p>${esc(x).replace(/\n/g, "<br>")}</p>`).join("")}</div>`;   // 記入できる委員: その項目の担当(企画書「2.執筆担当」)、作成グループ、SR委員長、統括委員会
      m.innerHTML = `<h2>EtD・推奨</h2><div class="row">CQ ${cqSelect(cqid, "cqSel")} ${tag(e.status)} ${impLink(cqid)}</div>
        <ol class="steps"><li>2023年版の記述と、<a href="#sr8?cq=${esc(cqid)}">SR-8</a> の確実性を確認する</li><li>項目の担当の委員が、共同で「2028年版(案)」に記入し、「提出」を押す。CQ は、投票可能になる。提出の後も、修正を保存できる</li>
          <li>統括委員会が、全ての CQ の提出を確認して、<a href="#vote">推奨の投票</a>を開始する</li><li>統括委員会が確定する</li></ol><div class="row">${manual("手順", 5)} <a class="tag" href="#view?u=cq/${esc(cqid)}">Update 版(Word)</a></div>
        <div class="split">
          <div class="card"><h3>2023年版</h3>${g ? `<p><b>推奨文</b> ${esc(g.rec)}</p><p>推奨の強さ ${esc(g.strength)} / エビデンスの確実性 ${esc(g.certainty)} ${g.votes ? `/ 投票 ${g.votes.denominator}名(強さ 1〜5 の順: ${(g.votes.counts || []).join("・")}。除外: COI ${g.votes.coi}、SR担当 ${g.votes.sr})` : ""}</p>
            <div class="paras">${(g.paragraphs || []).map((p) => `<div class="para"><div>${sup(p.text)}</div></div>`).join("")}</div>` : '<p class="muted">2023年版の記述は、登録 0件です。</p>'}
            <h3 style="margin-top:12px">SR-8 の確実性</h3><ul class="plain">${Object.entries(d.sr8).map(([o, r]) => `<li>${esc(o)}: <b>${esc(r.certainty || "—")}</b> ${esc(r.strata || "")}</li>`).join("") || "<li class='muted'>記入 0件</li>"}</ul></div>
          <div class="card"><h3>2028年版(案)</h3>
            <p class="small" id="etdJoint">この項目の原稿は、担当の委員(${esc(tanto(cqNow) || "—")})が、共同で書く。原稿は 1つで、保存するたびに、版が 1つ進む。<br>
              <span id="etdLast">${e.rev ? `最後の保存: <b>${esc(e.saved_name || "")}</b> ${at(e.saved_at)}(第${esc(e.rev)}版)${e.saved_via ? `　代行: ${esc(e.saved_via)}` : ""}` : "保存した版: 0件"}</span></p>
            ${hist.length ? `<details id="etdHist"><summary>保存の記録 ${hist.length}件</summary><table><tr><th>版</th><th>保存した委員</th><th>日時</th><th>変更した欄</th><th></th></tr>
              ${hist.map((h) => `<tr><td class="nw">第${esc(h.rev)}版</td><td class="nw">${esc(h.name || "")}${h.via ? `<br><span class="small">代行: ${esc(h.via)}</span>` : ""}</td><td class="nw small">${at(h.at)}</td><td class="small">${esc((h.changed || []).join("・"))}</td><td><button data-rev="${esc(h.rev)}">この版を表示</button></td></tr>`).join("")}</table></details>` : ""}
            <div id="etdOther"></div>
            <label class="small">推奨文案(がん種・レジメンを明記)<br><textarea id="rec" rows="3" cols="60" ${ed ? "" : "readonly"}>${esc(e.rec_draft || "")}</textarea></label>
            <div class="row"><label class="small">推奨の強さ ${ed ? sel(S.meta.strength, e.strength, 'id="strength"', true) : `<b>${esc(e.strength || "—")}</b>`}</label><label class="small">エビデンスの確実性 ${ed ? sel(S.meta.cert, e.certainty, 'id="cert"', true) : `<b>${esc(e.certainty || "—")}</b>`}</label></div>
            <label class="small">適用範囲・2023年版からの変更点 <input id="scope" value="${esc(e.scope_note || "")}" size="60" ${ed ? "" : "readonly"}></label>
            <table class="form" style="margin-top:8px"><tr><th>考慮事項</th><th>内容</th><th>根拠(PMID)</th></tr>
              ${cons.map(([k, ja]) => `<tr><td>${esc(ja)}</td><td><textarea data-ck="${k}" data-f="text" rows="3" cols="40" ${ed ? "" : "readonly"}>${esc(e.considerations?.[k]?.text || "")}</textarea></td><td><input data-ck="${k}" data-f="evidence" value="${esc((e.considerations?.[k]?.evidence || []).join(","))}" size="18" ${ed ? "" : "readonly"}></td></tr>`).join("")}</table>
            <h3 style="margin-top:12px">投票</h3>
            <p>${e.vote?.round ? `第${e.vote.round}回(${esc(e.vote.date)}): ${(e.vote.counts || []).map((n, i) => `${i + 1}: ${n}票`).join("、")}、棄権 ${e.vote.abstain ?? 0}。参加した委員(1〜5 に投票) ${e.vote.participants ?? e.vote.denominator} / ${e.vote.eligible ?? "—"}名。最多の選択肢 ${e.vote.agreement ?? "—"}%(棄権を除く)` : "投票の記録は、投票の終了の後に入ります"}<br><a href="#vote">推奨の投票を開く</a></p>
            <label class="small">解説(引用文献を、番号と PMID で示す)<br><textarea id="narr" rows="14" cols="60" ${ed ? "" : "readonly"}>${esc(e.narrative || "")}</textarea></label>
            <div id="etdConflictBox"></div>
            <div class="row"><span id="etdState">状態 ${tag(st)}${st === "提出済み" && !frq ? " 投票可能" : ""}</span> ${ed ? `${st === "下書き" ? '<button id="etdSave">下書き保存</button> <button id="etdSubmit" class="primary">提出</button>' : '<button id="etdSave" class="primary">修正を保存</button>'}
              ${can("統括委員会") && st !== "確定" ? '<button id="etdFix" class="approve">確定する(統括委員会)</button>' : ""} ${can("統括委員会") && st !== "下書き" ? '<button id="etdBack">下書きに戻す(統括委員会)</button>' : ""} <button id="etdDraft">AI下書きを作る</button>` : ""} <button id="exportBtn">Minds書類(xlsx)を出力</button> <button id="formsBtn">Minds の様式(公式テンプレートの書式)を出力</button></div><div id="formsBox"></div>
            ${e.ai_draft ? `<div class="card" style="margin-top:10px"><h3>AI下書き <span class="small">${esc(e.ai_draft.status || "")} ${esc((e.ai_draft.at || "").slice(0, 16).replace("T", " "))} ${e.ai_draft.error ? esc(e.ai_draft.error) : ""}</span></h3>
              ${e.ai_draft.rec_draft ? `<p><b>推奨文案</b> ${esc(e.ai_draft.rec_draft)}</p>${cons.map(([k, ja]) => `<p><b>${esc(ja)}</b> ${esc(e.ai_draft.considerations?.[k]?.text || "")} <span class="small">${(e.ai_draft.considerations?.[k]?.evidence || []).map((x) => "PMID " + esc(x)).join("、")}</span></p>`).join("")}<p><b>解説文案</b></p>${String(e.ai_draft.narrative || "").split(/\n{2,}/).filter((t) => t.trim()).map((t) => `<p>${esc(t).replace(/\n/g, "<br>")}</p>`).join("")}
              ${(e.ai_draft.refs || []).length ? `<p><b>引用文献</b>(本文の番号に対応)</p><ul class="plain refs">${e.ai_draft.refs.map((r) => `<li>${esc(r.n)}) ${esc(r.cite || "")} <a href="https://pubmed.ncbi.nlm.nih.gov/${esc(r.pmid)}/" target="_blank" rel="noopener">PMID ${esc(r.pmid)}</a></li>`).join("")}</ul>` : ""}
              <p class="small">2023年版からの変更点: ${esc(e.ai_draft.changes_from_2023 || "")}</p>
              ${ed ? '<button id="etdCopy">入力欄に写す</button>' : ""}<p class="small">推奨の強さと確実性は、委員が決めて記入する。</p>
              ${(e.ai_draft.uncounted || []).length ? `<p class="small">根拠の件数の外の文献(研究デザインが「その他」)${e.ai_draft.uncounted.length}件: ${e.ai_draft.uncounted.map((x) => `<a href="#f45?cq=${esc(cqid)}&pmid=${esc(x)}">${esc(x)}</a>`).join("、")}</p>` : ""}
              ${(e.ai_draft.commentary || []).length ? `<p class="small">解説に記載する研究(スクリーニングで「(解説に記載)」の除外理由を選んだ文献)${e.ai_draft.commentary.length}件: ${e.ai_draft.commentary.map((x) => `<a href="https://pubmed.ncbi.nlm.nih.gov/${esc(x)}/" target="_blank" rel="noopener">${esc(x)}</a>`).join("、")}</p>` : ""}
              ${e.ai_draft.based_on ? `<p class="small">下書きの根拠: SR-8 ${esc(e.ai_draft.based_on.sr8)}件(うち AI下書き ${esc(e.ai_draft.based_on.sr8_drafts ?? 0)}件)、SR-5 確定 ${esc(e.ai_draft.based_on.f45_final)}件、SR-5 の AI下書き ${esc(e.ai_draft.based_on.f45_drafts ?? 0)}件${e.ai_draft.based_on.gl2023 ? "、2023年版の記述" : ""}。AI下書きを根拠にした部分は、委員の確認の前です。</p>` : ""}` : ""}</div>` : ""}</div></div>`;
      $("#cqSel").addEventListener("change", () => go("etd", { cq: $("#cqSel").value }));
      $("#etdDraft")?.addEventListener("click", async () => { try { await api("/etd/" + cqid + "/draft", "POST", {}); toast("AI下書きを作成中です(再読み込みで表示)"); setTimeout(render, 60000); } catch (e2) { toast(e2.message, true); } });
      $("#formsBtn")?.addEventListener("click", async () => { try { const r = await api(`/export/${cqid}/forms`);
        $("#formsBox").innerHTML = `<p class="note">Minds の公式テンプレートに、ポータルの記録を記入したファイルです。委員の確定・承認の前の欄は、AI下書きです(様式の中に記載)。選択の欄は、空です。</p><ul>${r.forms.map((f) => `<li><a href="${esc(f.url)}" target="_blank" rel="noopener">${esc(f.form)}</a></li>`).join("")}</ul>`; } catch (e2) { toast(e2.message, true); } });
      $("#exportBtn")?.addEventListener("click", async () => { try { const r = await api("/export/" + cqid); toast(`出力しました(${r.sheets.join("・")})`); if (r.url) window.open(r.url, "_blank"); } catch (e2) { toast(e2.message, true); } });
      $("#etdCopy")?.addEventListener("click", () => { const a = e.ai_draft; $("#rec").value = a.rec_draft || ""; cons.forEach(([k]) => { m.querySelector(`[data-ck="${k}"][data-f="text"]`).value = a.considerations?.[k]?.text || ""; m.querySelector(`[data-ck="${k}"][data-f="evidence"]`).value = (a.considerations?.[k]?.evidence || []).join(","); }); $("#narr").value = (a.narrative || "") + ((a.refs || []).length ? "\n\n【引用文献】\n" + a.refs.map((r) => `${r.n}) ${r.cite ? r.cite + " " : ""}PMID ${r.pmid}`).join("\n") : ""); toast("写しました。修正して保存してください"); });
      const saveEtd = async (status) => { const considerations = {}; cons.forEach(([k]) => (considerations[k] = { text: m.querySelector(`[data-ck="${k}"][data-f="text"]`).value, evidence: m.querySelector(`[data-ck="${k}"][data-f="evidence"]`).value.split(/[,\s]+/).filter(Boolean) }));
        try { const r = await api("/etd/" + cqid, "PUT", { rev, rec_draft: $("#rec").value, strength: $("#strength")?.value, certainty: $("#cert")?.value, scope_note: $("#scope").value, considerations, narrative: $("#narr").value, ...(status ? { status } : {}) }); toast(status === "確定" ? "確定しました" : status === "提出済み" ? "提出しました" : "保存しました");
          saved(`EtD・推奨を${status === "提出済み" ? "提出" : "保存"}しました(第${esc(r.rev || 0)}版、状態 ${esc(r.status || "下書き")}${r.status === "提出済み" && !frq ? "。この CQ は、投票可能です" : ""})。「2028年版(案)」の「保存の記録」と、${AUDIT_LINK}に残ります。`); render(); }
        catch (e2) { const c = e2.body?.conflict; if (!c) return toast(e2.message, true);
          rev = c.rev;   // 相手の版を確かめた後の保存は、その版の次の版になる
          const btn = status === "確定" ? "確定する(統括委員会)" : status === "下書き" ? "下書きに戻す(統括委員会)" : status === "提出済み" ? "提出" : st === "下書き" ? "下書き保存" : "修正を保存";   // 委員が押したボタンの名称
          $("#etdConflictBox").innerHTML = `<div class="note need" id="etdConflict"><b>${esc(c.name || "ほかの委員")}</b> が、${at(c.at)} に保存した版(第${esc(c.rev)}版)があります。入力欄は、ご自分が書いた内容のままです。この下の版から、残す文を入力欄に写し、もう一度「${esc(btn)}」を押してください。押すと、入力欄の内容が、第${esc(c.rev + 1)}版になります。</div>${version(c, `${esc(c.name || "")} が保存した版(第${esc(c.rev)}版)`)}`;
          $("#etdLast").innerHTML = `最後の保存: <b>${esc(c.name || "")}</b> ${at(c.at)}(第${esc(c.rev)}版)`; $("#etdConflictBox").scrollIntoView({ block: "nearest" }); toast(`ほかの委員が保存した版があります。「${btn}」の上の説明を確かめてください`, true); } };
      m.querySelector("#etdHist")?.addEventListener("click", async (ev) => { const b = ev.target.closest("button[data-rev]"); if (!b) return;
        try { const v = await api(`/etd/${cqid}/history/${b.dataset.rev}`); $("#etdOther").innerHTML = version(v, `第${esc(v.rev)}版(${esc(v.name || "")} ${at(v.at)})`) ; $("#etdOther").scrollIntoView({ behavior: "smooth" }); } catch (e2) { toast(e2.message, true); } });
      $("#etdSave")?.addEventListener("click", () => saveEtd());
      $("#etdSubmit")?.addEventListener("click", () => saveEtd("提出済み"));
      $("#etdBack")?.addEventListener("click", () => { if (confirm("この項目の EtD・推奨を、下書きに戻しますか。")) saveEtd("下書き"); });
      $("#etdFix")?.addEventListener("click", () => { if (confirm("この CQ の EtD・推奨を確定しますか。")) saveEtd("確定"); });
    },

    async soron(m) {
      const list = await api("/soron"); const admin = isAdmin();
      const mineOnly = !admin && !isLead();
      const rows = list.filter((s) => !mineOnly || ownSoron(s));
      m.innerHTML = `<h2>総論(A〜N)の執筆・査読</h2>
        <ol class="steps"><li>行の「依頼書・2023年版」を開く</li><li>依頼書を修正した原稿(Word)を選び、「提出」を押す。状態が「提出済み」になる</li><li>統括委員会が、査読コメントを書く</li><li>執筆者が、修正版を選び、「提出」を押す(提出の後も、修正版を提出できる)</li><li>統括委員会が「完了」にする</li></ol>
        ${can("統括委員会", "事務局", "総説執筆者") ? `<div class="row">${manual("3. 手順", "総論の執筆者の手順書")}</div>` : ""}
        <table><tr><th>項目</th><th>タイトル</th><th>担当</th><th>状態</th><th>最新の原稿</th><th>査読コメント</th><th>期限</th><th>備考</th></tr>
        ${rows.map((s) => { const o = ownSoron(s); const ed = o || admin;
          return `<tr data-key="${esc(s.key)}"><td class="nw">${esc(s.label)}</td><td class="w">${esc(s.title)}<div class="nw" style="margin-top:6px"><button data-gl="${esc(s.key)}">依頼書・2023年版</button> <a href="#view?u=soron/${esc(s.key)}">Update 版</a></div></td><td class="nw">${esc(fulls(s.author))}</td>
            <td>${admin ? sel(S.meta.soron_states, s.status, "data-status") : tag(s.status)}${s.submitted_at ? `<div class="small">提出 ${esc(s.submitted_at.slice(0, 16).replace("T", " "))} ${esc(s.submitted_by || "")}</div>` : ""}</td>
            <td class="small">${s.file ? `<a href="#" data-dl="${esc(s.key)}">${esc(s.file)}</a><br>${esc((s.file_at || "").slice(0, 16).replace("T", " "))} ${esc(s.file_by || "")}` : "—"}${ed && (admin || s.status !== "完了") ? `<br><input type="file" data-up accept=".docx,.doc,.pdf" style="max-width:250px"> <button data-act="upload" class="primary">提出</button>${s.file && s.status === "提出前" ? ' <button data-act="submit">この原稿を提出</button>' : ""}` : ""}</td>
            <td>${admin ? `<textarea data-review rows="2" cols="24">${esc(s.review || "")}</textarea>` : esc(s.review || "")}${s.review_by ? `<div class="small">${esc(s.review_by)} ${esc((s.review_at || "").slice(0, 16).replace("T", " "))}</div>` : ""}</td>
            <td>${ed ? `<input type="date" data-due value="${esc(s.due || "")}">` : esc(s.due || "")}</td>
            <td class="nw">${ed ? `<input data-note value="${esc(s.note || "")}" size="10"> <button data-act="save">保存</button>` : esc(s.note || "")}</td></tr>`; }).join("") || "<tr><td colspan=8 class='muted'>担当の総論は 0件です</td></tr>"}</table><div id="gl2023Box"></div>`;
      m.querySelectorAll("button[data-act=save]").forEach((b) => b.addEventListener("click", async () => { const tr = b.closest("tr"); const body = { due: tr.querySelector("[data-due]").value, note: tr.querySelector("[data-note]").value }; const stSel = tr.querySelector("[data-status]"); if (stSel) body.status = stSel.value;
        const rv = tr.querySelector("[data-review]"); if (rv) body.review = rv.value;
        try { await api("/soron/" + tr.dataset.key, "PUT", body); toast("保存しました"); render(); } catch (e) { toast(e.message, true); } }));
      m.querySelectorAll("button[data-act=upload]").forEach((b) => b.addEventListener("click", async () => { const tr = b.closest("tr"); const f = tr.querySelector("[data-up]").files[0]; if (!f) return toast("原稿のファイルを選んでください", true);
        try { const r = await api("/soron/" + tr.dataset.key + "/upload-url", "POST", { filename: f.name, content_type: f.type || "application/octet-stream" });
          const u = await fetch(r.url, { method: "PUT", headers: { "Content-Type": f.type || "application/octet-stream" }, body: f }); if (!u.ok) throw new Error("原稿の送信に失敗しました");
          toast("原稿を提出しました"); saved(`総論の原稿を提出しました: ${esc(f.name)}(状態 ${esc(r.status || "提出済み")})。この表の「最新の原稿」の欄と、${AUDIT_LINK}に残ります。提出の後も、修正版を提出できます。`); render(); } catch (e) { toast(e.message, true); } }));
      m.querySelectorAll("button[data-act=submit]").forEach((b) => b.addEventListener("click", async () => { const tr = b.closest("tr");
        try { const r = await api("/soron/" + tr.dataset.key, "PUT", { submit: true }); toast("原稿を提出しました"); saved(`総論の原稿を提出しました: ${esc(r.file || "")}(状態 ${esc(r.status)})。この表の「最新の原稿」の欄と、${AUDIT_LINK}に残ります。`); render(); } catch (e) { toast(e.message, true); } }));
      m.querySelectorAll("a[data-dl]").forEach((a) => a.addEventListener("click", async (ev) => { ev.preventDefault(); try { const r = await api("/soron/" + a.dataset.dl + "/download-url"); window.open(r.url, "_blank"); } catch (e) { toast(e.message, true); } }));
      m.querySelectorAll("button[data-gl]").forEach((b) => b.addEventListener("click", async () => {
        try { const g = await api("/soron/" + b.dataset.gl + "/gl2023"); const box = $("#gl2023Box");
          if (!g.paragraphs) { box.innerHTML = '<p class="note need">依頼書の登録は 0件です。統括委員長に連絡してください。</p>'; return; }
          box.innerHTML = `<div class="card" style="margin-top:12px"><h3>総論${esc(b.dataset.gl.replace("_", "-"))} ${esc(String(g.title || "").replace(/^[A-N](?:-\d)?\.\s*/, ""))}</h3>
            <p>${g.docx_url ? `<a href="${esc(g.docx_url)}" target="_blank" rel="noopener"><b>依頼書(Word)を開く</b></a> ` : ""}${g.paragraphs.length ? "依頼書に、2023年版の全文が入っています。修正して、表の「提出」から提出してください。" : "2028年版で新設の項目です。"}</p>
            ${g.paragraphs.length ? `<p class="small">2023年版の本文(段落 ID 付き)。表と図の体裁は、依頼書(Word)にあります。</p><div class="paras">${g.paragraphs.map(para23).join("")}</div>` : ""}</div>`;
          box.scrollIntoView({ behavior: "smooth" }); } catch (e) { toast(e.message, true); } }));
    },

    async search(m) {
      const q = Q(); const cqid = q.cq || S.cqs[0]?.id; const c = S.cqs.find((x) => x.id === cqid); const ed = own(c) || isLead();
      const [list, ref, run] = await Promise.all([api("/search/" + cqid), api(`/search/${cqid}/reference`), api(`/search/${cqid}/run`)]); const cur = list.find((r) => r.id === q.edit) || {};
      const old = (d) => String(d || "").replace(/^CQ\d+-/, ""), ends = (ref.last_search_end_2023 || []).map(old);   // 2023年版の作業フォルダの名前(CQ1-… など)は、名称だけを示す
      const refCard = !ends.length && !(ref.prior || []).length ? "" : `<div class="card"><h3>参考: 2023年版の検索過程</h3>
        ${ends.length ? `<p>2023年版の検索の終了日: <b>${esc(ends.length === 1 ? ends[0].split(": ").pop() : ends.join("、"))}</b>(今回の検索期間: この翌日 〜 ${esc(((ref.plan || [])[0] || {}).end || "")})</p>` : '<p>2023年版の検索の終了日: 記録なし</p>'}
        ${(ref.prior || []).length ? `<details><summary>2023年版の検索過程(${ref.prior.length}件)</summary><table><tr><th>CQ</th><th>文書</th><th>データベース</th><th>検索期間(原文)</th><th>検索式(原文)</th><th>件数・除外の記載(原文)</th></tr>
          ${ref.prior.map((p) => `<tr><td>${esc(old(p.dir))}</td><td>${esc(p.file)}</td><td>${esc(p.database)}</td><td>${esc(p.period_text)}</td><td class="w">${esc(p.query)}</td><td class="w">${esc((p.flow_lines || []).join(" / "))}</td></tr>`).join("")}</table></details>` : ""}
        ${(ref.notes || []).map((n) => `<p class="small">${esc(n)}</p>`).join("")}</div>`;
      const total = list.reduce((a, r) => a + Number(r.hits || 0), 0);
      const recOf = (pl) => list.find((r) => r.plan_id === pl.id);
      const planCard = !(ref.plan || []).length ? "" : `<div class="card"><h3>検索(PubMed)</h3>
        <table><tr><th>検索式</th><th>検索期間</th><th>検索日・検索者</th><th class="nw">件数</th></tr>${ref.plan.map((pl) => { const r = recOf(pl); return `<tr><td class="w mono">${esc(pl.query)}</td><td class="nw">${esc(pl.start)}〜${esc(pl.end)}</td>
          <td class="nw">${r ? `${esc(r.date)} ${esc(r.searcher)}` : pl.confirmed ? "記録なし" : "実行の対象外(件数が上限を超える)"}</td><td class="num">${r ? esc(r.hits) : ""}</td></tr>`; }).join("")}</table>
        ${run.status === "実行中" ? `<p class="note">検索を実行中(${esc((run.at || "").slice(11, 16))} UTC 開始)。再読み込みで、結果を表示します。</p>` : run.status === "失敗" ? `<p class="note need">検索に失敗しました: ${esc(run.error || "")}</p>` : ""}
        ${list.some((r) => r.plan_id) ? `<p><a href="#screening?cq=${esc(cqid)}">スクリーニングを開く</a></p>` : ""}</div>`;
      m.innerHTML = `<h2>検索の記録(Minds SR-1 データベース検索結果)</h2><div class="row">CQ ${cqSelect(cqid, "cqSel")} ${manual("文献を選ぶ基準", 1)}</div>
        ${planCard}
        <div class="card"><h3>記録(${list.length}件。件数の合計 ${total}件)</h3>
          <table><tr><th>検索日</th><th>データベース</th><th>検索者</th><th>検索期間</th><th>検索式</th><th>件数</th><th>備考</th><th>操作</th></tr>
          ${list.map((r) => `<tr class="${r.id === S.savedId ? "hl" : ""}"><td class="nw">${esc(r.date)}</td><td class="nw">${esc(r.database)}</td><td class="nw">${esc(r.searcher)}</td><td>${esc(r.period)}</td><td class="w">${esc(r.query)}</td><td class="num">${esc(r.hits)}</td><td>${esc(r.note)}</td>
            <td class="nw">${ed && !r.plan_id ? `<a href="#search?cq=${esc(cqid)}&edit=${esc(r.id)}">修正</a> <a href="#screening?cq=${esc(cqid)}&search=${esc(r.id)}">結果を取り込む</a>` : ""}${isLead() ? ` <button data-del="${esc(r.id)}">削除</button>` : ""}</td></tr>`).join("") || '<tr><td colspan="8" class="muted">記録なし</td></tr>'}</table>
          </div>
        ${ed ? `<details class="card" ${cur.id ? "open" : ""}><summary>担当の委員が自分で検索した場合の記録</summary>
          <div class="row"><label>データベース <input id="sDb" size="14" value="${esc(cur.database || "PubMed")}"></label><label>検索日 <input id="sDate" type="date" value="${esc(cur.date || "")}"></label>
            <label>検索者 <input id="sWho" size="14" value="${esc(cur.searcher || S.me.name || "")}"></label><label>検索期間 <input id="sPeriod" size="26" placeholder="例: 2021-07-01〜2026-11-30" value="${esc(cur.period || "")}"></label>
            <label>件数 <input id="sHits" type="number" min="0" size="8" value="${esc(cur.hits ?? "")}"></label></div>
          <div class="row"><label>検索式<br><textarea id="sQuery" rows="4" cols="90">${esc(cur.query || "")}</textarea></label></div>
          <div class="row"><label>備考 <input id="sNote" size="70" value="${esc(cur.note || "")}"></label><button id="sSave" class="primary">${cur.id ? "修正を保存" : "記録する"}</button>${cur.id ? ` <a href="#search?cq=${esc(cqid)}">修正をやめる</a>` : ""}</div></details>` : ""}
        ${refCard}`;
      $("#cqSel").addEventListener("change", () => go("search", { cq: $("#cqSel").value }));
      $("#sSave")?.addEventListener("click", async () => {
        const b = { database: $("#sDb").value, date: $("#sDate").value, searcher: $("#sWho").value, period: $("#sPeriod").value, query: $("#sQuery").value, hits: $("#sHits").value, note: $("#sNote").value };
        try { const r = await api("/search/" + cqid + (cur.id ? "/" + cur.id : ""), cur.id ? "PUT" : "POST", b); toast("記録しました");
          saved(`${cur.id ? "修正を保存しました" : "記録しました"}: ${esc(r.date)} ${esc(r.database)} ${esc(r.hits)}件(検索者 ${esc(r.searcher)})。下の「記録」の表(色を付けた行)と、${AUDIT_LINK}に残ります。`, r.id);
          if (cur.id) go("search", { cq: cqid }); else render(); } catch (e) { toast(e.message, true); } });
      m.querySelectorAll("button[data-del]").forEach((b) => b.addEventListener("click", async () => { if (!confirm("この検索の記録を削除しますか(削除は作成経過の記録に残ります)")) return;
        try { await api(`/search/${cqid}/${b.dataset.del}`, "DELETE"); render(); } catch (e) { toast(e.message, true); } }));
    },

    async screening(m) {
      const q = Q(); const cqid = q.cq || S.cqs[0]?.id;
      const [d, searches] = await Promise.all([api("/screening/" + cqid), api("/search/" + cqid)]);
      const f = d.flow, P = d.candidates, me = S.me.name; const need = (t) => `<span class="approve">${esc(t)}</span>`;
      const myDec = (p, st) => (p.mine[st] || {}).decision || "";
      const s2ok = (p) => p.direct || ["採用", "保留"].includes(p.s1.decision) || ["採用", "保留"].includes(myDec(p, "s1"));
      const FIL = { all: ["全て", () => true], my1: ["一次 判定する文献", (p) => !p.direct && !myDec(p, "s1")], my2: ["二次 判定する文献", (p) => s2ok(p) && !myDec(p, "s2")],
        conflict: ["不一致", (p) => p.s1.state === "不一致" || p.s2.state === "不一致"], s2: ["二次の対象", (p) => p.direct || ["採用", "保留"].includes(p.s1.decision)],
        inc: ["採用", (p) => p.s2.decision === "採用"], exc: ["除外", (p) => p.s1.decision === "除外" || p.s2.decision === "除外"],
        aiIn: ["AI 採用候補", (p) => p.ai?.decision === "採用候補"], aiHold: ["AI 判定なし", (p) => p.ai?.decision === "判定なし"], aiEx: ["AI 除外", (p) => p.ai?.decision === "除外"] };
      const aiN = (f.ai?.["採用候補"] || 0) + (f.ai?.["判定なし"] || 0) + (f.ai?.["除外"] || 0);   // AI の一次スクリーニング(下書き)がある文献の数
      const aiTodo = () => P.filter((p) => p.ai?.decision === "除外" && !p.direct && !myDec(p, "s1")).length;
      let show = FIL[q.show] ? q.show : "all", page = 0; const PER = 50;   // 絞り込みと頁送りは、画面の中で行う(文献を読み直さない)
      const box = (t, n, sub, cls) => `<div class="fbox ${cls || ""}"><b>${esc(t)}</b>: ${n}件${sub ? `<br>${sub}` : ""}</div>`;
      const reasons = Object.entries(f.s2_reasons).map(([k, v]) => `${esc(k)} ${v}件`).join("、");
      const flowHtml = `<div class="flow">
        ${box("データベース検索で得た文献", f.db_hits, Object.entries(f.by_db).map(([k, v]) => `${esc(k)} ${v}件`).join("、") || "検索の記録なし")}<div></div>${box("その他の情報源から加えた文献", f.cand_other)}
        <div class="farrow">↓</div><div></div><div class="farrow">↓</div>
        ${box("スクリーニングの対象として登録した文献", f.cands, `データベース検索 ${f.cand_db}件、その他の情報源 ${f.cand_other}件。重複のため除いた文献 ${f.duplicates}件` + (aiN ? `<br>AI の一次スクリーニング(下書き): 採用候補 ${f.ai["採用候補"]}件、判定なし ${f.ai["判定なし"]}件、除外 ${f.ai["除外"]}件` : ""), "fwide")}
        <div class="farrow">↓</div><div></div><div></div>
        ${box("一次スクリーニング(タイトル・抄録)の対象", f.s1_target, `採用 ${f.s1_include}件、保留 ${f.s1_hold}件、結果なし ${f.s1_open}件(うち不一致 ${f.s1_conflict}件)`)}<div class="farrow">→</div>${box("一次で除外した文献", f.s1_exclude)}
        <div class="farrow">↓</div><div></div><div></div>
        ${box("二次スクリーニング(全文)の対象", f.s2_target, `二次に直接加えた文献 ${f.direct}件を含む。結果なし ${f.s2_open}件(うち不一致 ${f.s2_conflict}件)`)}<div class="farrow">→</div>${box("二次で除外した文献", f.s2_exclude, reasons ? "除外理由: " + reasons : "")}
        <div class="farrow">↓</div><div></div><div></div>
        ${box("採用した文献", f.s2_include, `うち「論文」に登録済み ${f.registered}件`)}<div></div>${box("スクリーニングの対象の外で「論文」に登録した論文", f.papers_unscreened, "流れ図の件数の外(2023年版の引用文献など)")}</div>`;
      const others = (p, st) => p[st + "_others"].map((o) => `${esc(o.reviewer)}: ${esc(o.decision)}${o.reason ? `(${esc(o.reason)})` : ""}`).join("<br>");
      const result = (p, st) => { const r = p[st]; return r.decision ? `${tag(r.decision, r.decision === "除外" ? "" : "ok")} ${esc(r.by)}${r.reason ? `<br>除外理由: ${esc(r.reason)}` : ""}` : (r.state === "不一致" ? need("不一致") : `判定 ${r.n}名`); };
      const cell = (p, st) => { const opts = st === "s1" ? ["採用", "除外", "保留"] : ["採用", "除外"]; const cur = p.mine[st] || {}; const na = st === "s1" ? p.direct : !s2ok(p);
        if (na) return `<td>${st === "s1" ? "二次に直接追加" : p.s1.decision === "除外" ? "一次で除外" : "一次の結果なし"}</td>`;   // 二次の対象は、一次の結果が採用・保留の文献。記録の事実だけを出す(「対象外」とは書かない)
        return `<td class="w">${d.reviewer ? `<div>自分: ${sel(opts, cur.decision || "", `data-dec="${st}"`, true)} <select class="sm${cur.decision === "除外" ? "" : " hidden"}" data-reason="${st}"><option value="">(除外理由)</option>${d.reasons.filter((o) => st === "s2" || !d.reasons_s2_only.includes(o)).map((o) => `<option ${o === cur.reason ? "selected" : ""}>${esc(o)}</option>`).join("")}</select></div>` : ""}
          ${st === "s2" ? ((d.pdf || []).includes(p.pmid) ? `<div><button data-pdf="${esc(p.pmid)}">PDF を開く</button></div>` : '<div class="small">PDF の用意の前。全文が必要なときは、統括委員長に連絡してください。</div>') : ""}${st === "s2" && d.reviewer ? `<div>全文: ${sel(["入手前", "入手済", "読了"], p.mine.ft || "入手前", "data-ft")}</div>` : ""}<div>結果: ${result(p, st)}${st === "s2" && p.s2.decision === "採用" ? ` <a href="#papers?cq=${esc(cqid)}">「論文」に登録する</a>` : ""}</div>${others(p, st) ? `<div class="small">${others(p, st)}</div>` : ""}
          ${d.can_edit && (p[st].state === "不一致" || p[st].decision) && p[st].n >= 2 ? `<button class="${p[st].state === "不一致" ? "approve" : "link"}" data-final="${st}">${p[st].state === "不一致" ? "協議の結論を記録する" : "結果を修正する(協議の結論)"}</button>` : ""}</td>`; };
      // AI の結果の根拠: 除外は、タイトルから、PubMed の書誌の出版の種類から、または抄録から(除外理由と、根拠の語句)。採用候補は、論理式の語、または、AI が抄録を読んだ結果(根拠の語句)。判定なしは、AI下書きがない文献(担当の委員が判定する)
      const aiWhy = (a, p) => a.decision === "除外" && a.stage === "出版の種類" ? `(PubMed の書誌から。${esc(a.reason || "")}。根拠: ${esc(a.basis || "")})`
        : a.decision === "除外" ? `(${a.stage === "抄録" ? "AI が抄録を読んだ結果" : "タイトルから"}。${esc(a.reason || "")}。根拠の語句: ${esc(a.basis || "")})`
        : a.decision === "採用候補" && a.basis ? `(AI が抄録を読んだ結果。根拠の語句: ${esc(a.basis)})` : a.decision === "判定なし" ? `(${p.has_abstract ? "AI下書き" : "抄録の記録"}は 0件。担当の委員が判定する文献)` : "";
      const rowHtml = (p) => `<tr data-pmid="${esc(p.pmid)}"><td><a href="https://pubmed.ncbi.nlm.nih.gov/${esc(p.pmid)}/" target="_blank" rel="noopener">${esc(p.pmid)}</a></td>
            <td class="w">${esc(p.title || "(タイトルなし)")}<div class="small">${esc([p.authors, p.journal, p.year].filter(Boolean).join(". "))}</div><div class="small">出典: ${esc(p.source)}${p.added_why ? `(${esc(p.added_why)})` : ""}</div>${p.ai?.decision ? `<div class="small">AI の一次スクリーニング: ${esc(p.ai.decision)}${aiWhy(p.ai, p)}</div>` : ""}${p.has_abstract ? `<details data-abs><summary>抄録</summary><div class="abs">読み込み中…</div></details>` : ""}
              ${(p.mine.history || []).length ? `<details><summary>変更の履歴 ${p.mine.history.length}件</summary>${p.mine.history.map((h) => `${esc(h.at.slice(0, 16).replace("T", " "))} ${esc(h.field)}: ${esc(h.from)} → ${esc(h.to)} ${esc(h.reason)}`).join("<br>")}</details>` : ""}
              ${d.reviewer ? `<div><input data-note size="30" placeholder="備考" value="${esc(p.mine.note || "")}"></div>` : ""}</td>
            ${cell(p, "s1")}${cell(p, "s2")}</tr>`;
      const cnt = (k) => P.filter(FIL[k][1]).length; const jump = (k, t) => `<a href="#" data-show="${k}">${t} ${cnt(k)}件</a>`;
      const drawSteps = () => { $("#scrSteps").innerHTML = `<ol class="steps">
          ${aiN ? `<li>AI の一次スクリーニング(下書き)を確認する: ${jump("aiIn", "AI 採用候補")}、${jump("aiHold", "AI 判定なし")}、${jump("aiEx", "AI 除外")}</li>` : ""}
          <li>一次(タイトル・抄録)を判定する: ${d.reviewer ? jump("my1", "判定する文献") : jump("all", "対象")}</li>
          <li>二次(全文)を判定する: ${d.reviewer ? jump("my2", "判定する文献") : jump("s2", "対象")}</li>
          <li>不一致の文献を 2名で協議し、結論を記録する: ${jump("conflict", "不一致")}</li>
          <li>採用した文献の PDF を登録する: <a href="#papers?cq=${esc(cqid)}">論文</a>(採用 ${cnt("inc")}件)</li></ol>
          <p class="small">一次の結果が採用・保留の文献と、二次に直接加えた文献は、数分後に「論文」に入る(抄録から AI下書き)。</p>
          <p class="small">「PDF の用意の前」と出ている文献は、必要になった時に、統括委員長が購入する論文です。全文が必要なときは、統括委員長に連絡してください。</p>
          <p class="small">判定済み: ${(d.pair || []).map((x) => `${esc(x.name)} 一次 ${x.s1_done} / ${f.s1_target}、二次 ${x.s2_done} / ${f.s2_target}`).join("　") || "担当の登録なし"}</p>`; };
      const drawList = () => { drawSteps(); const rows = P.filter(FIL[show][1]); page = Math.min(page, Math.max(0, Math.ceil(rows.length / PER) - 1)); const view = rows.slice(page * PER, page * PER + PER);
        $("#scrList").innerHTML = `<h3>文献(${rows.length}件 / 対象 ${P.length}件)</h3>
          <div class="row">${Object.entries(FIL).filter(([k]) => (d.reviewer || !k.startsWith("my")) && (aiN || !k.startsWith("ai"))).map(([k, [ja, fn]]) => `<button class="tag ${k === show ? "run" : ""}" data-show="${k}">${esc(ja)} ${P.filter(fn).length}</button>`).join("")}</div>
          ${show === "aiEx" && d.reviewer && aiTodo() ? `<div class="row"><button id="aiConfirm" class="primary">AI 除外のうち、自分の判定が空欄の ${aiTodo()}件を、自分の判定(除外)として記録する</button><span class="small">採用または保留にする文献は、先に、その文献の「自分」の欄で選ぶ</span></div>` : ""}
          <table class="scr"><tr><th>PMID</th><th>文献</th><th>一次(タイトル・抄録)</th><th>二次(全文)</th></tr>${view.map(rowHtml).join("") || '<tr><td colspan="4" class="muted">該当する文献は 0件です</td></tr>'}</table>
          <div class="row">${page > 0 ? `<button data-page="${page - 1}">前の ${PER}件</button>` : ""} ${rows.length ? `${page * PER + 1}〜${Math.min(rows.length, (page + 1) * PER)}件目` : ""} ${(page + 1) * PER < rows.length ? `<button data-page="${page + 1}">次の ${PER}件</button>` : ""}</div>`; };
      m.innerHTML = `<h2>スクリーニング(一次・二次)と文献選択の流れ図</h2><div class="row">CQ ${cqSelect(cqid, "cqSel")} ${manual("一次スクリーニング(タイトルと抄録)", 1, "手順書 ① 一次")} ${manual("二次スクリーニング(全文)", 2, "手順書 ② 二次")} ${impLink(cqid)}</div>
        <div id="scrSteps"></div>
        <div class="card"><h3>文献選択の流れ図(Minds SR-2 文献検索フローチャート)</h3>${flowHtml}
          <div class="row"><button id="scrReload">件数を更新</button><button id="scrExport" class="primary">別添(文献の一覧。xlsx)を出力</button></div></div>
        ${d.can_edit ? `<details class="card" id="scrImport" ${q.search ? "open" : ""}><summary>検索以外の文献を追加する(引用文献、ハンドサーチなど)</summary>
          <div class="row"><label>出典 ${sel(d.sources, q.search ? "検索(PubMed)" : "", 'id="iSrc"')}</label><label>検索の記録 <select id="iSearch"><option value="">—</option>${searches.map((r) => `<option value="${esc(r.id)}" ${r.id === q.search ? "selected" : ""}>${esc(r.date)} ${esc(r.database)} ${esc(r.hits)}件</option>`).join("")}</select></label>
            <label><input type="checkbox" id="iDirect"> 二次の対象に直接加える</label><label>追加の理由(データベース検索以外は必須) <input id="iWhy" size="40"></label></div>
          <div class="row"><label>PMID を 1行に 1件で貼り付ける(PubMed の「Save → Format: CSV」の内容も可)<br><textarea id="iText" rows="5" cols="100"></textarea></label></div>
          <div class="row"><input type="file" id="iFile" accept=".csv,.txt"><button id="iBtn" class="primary">取り込む</button><button id="iFetch">タイトル・抄録を取得</button></div></details>` : ""}
        <div class="card"><div id="scrList"></div><div id="finalBox"></div></div>`;
      drawList();
      $("#cqSel").addEventListener("change", () => go("screening", { cq: $("#cqSel").value }));
      $("#scrReload").addEventListener("click", render);
      $("#scrSteps").addEventListener("click", (ev) => { const a = ev.target.closest("a[data-show],a[data-jump]"); if (!a) return; ev.preventDefault();
        if (a.dataset.jump) return $("#" + a.dataset.jump).scrollIntoView({ behavior: "smooth" });
        show = a.dataset.show; page = 0; drawList(); $("#scrList").scrollIntoView({ behavior: "smooth" }); });
      $("#scrExport").addEventListener("click", async () => { try { const r = await api(`/export/${cqid}/screening`); if (r.url) window.open(r.url, "_blank"); toast("別添を出力しました"); } catch (e) { toast(e.message, true); } });
      const L = $("#scrList"); const rowOf = (el) => P.find((p) => p.pmid === el.closest("tr").dataset.pmid);
      L.addEventListener("click", async (ev) => { if (ev.target.id !== "aiConfirm") return; if (!confirm(`AI が除外とした文献のうち、自分の判定が空欄の ${aiTodo()}件を、自分の一次の判定(除外)として記録します。`)) return;
        try { const r = await api(`/screening/${cqid}/ai-confirm`, "POST", {}); toast(`${r.recorded}件を記録しました`);
          saved(`${esc(r.recorded)}件を、自分の一次の判定(除外)として記録しました。各文献の行の「自分」の欄と、${AUDIT_LINK}に残ります。`); render(); } catch (e) { toast(e.message, true); } });
      const PREP_MSG = "「論文」に、抄録から AI下書きを用意します(数分)";
      const put = async (p, body) => { try { const r = await api(`/screening/${cqid}/${p.pmid}`, "PUT", body); Object.assign(p, r.row); toast(r.prep ? "記録しました。" + PREP_MSG : "記録しました"); } catch (e) { toast(e.message, true); } drawList(); };
      L.addEventListener("click", async (ev) => { const b = ev.target.closest("button[data-pdf]"); if (!b) return;   // 二次スクリーニング: 統括委員長が用意した PDF を開く
        try { await openPdf(cqid, b.dataset.pdf); } catch (e) { toast(e.message, true); } });
      L.addEventListener("click", (ev) => { const b = ev.target.closest("button"); if (!b) return;
        if (b.dataset.show) { show = b.dataset.show; page = 0; return drawList(); }
        if (b.dataset.page !== undefined) { page = Number(b.dataset.page); drawList(); return L.scrollIntoView(); }
        if (b.dataset.final) { const p = rowOf(b), st = b.dataset.final; const ja = st === "s1" ? "一次" : "二次";
          $("#finalBox").innerHTML = `<div class="card"><h3>協議の結論(${ja}) PMID ${esc(p.pmid)}</h3><p>${esc(p.title)}</p>
            <p>判定: ${[...(p.mine[st]?.decision ? [`${esc(me)}: ${esc(p.mine[st].decision)}${p.mine[st].reason ? `(${esc(p.mine[st].reason)})` : ""}`] : []), ...p[st + "_others"].map((o) => `${esc(o.reviewer)}: ${esc(o.decision)}${o.reason ? `(${esc(o.reason)})` : ""}`)].join("、")}</p>
            <div class="row"><label>結論 ${sel(st === "s1" ? ["採用", "除外", "保留"] : ["採用", "除外"], "", 'id="fDec"', true)}</label><label>除外理由 ${sel(d.reasons.filter((o) => st === "s2" || !d.reasons_s2_only.includes(o)), "", 'id="fReason"', true)}</label><label>協議の内容(結論の理由) <input id="fWhy" size="50"></label></div>
            <div class="row"><label>第三者の意見 <input id="fOpinion" size="60"></label><label>意見を述べた人 <input id="fOpinionBy" size="12" value="SR委員長"></label>
              <button id="fBtn" class="approve">協議の結論を記録する</button></div></div>`;
          $("#finalBox").scrollIntoView({ behavior: "smooth" });
          $("#fBtn").addEventListener("click", async () => { try { const r = await api(`/screening/${cqid}/${p.pmid}/final`, "PUT", { stage: st, decision: $("#fDec").value, reason: $("#fReason").value, why: $("#fWhy").value, opinion: $("#fOpinion").value, opinion_by: $("#fOpinionBy").value });
            Object.assign(p, r.row); toast(r.prep ? "協議の結論を記録しました。" + PREP_MSG : "協議の結論を記録しました"); drawList();
            $("#finalBox").innerHTML = `<div class="note ok" id="savedNote">協議の結論を記録しました: PMID ${esc(p.pmid)}(${ja})。この文献の行の「結果」の欄と、${AUDIT_LINK}に残ります。</div>`; } catch (e) { toast(e.message, true); } }); } });
      L.addEventListener("change", (ev) => { const el = ev.target; if (!el.closest("tr[data-pmid]")) return; const p = rowOf(el);
        if (el.dataset.ft !== undefined) return put(p, { ft: el.value });
        if (el.dataset.note !== undefined) return put(p, { note: el.value });
        const st = el.dataset.dec || el.dataset.reason; if (!st) return; const tr = el.closest("tr"); const dec = tr.querySelector(`select[data-dec="${st}"]`).value; const rs = tr.querySelector(`select[data-reason="${st}"]`);
        rs.classList.toggle("hidden", dec !== "除外"); if (!dec) return; if (dec === "除外" && !rs.value) return toast("除外理由を選んでください");
        const cur = p.mine[st] || {}; const body = { stage: st, decision: dec, reason: dec === "除外" ? rs.value : "" };
        if (cur.decision && (cur.decision !== dec || (cur.reason || "") !== body.reason)) { const why = window.prompt(`判定を変更します(${cur.decision} → ${dec})。変更の理由を入力してください。`); if (!why || !why.trim()) return drawList(); body.change_reason = why.trim(); }
        put(p, body); });
      L.addEventListener("toggle", async (ev) => { const dt = ev.target; if (!dt.matches || !dt.matches("details[data-abs]") || !dt.open || dt.dataset.loaded) return; dt.dataset.loaded = "1";
        try { const r = await api(`/screening/${cqid}/${dt.closest("tr").dataset.pmid}/abstract`); dt.querySelector(".abs").textContent = r.abstract || "抄録: 記録なし"; } catch (e) { dt.querySelector(".abs").textContent = e.message; } }, true);
      const parse = (text) => { const out = [], seen = new Set(); const push = (o) => { if (/^\d{5,9}$/.test(o.pmid) && !seen.has(o.pmid)) { seen.add(o.pmid); out.push(o); } };
        const csv = (line) => { const a = []; let cur = "", inq = false; for (let k = 0; k < line.length; k++) { const ch = line[k]; if (inq) { if (ch === '"' && line[k + 1] === '"') { cur += '"'; k++; } else if (ch === '"') inq = false; else cur += ch; } else if (ch === '"') inq = true; else if (ch === ",") { a.push(cur); cur = ""; } else cur += ch; } a.push(cur); return a; };
        const lines = text.replace(/^﻿/, "").split(/\r?\n/).filter((l) => l.trim());
        if (lines.length && /^"?PMID"?,/.test(lines[0])) { const h = csv(lines[0]); const ix = (n) => h.indexOf(n);
          lines.slice(1).forEach((l) => { const a = csv(l); push({ pmid: (a[ix("PMID")] || "").trim(), title: a[ix("Title")] || "", authors: a[ix("Authors")] || "", journal: a[ix("Journal/Book")] || "", year: a[ix("Publication Year")] || "" }); });
        } else lines.forEach((l) => { const mm = l.match(/^\s*"?(\d{5,9})"?\s*(?:[\t,]\s*"?(.*?)"?)?\s*$/); if (mm) push({ pmid: mm[1], title: (mm[2] || "").slice(0, 500) }); });
        return out; };
      $("#iFile")?.addEventListener("change", async () => { const fl = $("#iFile").files[0]; if (fl) $("#iText").value = await fl.text(); });
      $("#iBtn")?.addEventListener("click", async () => { const items = parse($("#iText").value); if (!items.length) return toast("PMID を入力してください", true);
        try { let a = 0, dp = 0, pr = ""; for (let k = 0; k < items.length; k += 500) { const r = await api(`/screening/${cqid}/candidates`, "POST", { source: $("#iSrc").value, search_id: $("#iSearch").value, direct: $("#iDirect").checked, why: $("#iWhy").value, items: items.slice(k, k + 500) }); a += r.added; dp += r.duplicates; pr = pr || r.prep || ""; }
          let got = 0; if (a) { try { for (;;) { const r = await api(`/screening/${cqid}/fetch`, "POST", {}); got += r.fetched; if (!r.remaining || !r.asked) break; } } catch {} }   // 追加した文献のタイトル・抄録を、続けて PubMed から取る(取れなかったときは、「タイトル・抄録を取得」で、もう一度取る)
          toast(`追加 ${a}件、重複 ${dp}件${a ? `。タイトル・抄録を取得 ${got}件` : ""}${pr ? "。" + PREP_MSG : ""}`); if (q.search) go("screening", { cq: cqid }); else render(); } catch (e) { toast(e.message, true); } });
      $("#iFetch")?.addEventListener("click", async () => { let n = 0; $("#iFetch").disabled = true;
        try { for (;;) { const r = await api(`/screening/${cqid}/fetch`, "POST", {}); n += r.fetched; if (!r.remaining || !r.asked) break; } toast(`${n}件のタイトル・抄録を取得しました`); render(); } catch (e) { toast(e.message, true); $("#iFetch").disabled = false; } });
    },


    async vote(m) {
      // 推奨の投票: 全ての CQ を、1回で投票する(統括委員長の指示 2026-12-07)。FRQ は、推奨を作らない項目のため、対象に入れない
      const d = await api("/vote"); const adm = d.admin, me = d.me; const L = d.strength_labels; const cur = d.rounds[d.rounds.length - 1]; const live = cur && cur.status === "受付中" ? cur : null;
      const lab = (i) => i === "棄権" ? "棄権" : L[Number(i) - 1]; const day = (t) => esc((t || "").slice(0, 10));
      const keep = "vote-draft-" + (live ? live.round : 0);   // 選択の途中の内容を、このブラウザのこの画面にだけ残す(「EtD・推奨」を読んで戻ったときのため)。サーバーには送らない
      const draft = (() => { try { return JSON.parse(sessionStorage.getItem(keep) || "{}"); } catch (e) { return {}; } })();
      const verdict = (r) => r.passed ? `<span class="tag ok">成立: ${esc(L[r.strength - 1])}</span>` : r.final_none ? `<span class="tag warn">${d.max_rounds}回目も不成立: 推奨なし</span>` : '<span class="tag warn">不成立(次の回の対象)</span>';
      const resultHtml = (r) => `<div class="scroll"><table class="vote"><tr><th>項目</th>${L.map((x, i) => `<th>${i + 1}</th>`).join("")}<th>棄権</th><th>参加した委員<br>/ 投票者</th><th>参加の割合</th><th>最多の選択肢の割合<br><span class="small">棄権を除く</span></th><th>判定</th></tr>
        ${r.items.map((it) => `<tr><td>${esc(it.title)}</td>${it.result.counts.map((n) => `<td class="num">${n}</td>`).join("")}<td class="num">${it.result.abstain}</td><td class="num">${it.result.participants} / ${it.result.eligible}</td><td class="num">${it.result.participation_pct}%</td><td class="num">${it.result.agreement_pct}%</td><td>${verdict(it.result)}</td></tr>`).join("")}</table></div>`;
      const mine = Object.fromEntries((me.items || []).map((x) => [x.cq, x]));
      const ballot = !(live && me.voter && !me.voted) ? "" : `<p class="note need"><span class="approve">要投票</span> 第${live.round}回${live.deadline ? "(締切 " + esc(live.deadline) + ")" : ""}。全ての項目を選び、「投票する」を押してください。</p>
        <p class="small">投票は 1回です。投票の後は、内容が確定します。無記名です。</p>
        <div class="scroll"><table id="vTable" class="vote"><tr><th>項目</th><th>推奨文案</th><th>エビデンスの確実性</th><th>解説</th><th>推奨の強さ</th></tr>
        ${live.items.map((it) => `<tr><td>${esc(it.title)}</td><td>${esc(it.rec)}</td><td>${esc(it.certainty || "—")}</td><td class="nw"><a href="#etd?cq=${esc(it.cq)}">EtD・推奨を開く</a></td>
          <td>${mine[it.cq]?.can ? `<select class="sm" data-cq="${esc(it.cq)}"><option value="">選んでください</option>${d.choices.map((c) => `<option value="${esc(c)}" ${draft[it.cq] === c ? "selected" : ""}>${esc(lab(c))}</option>`).join("")}</select>` : `投票の対象外(${esc(mine[it.cq]?.why || "")})`}</td></tr>`).join("")}</table></div>
        <p class="small">選択は、「EtD・推奨」を開いて戻っても、この画面に残ります。</p><p><button id="vGo" class="primary">投票する</button></p>`;
      const myCard = ballot ? ballot
        : live && me.voter ? `<p>第${live.round}回に投票済みです。結果は、統括委員会が投票を終了した後に、この画面に表示されます。</p>`
        : live ? '<p class="muted">受付中の回の投票者は、統括委員会が COI を確認した、統括委員会・作成グループの委員です。</p>'
        : '<p class="muted">投票の受付は、統括委員会が開始します。開始の後、ホームの「いま行う作業」に表示されます。</p>';
      const etdTable = !adm ? "" : `<div class="scroll"><table class="vote"><tr><th>項目</th><th>推奨文案</th><th>解説</th><th>EtD の状態</th><th>投票者</th><th>前の回の結果</th><th></th></tr>
        ${adm.etd.map((r) => `<tr><td>${esc(r.title)}</td><td>${r.rec ? "記入あり" : '<span class="approve">空欄</span>'}</td><td class="num">${r.narrative}字</td><td>${r.status === "確定" ? esc(r.status) : r.submitted ? `${esc(r.status)}(投票可能)` : `<span class="approve">${esc(r.status)}</span>`}</td>
          <td class="num">${r.voters}名</td><td>${r.last ? (r.last.passed ? `第${r.last.round}回 成立: ${esc(L[r.last.strength - 1])}` : r.last.final_none ? `第${r.last.round}回 不成立: 推奨なし` : `第${r.last.round}回 不成立`) : "—"}</td><td class="nw"><a href="#etd?cq=${esc(r.cq)}">開く</a></td></tr>`).join("")}</table></div>`;
      const coiTable = !adm ? "" : `<div class="scroll"><table id="coiTable" class="coi"><tr><th>委員</th><th>役割</th><th>アカウント</th><th>SR担当の項目<br><span class="small">自動で除く</span></th><th>COI を確認した</th><th>投票から除く項目<br><span class="small">COI のため</span></th><th>除く理由</th></tr>
        ${adm.members.map((u) => `<tr data-id="${esc(u.id)}"><td class="nw">${esc(u.name)}</td><td>${esc(roleNames(u.roles))}</td><td>${u.accounts ? "登録あり" : '<span class="approve">登録前</span>'}</td><td>${esc(u.sr.join("、")) || "—"}</td>
          <td><label><input type="checkbox" class="cOk" ${u.confirmed ? "checked" : ""} ${live ? "disabled" : ""}> 確認した</label>${u.at ? ` <span class="small">${day(u.at)}</span>` : ""}</td>
          <td><details><summary>${u.exclude.length ? u.exclude.length + "項目" : "選ぶ"}</summary>${adm.etd.map((r) => `<div><label><input type="checkbox" class="cEx" value="${esc(r.cq)}" ${u.exclude.includes(r.cq) ? "checked" : ""} ${live ? "disabled" : ""}> ${esc(r.title)}</label></div>`).join("")}</details></td>
          <td><input class="cWhy" size="12" value="${esc(u.reason)}" ${live ? "disabled" : ""}></td></tr>`).join("")}</table></div>`;
      // 画面は、時系列に並べる(統括委員長の指摘 2026-12-07): 投票の準備(手順 1〜3。いま行う手順だけを開く)→ 投票 → 終了と集計 → 結果。その時点の作業だけを出す
      const nextN = adm ? adm.etd.filter((r) => r.next).length : 0, nConf = adm ? adm.members.filter((u) => u.confirmed).length : 0, nSub = adm ? adm.etd.filter((r) => r.next && r.rec && r.status === d.submitted).length : 0;
      const waitCoi = adm ? adm.blockers.some((x) => x.startsWith("投票者が")) || !nConf : false, waitEtd = adm ? adm.blockers.some((x) => x.startsWith("担当の委員が EtD を提出する CQ")) : false;
      const stepNow = waitCoi ? 1 : waitEtd ? 2 : 3;
      const det = (no, title, sum, body) => `<details class="step" data-step="${no}" ${stepNow === no ? "open" : ""}><summary>手順${no} ${title}(${sum})</summary>${body}</details>`;
      const prep = !adm || live || !adm.next_round ? "" : !nextN ? '<div class="card"><h3>運営(統括委員会)</h3><p>全ての CQ の推奨の強さが、成立しています。</p></div>'
        : `<div class="card"><h3>運営(統括委員会): 投票の準備(第${adm.next_round}回、${nextN}項目)</h3>
          <p class="small">手順 1 から順に行います。いま行う手順を、開いて表示しています。</p>${adm.blockers.map((x) => `<p class="note need">${esc(x)}</p>`).join("")}
          ${det(1, "COI の確認", `確認した委員 ${nConf}名`, `<p class="small">COI を確認した委員に印を付けます。印のある委員が、投票者になります。</p>${coiTable}<p><button id="coiSave">COI の確認を保存</button></p>`)}
          ${det(2, "EtD の提出の確認", `投票可能 ${nSub} / ${nextN}項目`, `<p class="small">担当の委員が「EtD・推奨」で「提出」を押した CQ が、投票可能です。橙の欄は、担当の委員が提出する CQ です。</p>${etdTable}`)}
          ${det(3, "投票の開始", adm.blockers.length ? "手順 1・2 の後に開始できます" : "開始できます", `<div class="row"><label><input type="checkbox" id="vChecked"> 対象の全ての CQ の、提出済みの EtD を確認した</label> <label class="small">締切(任意) <input id="vDl" type="date"></label>
              <button id="vOpen" class="primary" ${adm.blockers.length ? "disabled" : ""}>第${adm.next_round}回の投票を開始する</button></div>`)}</div>`;
      const closing = !(adm && live) ? "" : `<div class="card"><h3>運営(統括委員会): 投票の終了と集計(第${live.round}回、${live.items.length}項目)</h3>
          <p>投票済み ${live.voted} / ${live.voters}名。これから投票する委員: ${esc(adm.not_voted.join("、")) || "0名"}</p>
          <p class="small">終了は、統括委員会が行います。終了すると、ポータルが項目ごとに集計し、成立を判定します。</p><p><button id="vClose" class="approve">第${live.round}回を終了し、集計する</button></p></div>`;
      const over = adm && !live && !adm.next_round ? `<div class="card"><h3>運営(統括委員会)</h3><p>投票は、第${d.max_rounds}回まで終了しました。</p>${etdTable}</div>` : "";
      const ended = d.rounds.filter((r) => r.status === "終了" && r.items.every((it) => it.result));
      m.innerHTML = `<h2>推奨の投票</h2>
        <ol class="steps"><li>統括委員会が、委員の COI と、全ての CQ の EtD の提出(投票可能)を確認して、投票を開始する</li><li>投票者が、全ての CQ を 1回で投票する</li>
          <li>統括委員会が、投票を終了する。ポータルが、項目ごとに集計し、推奨の強さの成立を判定する</li><li>成立した強さが、<a href="#etd">EtD・推奨</a>に入る。不成立の項目は、統括委員会が次の回を開始する(最大${d.max_rounds}回)</li></ol>
        <p class="note">投票の対象は、推奨を作る CQ(${d.targets}項目)です。投票者は、統括委員会が COI を確認した、統括委員会と作成グループの委員です。</p>
        <p class="note">成立の条件(項目ごと): 参加した委員(1〜5 のどれかに投票した委員)が投票者の 75% 以上、かつ、最多の選択肢が、棄権を除いた票の 80% 以上。</p>
        <p class="note">${d.max_rounds}回目も不成立の項目は「推奨なし」です。</p>
        <div class="row">${manual("投票の手順", 6)}</div>
        ${prep}<div class="card"><h3>あなたの投票</h3>${myCard}</div>${closing}${over}
        ${ended.length ? `<div class="card"><h3>結果</h3><p class="small">選択肢: ${L.map(esc).join("、")}</p>${ended.map((r) => `<h4>第${r.round}回(${day(r.opened_at)}〜${day(r.closed_at)}。${r.items.length}項目、投票者 ${r.voters}名、投票済み ${r.voted}名)</h4>${resultHtml(r)}`).join("")}</div>` : ""}`;
      m.querySelectorAll("#vTable select[data-cq]").forEach((s) => s.addEventListener("change", () => { const o = {}; m.querySelectorAll("#vTable select[data-cq]").forEach((x) => { if (x.value) o[x.dataset.cq] = x.value; }); try { sessionStorage.setItem(keep, JSON.stringify(o)); } catch (e) { /* 残せないときは、画面の選択だけで進める */ } }));
      $("#vGo")?.addEventListener("click", async () => { const choices = {}; let rest = 0; m.querySelectorAll("#vTable select[data-cq]").forEach((x) => { if (x.value) choices[x.dataset.cq] = x.value; else rest += 1; });
        if (rest) return toast(`全ての項目を選んでください(残り ${rest}項目)`, true);
        if (!confirm(`${Object.keys(choices).length}項目を投票します。投票の後は、内容が確定します。`)) return;
        try { await api("/vote/cast", "POST", { round: live.round, choices }); try { sessionStorage.removeItem(keep); } catch (e) { /* 何もしない */ } toast("投票しました"); render(); } catch (e) { toast(e.message, true); } });
      $("#coiSave")?.addEventListener("click", async () => { const items = [...m.querySelectorAll("#coiTable tr[data-id]")].map((tr) => ({ id: tr.dataset.id, confirmed: tr.querySelector(".cOk").checked, exclude: [...tr.querySelectorAll(".cEx:checked")].map((x) => x.value), reason: tr.querySelector(".cWhy").value }));
        try { const r = await api("/vote/coi", "PUT", { items }); toast(`保存しました(COI を確認した委員 ${r.confirmed}名)`); render(); } catch (e) { toast(e.message, true); } });
      $("#vOpen")?.addEventListener("click", async () => { if (!$("#vChecked").checked) return toast("提出済みの EtD を確認し、確認の欄に印を付けてください", true);
        if (!confirm(`第${adm.next_round}回の投票を、${nextN}項目で開始します。`)) return;
        try { const r = await api("/vote/open", "POST", { deadline: $("#vDl").value, etd_checked: true }); toast(`投票を開始しました(${r.items}項目、投票者 ${r.voters}名)`); render(); } catch (e) { toast(e.message, true); } });
      $("#vClose")?.addEventListener("click", async () => { if (!confirm(`第${live.round}回を終了し、集計します(これから投票する委員 ${adm.not_voted.length}名)。`)) return;
        try { const r = await api("/vote/close", "POST", {}); toast(`集計しました(成立 ${r.passed}項目、次の回の対象 ${r.next}項目)`); render(); } catch (e) { toast(e.message, true); } });
    },

    async users(m) {
      const list = await api("/users"); const G = S.meta.groups.map((g) => [g, roleName(g)]); const so = (await api("/soron")).map((x) => [x.key, "総論" + x.label]);
      const cur = list.find((u) => u.id === S.editId); const day = (a) => esc((a.registered_at || "").slice(0, 10));
      const pres = (u, del) => (u.pre || []).map((a) => `<div data-pre="${esc(a.email)}">${esc(a.email)} ${tag("あらかじめ登録(アカウントの作成の前)", "")}${del ? ` <button data-delpre>登録を除く</button>` : ""}</div>`).join("");
      const accs = (u, del) => ((u.accounts || []).map((a) => `<div data-uid="${esc(a.uid)}">${esc(a.email)} ${day(a)} ${esc(a.registered_by || "")}${del ? ` <button data-del>登録を除く</button>` : ""}</div>`).join("") + pres(u, del)) || '<span class="muted">なし</span>';
      const form = cur ? `<div class="card" id="uForm" data-id="${esc(cur.id)}"><h3>委員の記録: ${esc(cur.name)}</h3><table><tr><th>氏名(表示用)</th><td><input class="uN" size="14" value="${esc(cur.name)}"></td></tr>
          <tr><th>役割</th><td>${pick("uR", G, cur.roles)}</td></tr><tr><th>変更できる CQ・FRQ</th><td>${pick("uC", cqItems(), cur.cqs)}</td></tr><tr><th>変更できる総論</th><td>${pick("uS", so, cur.soron)}</td></tr>
          <tr><th>登録されたアカウント</th><td>${accs(cur, true)}</td></tr>
          <tr><th>アカウントを登録する</th><td><input class="uE" placeholder="委員のメールアドレス(アカウントの作成の前でもよい)" size="40"></td></tr></table>
          <div class="row"><button class="approve" data-save>保存</button> <button data-cancel>やめる</button></div></div>` : "";
      const row = (u) => `<tr data-id="${esc(u.id)}"><td>${esc(u.name)}</td><td>${accs(u, false)}</td><td>${(u.roles || []).map((r) => tag(roleName(r), "")).join("")}</td><td>${esc(cqNames(u.cqs))}</td><td>${esc((u.soron || []).map((k) => "総論" + k.replace("_", "-")).join("、"))}</td><td class="nw"><button data-edit>変更</button></td></tr>`;
      const all = list.flatMap((u) => (u.accounts || []).map((a) => ({ ...a, name: u.name }))).sort((x, y) => (y.registered_at || "").localeCompare(x.registered_at || ""));
      m.innerHTML = `<h2>利用者</h2><p class="small">権限は、ここに設定した内容(役割、変更できる CQ・FRQ、変更できる総論)だけで決まる。氏名は、表示用。</p>
        <p class="small">委員は、初回のログインで、委員の一覧から氏名を選ぶと、その場で登録される。統括委員会は、後から確認し、誤った登録を「変更」から除く。</p>
        <p class="small">統括委員会が「変更」でメールアドレスをあらかじめ登録した委員は、Sign up の後の初回のログインで、その場で登録される。</p>
        <p class="small">委員の記録 ${list.length}件。アカウントの登録がある委員 ${list.filter((u) => (u.accounts || []).length).length}名。登録されたアカウント ${all.length}件。</p>
        <div class="card"><div class="row"><button id="seedBtn">初期データの作成(企画書の CQ・総論・委員の記録)</button></div></div>${form}
        <div class="card"><h3>登録されたアカウント(新しい順)</h3><table><tr><th>登録の日時</th><th>委員</th><th>メールアドレス</th><th>経緯</th></tr>
          ${all.map((a) => `<tr><td class="nw">${esc((a.registered_at || "").slice(0, 16).replace("T", " "))}</td><td>${esc(a.name)}</td><td>${esc(a.email)}</td><td>${esc(a.registered_by || "")}</td></tr>`).join("") || '<tr><td colspan="4" class="muted">なし</td></tr>'}</table></div>
        <table style="margin-top:12px"><tr><th>氏名</th><th>登録されたアカウント</th><th>役割</th><th>変更できる CQ・FRQ</th><th>変更できる総論</th><th></th></tr>${list.map(row).join("")}</table>`;
      $("#seedBtn")?.addEventListener("click", async () => { try { const r = await api("/admin/seed", "POST", {}); toast(`${r.created + (r.members || []).length}件を作成しました`); S.cqs = await api("/cq"); render(); } catch (e) { toast(e.message, true); } });
      m.querySelectorAll("button[data-edit]").forEach((b) => b.addEventListener("click", () => { S.editId = b.closest("tr").dataset.id; render(); }));
      m.querySelectorAll("button[data-cancel]").forEach((b) => b.addEventListener("click", () => { S.editId = ""; render(); }));
      m.querySelectorAll("button[data-save]").forEach((b) => b.addEventListener("click", async () => { const tr = $("#uForm"); const em = tr.querySelector(".uE").value.trim();
        const body = { id: tr.dataset.id, name: tr.querySelector(".uN").value, roles: picked(tr, "uR"), cqs: picked(tr, "uC"), soron: picked(tr, "uS") }; if (em) body.email = em;
        try { const r = await api("/users", "POST", body); S.editId = ""; toast(r.pre_added ? "メールアドレスを、あらかじめ登録しました。本人の Sign up の後に、その場で使えます" : em ? "保存して、アカウントを登録しました" : "保存しました"); render(); } catch (e) { toast(e.message, true); } }));
      m.querySelectorAll("button[data-delpre]").forEach((b) => b.addEventListener("click", async () => { const d = b.closest("div[data-pre]"); if (!confirm(`${cur.name} の記録から、あらかじめ登録したメールアドレス(${d.dataset.pre})を除きますか`)) return;
        try { await api(`/users/${encodeURIComponent(cur.id)}/pre/${encodeURIComponent(d.dataset.pre)}`, "DELETE"); toast("登録を除きました"); render(); } catch (e) { toast(e.message, true); } }));
      m.querySelectorAll("button[data-del]").forEach((b) => b.addEventListener("click", async () => { const d = b.closest("div[data-uid]"); if (!confirm(`${cur.name} の記録から、アカウント(${d.textContent.trim().split(" ")[0]})の登録を除きますか`)) return;
        try { await api(`/users/${encodeURIComponent(cur.id)}/${encodeURIComponent(d.dataset.uid)}`, "DELETE"); toast("登録を除きました"); render(); } catch (e) { toast(e.message, true); } }));
    },

    async scope(m) {
      const list = await api("/docs?kind=scope" + (isAdmin() ? "&missing=1" : ""));
      m.innerHTML = `<h2>Scope</h2><table><tr><th>文書</th><th>更新日</th><th></th></tr>${list.map((d) => `<tr><td>${esc(d.name.replace(/\.(docx|xlsx)$/, ""))}</td><td class="nw">${esc(d.updated)}</td><td class="nw">${docLinks(d)}</td></tr>`).join("") || '<tr><td colspan="3" class="muted">登録なし</td></tr>'}</table>`;
    },

    async docs(m) {
      const list = await api("/docs" + (isAdmin() ? "?missing=1" : ""));
      const have = list.filter((d) => d.available !== false), miss = list.filter((d) => d.available === false);
      m.innerHTML = `<h2>手順書</h2>
        ${have.length ? `<table><tr><th>手順書</th><th>対象</th><th>更新日</th><th></th></tr>${have.map((d) => `<tr><td>${esc(d.name.replace(/\.docx$/, ""))}</td><td>${esc(d.target)}</td><td class="nw">${esc(d.updated)}</td><td class="nw">${docLinks(d)}</td></tr>`).join("")}</table>` : '<p class="muted">登録されている手順書は 0件です。</p>'}
        ${miss.length ? `<div class="card"><h3>登録前の手順書</h3><p>${miss.map((x) => esc(x.name)).join("、")}</p><p class="small">./setup_portal.sh で登録する。</p></div>` : ""}`;
    },

    async view(m) {
      const q = Q(); const d = q.u ? await api("/update/view?" + new URLSearchParams({ unit: q.u })) : await api("/docs/view?" + new URLSearchParams(q.name ? { name: q.name } : { doc: q.doc || "" })); const hex = (c) => /^#[0-9a-f]{6}$/.test(c || "") ? c : "";
      const cell = (c) => c === null ? "" : `<td${c.rs ? ` rowspan="${Number(c.rs)}"` : ""}${c.cs ? ` colspan="${Number(c.cs)}"` : ""} class="${c.bd ? "bd" : ""}${c.b ? " b" : ""}${c.al ? " c" : ""}${(c.v || "").length <= 4 ? " s" : ""}"${hex(c.bg) ? ` style="background:${hex(c.bg)}"` : ""}>${esc(c.v || "")}</td>`;
      const sheet = (s) => { s.cols = s.cols.map((w) => Math.max(w, 7)); const sum = s.cols.reduce((a, b) => a + b, 0) || 1;   // 狭い列は、画面で読める幅にする
        return `${d.sheets.length > 1 ? `<h3>${esc(s.name)}</h3>` : ""}<table class="xl"><colgroup>${s.cols.map((w) => `<col style="width:${(w / sum * 100).toFixed(2)}%">`).join("")}</colgroup>${s.rows.map((r) => `<tr>${r.map(cell).join("")}</tr>`).join("")}</table>`; };
      const blocks = (B) => { let out = "", open = false;
        for (const b of B) { if (open && b.t !== "li") { out += "</ul>"; open = false; }
          if (b.t === "table") out += `<table class="doc">${b.rows.map((r, i) => `<tr>${r.map((c) => `<${i ? "td" : "th"}${c.cs ? ` colspan="${Number(c.cs)}"` : ""}${hex(c.bg) ? ` style="background:${hex(c.bg)}"` : ""}>${esc(c.v)}</${i ? "td" : "th"}>`).join("")}</tr>`).join("")}</table>`;
          else if (b.t === "li") { if (!open) { out += '<ul class="doc">'; open = true; } out += `<li>${esc(b.text)}</li>`; }
          else if (b.t === "title") out += `<h3 class="doctitle">${esc(b.text)}</h3>`;
          else if (/^h\d$/.test(b.t)) out += `<h${b.t === "h1" ? 3 : 4} data-h>${esc(b.text)}</h${b.t === "h1" ? 3 : 4}>`;
          else out += `<p class="doc${b.b ? " b" : ""}">${esc(b.text)}</p>`; }
        return out + (open ? "</ul>" : ""); };
      m.innerHTML = `<h2>${esc(d.name.replace(/\.(docx|xlsx)$/, ""))}</h2>
        <div class="row"><a href="#${q.u ? (q.u.startsWith("soron") ? "soron" : "etd?cq=" + esc(q.u.split("/")[1])) : d.target === "Scope" ? "scope" : "docs"}">${q.u ? "戻る" : "一覧に戻る"}</a>${q.u ? `<span class="small">${esc(d.source || "")}${d.at ? " " + esc(d.at) : ""}</span>` : ""}${d.drive ? `<a href="${esc(d.drive)}" target="_blank" rel="noopener">Google Drive で開く</a>` : ""}<a href="${esc(d.url)}">ダウンロード</a></div>
        <div class="card docview">${d.kind === "xlsx" ? d.sheets.map(sheet).join("") : blocks(d.blocks)}</div>`;
      if (q.h) setTimeout(() => [...m.querySelectorAll("[data-h]")].find((x) => x.textContent.includes(q.h))?.scrollIntoView(), 0);
    },

    async import(m) {
      // Word・Excel の取り込み(統括委員長の指示 2026-12-09)。受け取る → Word・Excel で直す → ファイルを選ぶ(ポータルが読み、記録する内容を表示する) → 記録する
      const q = Q(), cqid = q.cq || S.cqs[0]?.id, info = await api(`/import/${cqid}`);
      const KIND = { screening: ["① ② スクリーニングの判定", "判定用の一覧(Excel)", "screening", "① ② スクリーニング・流れ図"], sr5: ["③ SR-5 個別研究評価", "SR-5 の様式(Excel)", "f45", "③ SR-5 個別研究評価"],
                     sr8: ["④ SR-8 エビデンス総体", "SR-8 の様式(Excel)", "sr8", "④ SR-8 エビデンス総体"], etd: ["⑤ 推奨文・解説", "Update版(Word)", "etd", "⑤ EtD・推奨"] };
      const b64 = (file) => new Promise((ok, ng) => { const fr = new FileReader(); fr.onload = () => ok(String(fr.result).split(",")[1] || ""); fr.onerror = () => ng(new Error("ファイルの読み込みに失敗しました")); fr.readAsDataURL(file); });
      m.innerHTML = `<h2>Word・Excel の取り込み</h2>
        <div class="row">CQ ${cqSelect(cqid, "cqSel")} ${info.proxy ? `登録する委員 <select id="impWho"><option value="">${esc(info.me.name)}(自分)</option>${info.members.map((x) => `<option value="${esc(x.id)}" ${x.id === q.member ? "selected" : ""}>${esc(x.name)}</option>`).join("")}</select>` : ""} ${manual("5. Word・Excel で作業するとき", "操作マニュアル")}</div>
        <ol class="steps"><li>「受け取る」で、ファイルを受け取る。Word・Excel で直して、保存する</li><li>「直したファイル」で、保存したファイルを選ぶ。ポータルが読んだ内容を、下に表示する</li><li>表示された内容を確かめて、「記録する」を押す</li></ol>
        ${info.proxy ? '<p class="small">統括委員会は、委員から受け取ったファイルを、「登録する委員」で選んだ委員の記録として登録できる(代行)。</p>' : ""}
        <table id="impTable"><tr><th>作業</th><th>受け取るファイル</th><th>直したファイル</th></tr>
          ${info.kinds.map(([k]) => `<tr><td>${KIND[k][0]}</td><td><button data-get="${k}">${KIND[k][1]}を受け取る</button></td><td><input type="file" data-put="${k}" accept="${k === "etd" ? ".docx" : ".xlsx"}">${k === "etd" && info.update ? ' <button data-upd="etd">共有ドライブで編集された版を読む</button>' : ""}</td></tr>`).join("")}</table>
        <div id="impRes"></div>`;
      const who = () => $("#impWho")?.value || "", sent = (x) => (who() ? { ...x, member: who() } : x), box = $("#impRes");
      $("#cqSel").addEventListener("change", () => go("import", { cq: $("#cqSel").value }));
      m.querySelectorAll("button[data-get]").forEach((b) => b.addEventListener("click", async () => { b.disabled = true;
        try { const r = await api(`/import/${cqid}/file`, "POST", sent({ kind: b.dataset.get })); window.open(r.url, "_blank"); toast(`${r.member.name} のファイルを用意しました: ${r.name}`); } catch (e) { toast(e.message, true); } b.disabled = false; }));
      const show = (kind, r) => { const nSave = r.ops.filter((o) => o.changed > 0).length, count = (mode) => (mode === "save" && kind === "sr5" ? nSave : r.ops.length), unit = kind === "sr8" ? "アウトカム" : kind === "etd" ? "項目" : kind === "screening" ? "判定" : "行";
        box.innerHTML = `<div class="card" id="impCard"><h3>読んだ内容: ${esc(r.label)}</h3>
          <p>ファイル: <b>${esc(r.name)}</b>　記録する委員: <b>${esc(r.member.name)}</b>${r.proxy ? `(代行。操作する人: ${esc(S.me.name)})` : ""}</p>
          ${r.note ? `<p class="note" id="impNote">${esc(r.note)}</p>` : ""}
          ${r.problems.length ? `<div class="note need" id="impProblems"><b>直す箇所(${r.problems.length}件)</b>: 下の行は、ファイルを直して、もう一度選ぶと、記録の対象になる。<ul>${r.problems.slice(0, 200).map((t) => `<li>${esc(t)}</li>`).join("")}</ul></div>` : ""}
          ${r.rows.length ? `<table id="impRows"><tr><th>対象</th><th>記録する内容</th></tr>${r.rows.map((x) => `<tr><td>${x.group ? esc(x.group) + "<br>" : ""}${esc(x.label)}</td><td>${x.skip ? `<span class="tag">${esc(x.skip)}</span> ` : ""}${x.changes.length ? x.changes.map(esc).join("<br>") : x.skip ? "" : "いまの内容と同じ(直した欄は 0件)"}</td></tr>`).join("")}</table>` : ""}
          <div class="row" id="impModes">${r.modes.map(([mode, label]) => `<button class="primary" data-mode="${esc(mode)}" ${count(mode) ? "" : "disabled"}>${esc(label)}(${count(mode)}${unit})</button>`).join(" ")}</div><div id="impDone"></div></div>`;
        box.querySelectorAll("button[data-mode]").forEach((b) => b.addEventListener("click", async () => { const mode = b.dataset.mode, ops = mode === "save" && kind === "sr5" ? r.ops.filter((o) => o.changed > 0) : r.ops, out = [];
          box.querySelectorAll("button[data-mode]").forEach((x) => { x.disabled = true; });
          try { for (let i = 0; i < ops.length; i += 50) { const w = await api(`/import/${cqid}/write`, "POST", sent({ kind, mode, name: r.name, ops: ops.slice(i, i + 50) })); out.push(...w.results); $("#impDone").textContent = `記録中: ${out.length} / ${ops.length}`; } }
          catch (e) { toast(e.message, true); }
          const okN = out.filter((x) => x.ok).length, ng = out.filter((x) => !x.ok), last = {}; out.forEach((x) => { if (x.ok) last[x.msg] = (last[x.msg] || 0) + 1; });
          $("#impDone").innerHTML = `<div class="note ok" id="impOk"><b>${okN}${unit}を、${esc(r.member.name)} の記録として記録しました</b>(${Object.entries(last).map(([k, v]) => `${esc(k)} ${v}`).join("、") || "0"})。記録は、<a href="#${KIND[kind][2]}?cq=${esc(cqid)}">${KIND[kind][3]}</a> の画面と、作成経過の記録にあります。</div>
            ${ng.length ? `<div class="note need" id="impNg"><b>記録を見送った行(${ng.length}件)</b><ul>${ng.slice(0, 100).map((x) => `<li>${esc(x.key)}: ${esc(x.msg)}</li>`).join("")}</ul></div>` : ""}`; })); };
      const read = async (kind, body, el) => { box.innerHTML = '<p class="muted">ファイルを読んでいます。</p>';
        try { show(kind, await api(`/import/${cqid}/read`, "POST", sent({ kind, ...body }))); } catch (e) { box.innerHTML = `<p class="note need">${esc(e.message)}</p>`; } if (el) el.value = ""; };
      m.querySelectorAll("input[data-put]").forEach((el) => el.addEventListener("change", async () => { const f = el.files[0]; if (!f) return; if (f.size > 3500000) { el.value = ""; return toast("3.5MB までのファイルを選んでください", true); } await read(el.dataset.put, { name: f.name, data: await b64(f) }, el); }));
      m.querySelector("button[data-upd]")?.addEventListener("click", () => read("etd", { source: "update" }));
      $("#impWho")?.addEventListener("change", () => { box.innerHTML = ""; });
    },
    // 作成経過の記録: 区分ごとに、新しい順に 100件ずつ表示する(統括委員長の指摘 2026-12-11「作成経過の記録はながすぎない？」。以前は、全ての記録を 1つの表に出していた)
    async audit(m) {
      const q = Q(), view = ["work", "other", "all"].includes(q.view) ? q.view : "work", word = q.q || "", off = Math.max(0, parseInt(q.offset || "0", 10) || 0);
      const d = await api("/audit?" + new URLSearchParams({ view, q: word, offset: off })), last = Math.min(d.total, off + d.rows.length);
      const tab = (v, ja) => `<button class="tag ${v === view ? "run" : ""}" data-view="${v}">${ja} ${d.counts[v]}件</button>`;
      m.innerHTML = `<h2>作成経過の記録</h2>
        <p class="small">誰が、いつ、何をしたかの記録です(追記のみ)。新しい順に、${d.limit}件ずつ表示します。</p>
        <div class="row" id="audTabs">${tab("work", "委員の作業と決定")}${tab("other", "そのほかの記録")}${tab("all", "全て")}</div>
        <p class="small">委員の作業と決定: 判定、承認、提出、投票、登録、協議の結論。</p>
        <p class="small">そのほかの記録: 設定による登録、AI下書きの作成、PDF の用意と閲覧、ファイルの出力、お知らせの送信の記録、共有ドライブへの転送。</p>
        <div class="row"><label>探す語(氏名、項目の名称、PMID、操作、日付) <input id="audQ" size="30" value="${esc(word)}"></label><button id="audFind">探す</button>${word ? '<button id="audClear">語を消す</button>' : ""}</div>
        <p id="audCount">${d.total ? `${d.total}件のうち、${off + 1}〜${last}件目を表示しています。` : "この条件の記録は 0件です。"}</p>
        ${auditTable(d.rows)}
        <div class="row">${off > 0 ? `<button id="audPrev">前の ${d.limit}件</button>` : ""}${last < d.total ? `<button id="audNext">次の ${d.limit}件</button>` : ""}</div>`;
      const to = (x) => go("audit", { view, ...(word ? { q: word } : {}), ...x });
      m.querySelectorAll("#audTabs button").forEach((b) => b.addEventListener("click", () => to({ view: b.dataset.view })));
      const find = () => { const w = $("#audQ").value.trim(); go("audit", { view, ...(w ? { q: w } : {}) }); };
      $("#audFind").addEventListener("click", find); $("#audQ").addEventListener("keydown", (ev) => { if (ev.key === "Enter") find(); });
      $("#audClear")?.addEventListener("click", () => go("audit", { view }));
      $("#audPrev")?.addEventListener("click", () => to({ offset: Math.max(0, off - d.limit) })); $("#audNext")?.addEventListener("click", () => to({ offset: off + d.limit }));
    },
    // お知らせの送信(統括委員会。統括委員長の決定 2026-12-11: ポータルは、メールを送らない。統括委員長が、相手ごとの宛先・件名・本文を確かめ、自分のメールソフトから送る)
    async notify(m) {
      const d = await api("/admin/mail"); const wait = d.rows.filter((r) => r.pending), sent = d.rows.filter((r) => r.last_mail_at).sort((a, b) => b.last_mail_at.localeCompare(a.last_mail_at));
      const when = (t) => esc(String(t || "").slice(0, 16).replace("T", " ")); S.mailN = wait.length;
      const mailto = (r) => "mailto:" + r.to.map((a) => encodeURIComponent(a).replace(/%40/g, "@")).join(",") + "?subject=" + encodeURIComponent(r.pending.subject) + "&body=" + encodeURIComponent(r.pending.text.replace(/\r?\n/g, "\r\n"));
      m.innerHTML = `<h2>お知らせの送信</h2><p class="small">統括委員長が、委員にメールで知らせる内容の一覧です。ポータルは、1時間ごとに、記録から、この一覧を作ります。</p>
        <p class="small">「メールを作る」を押すと、メールソフトが、宛先・件名・本文の入った状態で開きます。送信の後に、「送信済みにする」を押してください。</p>
        <p class="small" id="mailSum">一覧の作成 ${when((d.last || {}).at) || "の記録なし"}。知らせる相手 ${wait.length}名。アカウントの登録がある委員 ${d.with_account} / ${d.members}名。</p>
        <div class="row"><button id="mailRun">一覧を作り直す</button></div>
        ${wait.map((r) => `<div class="card mailcard" data-id="${esc(r.id)}"><h3>${esc(r.name)} 先生(${r.pending.n}件。作成 ${when(r.pending.at)})</h3>
          <table><tr><th>宛先</th><td class="mTo">${esc(r.to.join(", "))}</td><td class="nw"><button data-copy="to">宛先を写す</button></td></tr>
          <tr><th>件名</th><td class="mSub">${esc(r.pending.subject)}</td><td class="nw"><button data-copy="subject">件名を写す</button></td></tr>
          <tr><th>本文</th><td><pre class="mailtext">${esc(r.pending.text)}</pre></td><td class="nw"><button data-copy="text">本文を写す</button></td></tr></table>
          <div class="row"><a class="mailbtn" href="${esc(mailto(r))}">メールを作る</a> <button class="approve" data-sent>送信済みにする</button></div></div>`).join("") || '<div class="card"><p class="muted">知らせる相手は、0名です。</p></div>'}
        <div class="card"><h3>送信の記録</h3>${sent.length ? `<table><tr><th>委員</th><th>直近の記録の日時</th><th>件名</th><th>記録した人</th><th>回数</th></tr>
          ${sent.map((r) => `<tr><td>${esc(r.name)}</td><td class="nw">${when(r.last_mail_at)}</td><td>${esc(r.last_subject)}</td><td>${esc(r.last_by)}</td><td class="num">${r.mails}</td></tr>`).join("")}</table>` : '<p class="muted">送信の記録は、0件です。</p>'}</div>`;
      const row = (el) => wait.find((r) => r.id === el.closest("[data-id]").dataset.id);
      m.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", async () => { const r = row(b), k = b.dataset.copy;
        try { await navigator.clipboard.writeText(k === "to" ? r.to.join(", ") : r.pending[k]); toast({ to: "宛先", subject: "件名", text: "本文" }[k] + "を写しました。メールソフトに貼り付けてください"); } catch (e) { toast("写す操作に失敗しました。文字を選んで、コピーしてください", true); } }));
      m.querySelectorAll("[data-sent]").forEach((b) => b.addEventListener("click", async () => { const r = row(b); b.disabled = true;
        try { await api("/admin/mail/sent", "POST", { member: r.id, at: r.pending.at }); toast(`${r.name} 先生への送信を、記録しました`); S.noticeAt = 0; render(); } catch (e) { b.disabled = false; toast(e.message, true); if (e.status === 409) render(); } }));
      $("#mailRun").addEventListener("click", async (ev) => { const b = ev.target, before = (d.last || {}).at || ""; b.disabled = true;
        try { const r = await api("/admin/mail/run", "POST", {});
          if (r.status === "開始" || r.status === "実行中") { toast("一覧を作り直しています。終わると、この画面が新しくなります");   // 本番では、ポータルが裏で作る(1時間ごとの作成と重なったときは、その作成)。作成の日時が変わるまで、5秒ごとに確かめる(最長 3分)
            for (let i = 0; i < 36; i++) { await new Promise((ok) => setTimeout(ok, 5000)); if ((location.hash || "").slice(1).split("?")[0] !== "notify") return; const x = await api("/admin/mail"); if ((x.last || {}).at && x.last.at !== before) break; } }
          S.noticeAt = 0; render(); } catch (e) { b.disabled = false; toast(e.message, true); } });
    },
  };

  // メニューの「ホーム」の横に、協議の依頼の件数を、赤で出す(どの画面を開いていても、気づけるように。統括委員長の指摘 2026-12-10)
  async function badge() { try { if (!S.noticeAt || Date.now() - S.noticeAt > 60000) { S.noticeAt = Date.now(); const x = await api("/notices"); S.noticeN = (x.notices || []).length; S.mailN = x.mail_wait || 0; }
    const el = $("#navNotice"); if (el) el.innerHTML = S.noticeN ? `<span class="navn" title="協議の依頼(2名の内容・判定が違うもの)">協議 ${S.noticeN}</span>` : "";
    const ml = $("#navMail"); if (ml) ml.innerHTML = S.mailN ? `<span class="navn" title="統括委員長が、メールで知らせる相手">${S.mailN}名</span>` : ""; } catch (e) { /* 件数の表示だけ */ } }
  async function render() {
    const page = (location.hash || "#scope").slice(1).split("?")[0];
    document.querySelectorAll(".side a").forEach((a) => a.classList.toggle("active", a.dataset.page === page));
    const m = $("#main"); m.innerHTML = '<p class="muted">読み込み中…</p>';
    const sr = can("統括委員会", "事務局", "SR委員長", "SR委員", "作成グループ");
    try { if (!S.cqs.length && sr) S.cqs = await api("/cq");   // 総説執筆者・外部評価委員だけの利用者は、CQ の一覧を読まない(SR の流れを利用できないため、読むと全ての画面が表示できなくなる)
      if (!sr && ["cq", "search", "screening", "papers", "f45", "sr8", "etd", "vote", "import"].includes(page)) throw new Error("この画面は、SR の流れの画面です。SR委員、SR委員長、作成グループ、統括委員会の役割で開けます");
      const sv = S.saved && S.saved.page === page ? S.saved : null; S.saved = null; S.savedId = sv ? sv.id : "";
      await (pages[page] || pages.dashboard)(m);
      badge();
      if (sv) { const n = document.createElement("div"); n.className = "note ok"; n.id = "savedNote"; n.innerHTML = sv.html; const h = m.querySelector("h2"); if (h) h.after(n); else m.prepend(n); }
      // 幅の広い表は、画面全体ではなく表の枠の中で横に送る
      m.querySelectorAll("table").forEach((t) => { if (!t.parentElement.classList.contains("scroll")) { const w = document.createElement("div"); w.className = "scroll"; t.replaceWith(w); w.appendChild(t); } });
    } catch (e) { m.innerHTML = `<p class="note need">${esc(e.message)}</p>`; }
  }

  // ---------- 役割のないログイン: アカウントの登録(初回のログインで、氏名を選ぶ。申請と承認の操作は、ない) ----------
  async function showGate(member) {
    const r = await api("/access/register", "POST", member ? { member } : {}); const again = sessionStorage.getItem("relogin") === "1", box = $("#gateBody");
    if (r.registered && !again) { sessionStorage.setItem("relogin", "1"); return login(); }   // 委員の記録に登録された。役割の付いたログインを取り直す(自動では 1回だけ)
    $("#gate").classList.remove("hidden");
    if (r.registered) box.innerHTML = `<p>${esc(r.name)}のアカウントとして登録しました。もう一度、ログインしてください。</p><p><button id="gateIn" class="primary">ログイン</button> <button id="gateOut">ログアウト</button></p>`;
    else if (r.revoked) box.innerHTML = `<p class="note need">このアカウント(${esc(r.email)})は、登録を除かれています。統括委員長に連絡してください。</p><p><button id="gateOut">ログアウト</button></p>`;
    else { box.innerHTML = `<p>${esc(r.email)}<br>委員の一覧から、このアカウントを使う委員の氏名を選び、「登録する」を押してください。</p>
      <div class="row"><label>氏名 <select id="gMember"><option value="">(選んでください)</option>${(r.members || []).map((x) => `<option value="${esc(x.id)}">${esc(x.name)}</option>`).join("")}</select></label></div>
      <p class="small">氏名の登録を直すとき(別の氏名を選んだ、一覧の氏名を確認したい)は、統括委員長に連絡してください。</p>
      <p><button id="gateReg" class="primary">登録する</button> <button id="gateOut">ログアウト</button></p>`;
      $("#gateReg").addEventListener("click", async () => { const v = $("#gMember").value; if (!v) return toast("氏名を選んでください", true); try { sessionStorage.removeItem("relogin"); await showGate(v); } catch (e) { toast(e.message, true); } }); }
    $("#gateIn")?.addEventListener("click", login); $("#gateOut").addEventListener("click", logout);
  }

  async function boot() {
    const code = new URLSearchParams(location.search).get("code");
    $("#loginBtn").addEventListener("click", login);
    if (code) { try { await exchange(code); } catch (e) { $("#login").classList.remove("hidden"); return bootFail("ログインの確認", e); } }
    const t = sessionStorage.getItem("id_token");
    if (!t || !tokenValid(t)) { sessionStorage.removeItem("id_token"); $("#login").classList.remove("hidden"); return; }
    S.token = t;
    try { S.me = await api("/me"); } catch (e) { return bootFail("利用者の確認", e); }
    if (!S.me.groups.length) { try { return await showGate(); } catch (e) { return bootFail("アカウントの登録の確認", e); } }
    sessionStorage.removeItem("relogin");
    try { S.meta = await api("/meta"); } catch (e) { return bootFail("設定の取得", e); }
    $("#meName").textContent = S.me.name || S.me.email; $("#meGroups").textContent = roleNames(S.me.groups) || "(役割なし)";
    $("#logoutBtn").addEventListener("click", logout);
    // 表示する流れ: SR(担当委員・SR委員長・作成グループ・統括・事務局)、総説(総説執筆者・統括・事務局)、事務局(統括・事務局)
    const showSr = can("統括委員会", "事務局", "SR委員長", "SR委員", "作成グループ"), showSoron = can("統括委員会", "事務局", "総説執筆者"), showAdmin = isAdmin();
    document.querySelector('.navsec[data-flow="sr"]').classList.toggle("hidden", !showSr);
    document.querySelector('.navsec[data-flow="soron"]').classList.toggle("hidden", !showSoron);
    document.querySelector('.navsec[data-flow="admin"]').classList.toggle("hidden", !showAdmin);
    document.querySelector('a[data-page="vote"]').classList.toggle("hidden", !can("統括委員会", "作成グループ", "事務局"));   // 投票者・運営だけ
    $("#app").classList.remove("hidden");
    window.addEventListener("hashchange", render); render();
  }
  boot();
})();
