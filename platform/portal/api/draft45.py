"""SR-5(評価シート 介入研究)の下書き。Bedrock(Claude)に、Method と Result の段落(ID付き。PDF の登録の前は、抄録の段落)だけを渡し、15項目の 0/-1/-2 と、根拠の段落IDを返させる。
下書きは委員2名の独立した判定の出発点であり、確定値ではない(Minds 2020、統括委員長の決定)。
バイアスリスクと非直接性の判定の指示文は、LLM_ROB(統括委員長が 2026-12-03 に提供)の指示文を使う(rob_criteria.json。統括委員長の指示 2026-12-03:「学生のROBシステムプロンプトは取り込んでみてください」)。"""
import json, os, re
import boto3

MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "")   # 環境変数での指定(省略可)。通常は、setup_portal.sh が、利用できるモデルを実際に呼んで確かめ、ポータルに記録したものを使う(configure)
_CFG = {"model": MODEL_ID, "mode": "A"}
MODES = ("A", "B")   # A: temperature 0 を指定する。B: temperature を指定せず、応答の長さの上限を 4倍にする(temperature の指定を受け付けないモデル用。応答の前に推論を出力するため、上限に余裕を持たせる)


class Truncated(RuntimeError): pass


def configure(model, mode="A"):
    """AI の下書きに使うモデル(Bedrock のモデル ID または推論プロファイル ID)と、呼び出しの形を設定する。"""
    _CFG["model"] = str(model or ""); _CFG["mode"] = mode if mode in MODES else "A"


def model_id(): return _CFG["model"]


def converse(system, prompt, max_tokens, model_id=None, mode=None, region=None, read_timeout=None):
    """Bedrock の Converse API を 1回呼び、応答の本文(文字列)を返す。応答が上限の長さで途切れたときは、エラーにする(途中までの応答を、結果として扱わない)。"""
    from botocore.config import Config
    mid = model_id or _CFG["model"]; mode = mode or _CFG["mode"]; read_timeout = read_timeout or _CFG.get("read_timeout") or 240   # 待ち時間の指定がないときは、設定の値(書類の用意の間は短くする)。なければ 240秒
    if not mid: raise RuntimeError("AI のモデルが、ポータルに記録されていません(setup_portal.sh が、利用できるモデルを確かめて記録します)")
    cfg = {"maxTokens": max_tokens, "temperature": 0} if mode == "A" else {"maxTokens": max_tokens * 4}
    client = boto3.client("bedrock-runtime", **({"region_name": region} if region else {}), config=Config(read_timeout=read_timeout, connect_timeout=10, retries={"max_attempts": 2, "mode": "adaptive"}))   # 応答を待つ時間と再試行の合計を、関数の実行時間の上限(300秒)より短くする
    resp = client.converse(modelId=mid, system=[{"text": system}], messages=[{"role": "user", "content": [{"text": prompt}]}], inferenceConfig=cfg)
    if resp.get("stopReason") == "max_tokens": raise Truncated("AI の応答が、長さの上限で途切れました")
    return "".join(b.get("text", "") for b in resp["output"]["message"]["content"] if isinstance(b, dict))


def _json(text):
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


REPAIR = "書式の修復 1"   # 下書きの作り方の版(書式の修復)。変えると、以前に「下書きを作れなかった」文献を、もう一度試みる
REPAIR_SYSTEM = "あなたは、JSON の書式の誤りだけを直す。値(文、数、ID)は、変えない。"


def _ask_json(system, prompt, max_tokens, model_id=None):
    """AI を呼び、応答を JSON として読む。JSON として読めないとき(例: 引用した文の中の二重引用符、区切りの抜け)は、その応答の書式だけを、AI に 1回直させる。
    直した応答も読めないときは、エラーにする(2026-12-04 の実行で、2件の文献の SR-5 の下書きが、この理由で作れなかった)。"""
    text = converse(system, prompt, max_tokens, model_id)
    try: return _json(text)
    except json.JSONDecodeError as e:
        fix = ("次の文字列は、JSON として読めない(" + str(e) + ")。値(文、数、ID)を変えずに、書式の誤りだけを直し、正しい JSON だけを出力する。"
               "文字列の値の中の二重引用符は、\\\" と書く。\n\n" + text)
        return _json(converse(REPAIR_SYSTEM, fix, max_tokens, model_id))
ITEM_KEYS = ["randomization", "concealment", "blinding_participants", "blinding_assessors", "itt", "incomplete_outcome", "selective_reporting", "early_stopping", "other_bias", "bias_summary",
             "ind_population", "ind_intervention", "ind_comparator", "ind_outcome", "ind_summary"]
ITEM_JA = dict(zip(ITEM_KEYS, ["ランダム化", "コンシールメント", "盲検化(参加者・医療提供者)", "盲検化(アウトカム評価者)", "ITT", "アウトカム不完全報告", "選択的アウトカム報告", "早期試験中止", "その他のバイアス", "バイアスリスク まとめ",
                               "非直接性 対象", "非直接性 介入", "非直接性 対照", "非直接性 アウトカム", "非直接性 まとめ"]))
CHEMO_CLASSES = ["白金製剤", "タキサン系", "ビンカアルカロイド", "ボルテゾミブ等", "混在", "不明"]

# ---------- LLM_ROB の指示文(バイアスリスクと非直接性の判定) ----------
# rob_criteria.json は、LLM_ROB の rob_assess_v2.py(minds2017 版)から、platform/minds/build_rob_criteria.py が取り出したもの。
# 運動の介入・がんサバイバーを例にした文は、取り出しの時に除いてある(統括委員長の指示 2026-12-03:「判定基準の中に、運動介入やがんサバイバーを例にした文は全てのぞいて」)。ほかの文は、原文のまま。
# ポータルでの読み替えは、次の 4点だけ:
#  1. LLM_ROB は、1回の呼び出しで 1項目を判定する。ポータルは、1回の呼び出しで全項目を判定する(論文×アウトカムごとに 1回)。
#     このため、システムプロンプトの冒頭の「指定された1つの…項目のみを判定します」の文と、非直接性の原則 3「判定するのは指定された1項目のみである。」は、使わない。
#  2. 盲検化の 2項目は、値の基準を、統括委員長の規則(二重盲検=0、単盲検=-1、非盲検=-1、記載なし=-1。-2 は使わない)に置き換える(LLM_ROB の基準は、非盲検で 0 や -2 になる場合がある)。定義と論点は、LLM_ROB のまま使う。
#  3. 判定例(few-shot)は、使わない(運動の介入の例であり、取り出していない)。
#  4. 出力は、ポータルの形(JSON。根拠の段落 ID と原文の引用)のままにする。まとめの 2項目は、LLM_ROB ではプログラムが計算するが、ポータルでは、これまでどおり AI が下書きする。
ROB = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "rob_criteria.json"), encoding="utf-8"))
CRITERIA = "LLM_ROB minds2017 r2"   # SR-5 の下書きの判定基準の版(r2: 運動の介入・がんサバイバーを例にした文を除いた版)。下書きの記録に付ける。版が変わったときは、以前の版で作った下書きを、書類の用意(setup_portal.sh)が作り直す
BLINDING = ("blinding_participants", "blinding_assessors")
BLINDING_RULE = "二重盲検=0、単盲検=-1、非盲検(オープンラベル)=-1、記載がない=-1 とし、-2 は使わない(統括委員長の決定)"


def _from(text, mark):
    return text[text.index(mark):].strip()


SYSTEM_ROB = ("【バイアスリスクの 9項目の判定】\n" + _from(ROB["system_bias"], "【判定の基準】") + "\n\n【非直接性の 4項目の判定】\n"
              + _from(ROB["system_indirectness"], "非直接性とは").replace("\n3. 判定するのは指定された1項目のみである。", ""))
SYSTEM = ("あなたは診療ガイドライン(Minds診療ガイドライン作成マニュアル2020)の系統的レビュー担当の補助です。"
          "渡された論文本文の段落(主にMethodとResult。各段落にIDがある)だけを根拠に、Minds様式『4-5 評価シート 介入研究』の各項目を 0(低リスク)/-1(中・疑い)/-2(高リスク)で評価し、指定のJSONのみを返してください。"
          "本文に書かれていないことは推測しません。評価の最終判断は人間の評価者2名が行います。\n\n" + SYSTEM_ROB)


def criteria_text():
    """項目ごとの判定基準(LLM_ROB の項目ごとの指示文)。盲検化の 2項目は、値の基準を、統括委員長の規則にする(LLM_ROB の値の基準は、取り出していない)。まとめの 2項目には、基準の文がない。"""
    out = []
    for k in ITEM_KEYS:
        s = ROB["items"].get(k)
        if not s: continue
        p = [f"■ {k}: {ITEM_JA[k]}" + (f"({s['d']})" if s["d"] else "") + f"\n{s['ja']}", f"定義: {s['definition']}", f"評価の単位: {ROB['unit']['outcome' if s['outcome_dependent'] else 'study']}",
             ROB["steps_header"] + ":\n" + "\n".join("  " + x for x in s["steps"])]
        if k in BLINDING: p.append(f"値: {BLINDING_RULE}。この項目は、上の定義と論点で記載を確かめ、値は、この規則で決める。")
        else: p += [f"該当する記載が論文にない場合: {s['absent_evidence']}", "スコアと判定基準:\n" + "\n".join(f"  {a}: {b}" for a, b in s["scoring"].items())]
        out.append("\n".join(p))
    return "\n\n".join(out)


PROMPT = """CQ: {cq_title}
対象(P): {population}
介入(I): {intervention}
評価対象アウトカム: {outcome}

評価の基準(Minds 4-5):
- 各項目は 0=低リスク / -1=中・疑い / -2=高リスク。値は、下の「項目ごとの判定基準」で決める。
- 盲検化の2項目(参加者・医療提供者、アウトカム評価者)は、二重盲検=0、単盲検=-1、非盲検(オープンラベル)=-1、記載がない=-1 とし、-2 は使わない(統括委員長の決定)。
- 非直接性の対象では、化学療法の種類(白金製剤/タキサン系 等)とがん種が本CQの対象と一致するかを評価する。
- 非RCTの場合、ランダム化・コンシールメントは null とし、デザインを書く。

判定の手順(各項目で同じ):
1. 段落から、その項目に該当する記載を探し、段落IDを evidence に入れ、原文を quote に短く写す。引用できない記載を根拠にしない。
2. 値は、「項目ごとの判定基準」の「スコアと判定基準」と「該当する記載が論文にない場合」で決める。該当する記載がないときは、quote に「記載なし」と書く。
3. 非直接性は、本CQのP(がん種・化学療法の種類)・I・C・Oと、本文の記載を1つずつ比べる。

測定尺度・人数・効果(本文から写す。計算や推測で作らない):
- study.instrument = このアウトカムを測った尺度の名称と、判定の基準(例: CTCAE の Grade 2 以上、FACT-NTX の得点)。
- アウトカムが「CIPN」の場合は、CIPN の症状の有無で数える(統括委員長の決定)。counts は、群ごとの「症状ありの人数(num)/ 解析対象の人数(den)」。
- 本文に人数の記載がなければ counts は null のままにする。本文が得点(連続量)だけを報告している場合も null とし、effect に本文の値を入れる。
- effect は、本文に記載された効果の指標と値、95%信頼区間だけを入れる。記載がなければ null。
- numbers.evidence に、測定尺度・人数・効果を読み取った段落IDを入れ、numbers.quote に原文を短く写す。

JSONを1つだけ返す:
{{
  "design": "RCT | non_RCT | other",
  "study": {{"cancer": "がん種", "chemo_drugs": "化学療法の薬剤名(本文のまま)", "chemo_class": "{chemo_classes} のいずれか", "n_total": 数値またはnull, "n_int": 数値またはnull,
             "intervention_detail": "介入の内容", "comparator_detail": "対照の内容", "followup": "評価時点", "instrument": "このアウトカムの測定尺度"}},
  "items": {{ {item_fields} }},
  "counts": {{"ctrl_den": null, "ctrl_num": null, "int_den": null, "int_num": null}},
  "effect": {{"measure": "RR|OR|HR|MD|SMD|null", "value": null, "ci_low": null, "ci_high": null}},
  "numbers": {{"evidence": ["段落ID"], "quote": "人数・効果の原文の短い引用または「記載なし」"}}
}}
items の各値は {{"v": 0|-1|-2|null, "evidence": ["段落ID"], "quote": "原文の短い引用または「記載なし」"}}

--- 項目ごとの判定基準 ---
{criteria}

--- 論文本文の段落 ---
{paras}
"""


def draft(cq_title, population, intervention, outcome, paras, model_id=None):
    item_fields = ", ".join(f'"{k}": {{"v": null, "evidence": [], "quote": ""}}' for k in ITEM_KEYS)
    body = "\n".join(f"[{p['id']}] ({p['section']}, p.{p['page']}) {p['text']}" for p in paras)
    prompt = PROMPT.format(cq_title=cq_title, population=population or "がん薬物療法に伴う末梢神経障害のあるがん患者、またはそのリスクのあるがん患者", intervention=intervention, outcome=outcome,
                           chemo_classes="/".join(CHEMO_CLASSES), item_fields=item_fields, criteria=criteria_text(), paras=body)
    return normalize(_ask_json(SYSTEM, prompt, 4000, model_id), paras)


def normalize(out, paras):
    """LLM の出力を検査する。存在しない段落IDを捨て、判定値を 0/-1/-2/None に限り、盲検化の -2 を -1 に直す"""
    valid = {p["id"] for p in paras}
    items = {}
    for k in ITEM_KEYS:
        it = (out.get("items") or {}).get(k) or {}
        v = it.get("v")
        if v not in (0, -1, -2, None):
            v = None
        if k in ("blinding_participants", "blinding_assessors") and v == -2:
            v = -1
        ev = [e for e in (it.get("evidence") or []) if e in valid]  # 存在しない段落IDは捨てる
        items[k] = {"v": v, "evidence": ev, "quote": str(it.get("quote") or "")[:400]}
    out["items"] = items
    nb = out.get("numbers") or {}
    out["numbers"] = {"evidence": [e for e in (nb.get("evidence") or []) if e in valid], "quote": str(nb.get("quote") or "")[:400]}
    return out


ETD_SYSTEM = ("あなたは診療ガイドライン(Minds診療ガイドライン作成マニュアル2020)の推奨作成の補助です。"
              "渡された資料(SR-8、SR-5の要約、2023年版の記述。各段落・記録にIDがある。「AI下書き」と付いた記録は、委員の確認前の下書き)だけを根拠に、2023年版の体裁の EtD(推奨文案、4つの考慮事項、解説文案)の下書きを作り、指定のJSONのみを返してください。"
              "根拠のない記述は書きません。推奨の強さと確実性は決めません(推奨作成会議の投票とSR-8の判定による)。")
ETD_PROMPT = """CQ: {cq_title}
P: {P}
I: {I}
C: {C}
O: {O}

規則:
- 推奨文案には、適用するがん種と化学療法の分類(白金製剤/タキサン系など)を明記する。予防か治療かを明記する。
- 4つの考慮事項(益と害のバランス、エビデンスの確実性、患者の価値観・希望、コスト・資源)は、各文の末尾に根拠のIDを [ID] で付ける。根拠は、SR-8(ID: SR8-<アウトカム>)、SR-5 の確定記録(ID: F45-<PMID>-<アウトカム>)、2023年版の段落(ID: GL2023-...)に限る。
- 解説文案は、2023年版の解説の構成に合わせ、変更点(新しい研究、確実性の変化)を本文で示す。各文の末尾に根拠のIDを付ける。根拠のない一般論は書かない。
- 推奨の強さ、確実性(A〜D)は書かない。
- 根拠が「AI下書き」の記録だけのときは、推奨文案と解説文案の中に、委員の確認前の評価に基づくことを書く。
{frq}
JSONを1つだけ返す:
{{"rec_draft": "推奨文案", "considerations": {{"benefit_harm": {{"text": "", "evidence": []}}, "certainty": {{"text": "", "evidence": []}}, "values": {{"text": "", "evidence": []}}, "cost": {{"text": "", "evidence": []}}}}, "narrative": "解説文案", "changes_from_2023": "2023年版からの変更点"}}

--- SR-8 ---
{sr8}
--- SR-5 の要約 ---
{f45}
--- 2023年版の記述 ---
{gl}
"""


FRQ_RULE = "- この項目は FRQ(Future Research Question)である。推奨は作らない。rec_draft には、現在のエビデンスの要約と、今後の研究で明らかにする課題を書く。"


def draft_etd(cq, sr8_rows, finals, papers, gl2023, model_id=None):
    """EtD(推奨文案、考慮事項、解説文案)の下書き。sr8_rows: SR-8(承認済み。なければ AI下書き。state で区別する)。finals: SR-5(確定。なければ AI下書き。state で区別する)。"""
    pm = {p["pmid"]: p for p in papers}; mark = lambda r: "(AI下書き)" if r.get("state") == "AI下書き" else ""
    sr8 = "\n".join(f"[SR8-{r['outcome']}]{mark(r)} 研究数 {sum(1 for f in finals if f['outcome'] == r['outcome'])}、バイアスリスク {r.get('rob')}、非一貫性 {r.get('inconsistency')}、不精確性 {r.get('imprecision')}、非直接性 {r.get('indirectness')}、その他 {r.get('publication_bias')}、上昇要因 {r.get('upgrade')}、確実性 {r.get('certainty')}。層別: {r.get('strata', '')}。効果の要約: {r.get('effect_summary', '')}" for r in sr8_rows) or "(記入なし)"
    f45 = "\n".join(f"[F45-{f['pmid']}-{f['outcome']}]{mark(f)} {pm.get(f['pmid'], {}).get('title', '')} / がん種 {(pm.get(f['pmid'], {}).get('chars') or {}).get('cancer', '')} / 分類 {(pm.get(f['pmid'], {}).get('chars') or {}).get('chemo_class', '')} / バイアスリスクまとめ {f['items']['bias_summary']['v']} 非直接性まとめ {f['items']['ind_summary']['v']} / 対照 {(f.get('counts') or {}).get('ctrl_num')}/{(f.get('counts') or {}).get('ctrl_den')} 介入 {(f.get('counts') or {}).get('int_num')}/{(f.get('counts') or {}).get('int_den')} / 効果 {(f.get('effect') or {}).get('measure')} {(f.get('effect') or {}).get('value')} [{(f.get('effect') or {}).get('ci_low')}, {(f.get('effect') or {}).get('ci_high')}]" for f in finals) or "(確定なし)"
    g = gl2023 or {}
    gl = (f"推奨文: {g.get('rec', '')} / 推奨の強さ {g.get('strength', '')} / 確実性 {g.get('certainty', '')}\n" + "\n".join(f"[{p['id']}] {p['text']}" for p in g.get("paragraphs", []))) if g else "(未取り込み)"
    prompt = ETD_PROMPT.format(cq_title=cq["title"], P=cq["pico"].get("P", ""), I=cq["pico"].get("I", ""), C=cq["pico"].get("C", ""), O=cq["pico"].get("O", ""), sr8=sr8, f45=f45, gl=gl, frq=FRQ_RULE if cq.get("kind") == "FRQ" else "")
    out = _ask_json(ETD_SYSTEM, prompt, 6000, model_id)
    valid = {f"SR8-{r['outcome']}" for r in sr8_rows} | {f"F45-{f['pmid']}-{f['outcome']}" for f in finals} | {p["id"] for p in g.get("paragraphs", [])}
    cons = {}
    for k in ("benefit_harm", "certainty", "values", "cost"):
        c = (out.get("considerations") or {}).get(k) or {}
        cons[k] = {"text": str(c.get("text") or "")[:3000], "evidence": [e for e in (c.get("evidence") or []) if e in valid]}
    return {"rec_draft": str(out.get("rec_draft") or "")[:1000], "considerations": cons, "narrative": str(out.get("narrative") or "")[:12000], "changes_from_2023": str(out.get("changes_from_2023") or "")[:3000]}


SR8_SYSTEM = ("あなたは診療ガイドライン(Minds診療ガイドライン作成マニュアル2020)の系統的レビュー担当の補助です。"
              "渡された個別研究の評価(SR-5。確定した記録、または、委員の確定前の AI下書き。各記録にIDがある)だけを根拠に、エビデンス総体(SR-8)の下書きを作り、指定のJSONのみを返してください。"
              "統合値(メタアナリシス)と絶対効果は計算しません。委員が計算して記入します。下書きであり、担当の委員 2名が、それぞれ確かめて承認します。")
SR8_PROMPT = """CQ: {cq_title}
アウトカム: {outcome}

規則(Minds SR-8):
- バイアスリスク、非一貫性、不精確性、非直接性、その他(出版バイアスなど)を、0 / -1 / -2 で評価する。上昇要因は 0 / 1 / 2(RCT は 0)。
- バイアスリスクと非直接性は、個別研究の「まとめ」を総合する。結果への寄与が大きい研究を重く見る。
- 非一貫性は、研究間の効果の方向と大きさで評価する。研究が 1 件のときは、評価できない旨を理由に書き、0 とする。
- 不精確性は、症例数、イベント数、信頼区間の幅で評価する。
- エビデンスの確実性は、RCT は A から始め、減点と上昇要因を加減して、{cert} のいずれかにする。
- strata には、化学療法の分類ごとに効果の方向が異なる場合に、分類ごとの結論を書く。異ならなければ空にする。
- 各項目の理由を reasons に書き、根拠の記録のID([F45-<PMID>])を文中に付ける。記録にない内容は書かない。

JSONを1つだけ返す:
{{"rob": 0, "inconsistency": 0, "imprecision": 0, "indirectness": 0, "publication_bias": 0, "upgrade": 0, "certainty": "", "strata": "", "effect_summary": "",
  "reasons": {{"rob": "", "inconsistency": "", "imprecision": "", "indirectness": "", "publication_bias": "", "upgrade": "", "certainty": ""}}}}

--- SR-5(「AI下書き」と付いた記録は、委員の確定前の下書き。付いていない記録は、確定した記録) ---
{f45}
"""


def draft_sr8(cq, outcome, finals, papers, cert, model_id=None):
    """SR-8 の下書き。渡された SR-5(確定した記録。委員の確定前は、AI下書き。state で区別する)だけを根拠にする。値は 0/-1/-2(上昇要因は 0/1/2)と、確実性の選択肢に限る。"""
    pm = {p["pmid"]: p for p in papers}
    mark = lambda f: "(AI下書き)" if f.get("state") == "AI下書き" else ""
    line = lambda f: (f"[F45-{f['pmid']}]{mark(f)} {pm.get(f['pmid'], {}).get('title', '')} / デザイン {(pm.get(f['pmid'], {}).get('chars') or {}).get('design', '')} / がん種 {(pm.get(f['pmid'], {}).get('chars') or {}).get('cancer', '')}"
                      f" / 化学療法の分類 {(pm.get(f['pmid'], {}).get('chars') or {}).get('chemo_class', '')} / バイアスリスクまとめ {f['items']['bias_summary']['v']} / 非直接性まとめ {f['items']['ind_summary']['v']}"
                      f" / 対照群 {(f.get('counts') or {}).get('ctrl_num')}/{(f.get('counts') or {}).get('ctrl_den')} 介入群 {(f.get('counts') or {}).get('int_num')}/{(f.get('counts') or {}).get('int_den')}"
                      f" / 効果 {(f.get('effect') or {}).get('measure')} {(f.get('effect') or {}).get('value')} [{(f.get('effect') or {}).get('ci_low')}, {(f.get('effect') or {}).get('ci_high')}] / 測定尺度 {f.get('instrument', '')}")
    prompt = SR8_PROMPT.format(cq_title=cq["title"], outcome=outcome, cert=" / ".join(cert), f45="\n".join(line(f) for f in finals))
    return normalize_sr8(_ask_json(SR8_SYSTEM, prompt, 3000, model_id), cert)


def normalize_sr8(out, cert):
    """LLM の出力を検査する。値を、様式の選択肢に限る。"""
    r = {k: (int(out.get(k)) if str(out.get(k)) in ("0", "-1", "-2") else None) for k in ("rob", "inconsistency", "imprecision", "indirectness", "publication_bias")}
    r["upgrade"] = int(out.get("upgrade")) if str(out.get("upgrade")) in ("0", "1", "2") else None
    c = str(out.get("certainty") or ""); r["certainty"] = next((x for x in cert if x == c or x.startswith(c[:1]) and c[:1] in "ABCD" and len(c) <= 2), "") if c else ""
    r["strata"] = str(out.get("strata") or "")[:1000]; r["effect_summary"] = str(out.get("effect_summary") or "")[:1000]
    r["reasons"] = {k: str((out.get("reasons") or {}).get(k) or "")[:600] for k in ("rob", "inconsistency", "imprecision", "indirectness", "publication_bias", "upgrade", "certainty")}
    return r


# ---------- タイトルスクリーニング(統括委員長の指示 2026-11-30 の規則。結果は下書きで、判定は委員が記録する) ----------
TITLE_SYSTEM = "あなたは、診療ガイドラインのシステマティックレビューで、文献のタイトルによるスクリーニングの下書きを作る。与えられた規則だけに従う。JSON だけを返す。"
TITLE_PROMPT = """対象の CQ・FRQ の介入: {cq_title}(がん薬物療法に伴う末梢神経障害(CIPN)の予防または治療)

タイトルスクリーニングの規則:
採用する語: {inc}
採用基準: {inc_rule}
除外する語: {exc}
除外基準:
{exc_rules}
選別規則: {policy}

除外基準の「適格基準」(全ての CQ・FRQ に共通。Scope):
{criteria}

次の各文献のタイトルについて、判定してください。
- 除外は、タイトルだけから、除外基準のどれか 1つに当たることが明確な場合に限る。
- 採用する語がないこと、除外する語があることだけを理由に、除外しない。
{extra}
- 適格性が不明な場合、迷う場合は、「抄録へ」とする。
- 除外のときは、除外基準の番号(criterion)と、タイトルの中の根拠の語句(basis。タイトルにある文字のまま)を返す。

文献(PMID、タイトル、タイトルにある採用する語・除外する語):
{items}

除外と判定した文献だけを、次の形式の JSON で返す(「抄録へ」の文献は、返さない。除外がなければ、exclude を空にする): {{"exclude": [{{"pmid": "...", "criterion": 1〜{n}, "basis": "..."}}]}}"""


def screen_titles(cq_title, rule, items, model_id=None, mode=None, region=None):
    """items: [{{"pmid", "title", "terms"}}] → {{pmid: {{"decision", "criterion", "basis"}}}}(全ての文献。AI が除外として返さなかった文献は「抄録へ」)。検めは title_filter.check_title_result で行う。"""
    lines = "\n".join(f"{it['pmid']} | {it['title']} | 採用する語: {', '.join(it['terms']['採用する語']) or 'なし'} / 除外する語: {', '.join(it['terms']['除外する語']) or 'なし'}" for it in items)
    prompt = TITLE_PROMPT.format(cq_title=cq_title, inc=", ".join(rule["採用する語"]), inc_rule=rule["採用基準"], exc=", ".join(rule["除外する語"]),
                                 exc_rules="\n".join(f"{i + 1}. {t}" for i, t in enumerate(rule["除外基準"])), policy=rule["選別規則"], items=lines, n=len(rule["除外基準"]),
                                 criteria="\n".join(f"- {t}" for t in rule.get("適格基準") or []), extra="\n".join(f"- {t}" for t in rule.get("AI への指示") or []))
    out = _json(converse(TITLE_SYSTEM, prompt, 4000, model_id, mode, region, read_timeout=110))
    res = {str(r.get("pmid")): {**r, "decision": "除外"} for r in (out.get("exclude") or []) if isinstance(r, dict)}
    res.update({str(r.get("pmid")): r for r in (out.get("results") or []) if isinstance(r, dict)})   # 以前の形式(全ての文献を返す)も受け付ける
    return {str(it["pmid"]): res.get(str(it["pmid"])) or {"pmid": str(it["pmid"]), "decision": "抄録へ"} for it in items}   # 返されなかった文献は、抄録へ(除外しない)


CHECK_TITLES = [{"pmid": "1", "title": "Check item A: effect of an agent on neuropathy in a rat model"},
                {"pmid": "2", "title": "Check item B: an agent for chemotherapy-induced peripheral neuropathy in patients with cancer: a randomized controlled trial"}]   # モデルの確認用のタイトル(文献ではない。記録しない)


def check_model(model, mode, region=None):
    """モデルを実際に 1回呼び、タイトルスクリーニングの形式の応答(確認用のタイトル 2件の判定)が返ることを確かめる。返らないときは、例外。"""
    import title_filter
    out = screen_titles("確認", title_filter.TITLE, [{**t, "terms": title_filter.title_terms(t["title"])} for t in CHECK_TITLES], model_id=model, mode=mode, region=region)
    got = {k: (out.get(k) or {}).get("decision") for k in ("1", "2")}
    if not all(v in ("除外", "抄録へ") for v in got.values()): raise ValueError(f"応答が、指定の形式でない: {got}")
    return got
