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


class Unreadable(ValueError):
    """AI の応答を、指定の形式(JSON)として読み取れない。"""


def _rows(text, key):
    """AI の応答から、文献ごとの結果の一覧(key の配列)を読み取る。JSON として読めないときは、文献ごとの区切り({"pmid": ...})で分けて、項目を 1つずつ読み取る。
    2026-12-21 の本番の出力: 抄録の判定の応答が JSON として読めず(JSONDecodeError: Expecting ':' delimiter)、2項目が失敗になった。根拠の語句の中に、引用符(")がそのまま入る応答を、読み取れるようにする。
    どちらの方法でも 1件も読み取れないときは、Unreadable。"""
    try:
        out = _json(text)
        if isinstance(out, dict) and isinstance(out.get(key), list): return [r for r in out[key] if isinstance(r, dict)]
    except ValueError: pass
    rows = []
    for chunk in re.split(r'(?=\{\s*"pmid"\s*:)', str(text or ""))[1:]:
        chunk = re.sub(r'[\s,\]\}`]*$', "", chunk) + "}"; r = {}
        m = re.search(r'"pmid"\s*:\s*"?(\d+)"?', chunk); r["pmid"] = m.group(1) if m else None
        m = re.search(r'"decision"\s*:\s*"([^"]*)"', chunk)
        if m: r["decision"] = m.group(1)
        m = re.search(r'"criterion"\s*:\s*"?(\d+)"?', chunk)
        if m: r["criterion"] = int(m.group(1))
        m = re.search(r'"basis"\s*:\s*"(.*?)"\s*(?:,\s*"(?:pmid|decision|criterion)"\s*:|\}\s*$)', chunk, re.S)   # 根拠の語句: 次の項目の名前、または、文献の区切りの直前の引用符まで
        if m: r["basis"] = m.group(1).replace('\\"', '"').replace("\\n", " ")
        if r["pmid"]: rows.append(r)
    if not rows and not re.search(r'"%s"\s*:\s*\[\s*\]' % re.escape(key), str(text or "")): raise Unreadable(f"AI の応答を、指定の形式で読み取れない: {str(text or '')[:120]}")
    return rows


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
CRITERIA = "LLM_ROB minds2017 r5"   # SR-5 の下書きの判定基準の版(r2: 運動の介入・がんサバイバーを例にした文を除いた版。r5: 対照(無治療。偽薬、通常のケアを含む)を指示文に加えた版。統括委員長の決定 2026-12-17)。下書きの記録に付ける。版が変わったときは、以前の版で作った下書きを、書類の用意(setup_portal.sh)が作り直す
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
対照(C): {comparator}
評価対象アウトカム: {outcome}

評価の基準(Minds 4-5):
- 各項目は 0=低リスク / -1=中・疑い / -2=高リスク。値は、下の「項目ごとの判定基準」で決める。
- 盲検化の2項目(参加者・医療提供者、アウトカム評価者)は、二重盲検=0、単盲検=-1、非盲検(オープンラベル)=-1、記載がない=-1 とし、-2 は使わない(統括委員長の決定)。
- 非直接性の対象では、化学療法の種類(白金製剤/タキサン系 等)とがん種が本CQの対象と一致するかを評価する。
- 非RCTの場合、ランダム化・コンシールメントは null とし、デザインを書く。design は、RCT(ランダム化比較試験)、non_RCT(非ランダム化比較試験)、meta_analysis(システマティックレビュー・メタアナリシス)、other(それ以外: 症例報告、基礎研究、総説、研究計画 など)のいずれか。

判定の手順(各項目で同じ):
1. 段落から、その項目に該当する記載を探し、段落IDを evidence に入れ、原文を quote に短く写す。引用できない記載を根拠にしない。
2. 値は、「項目ごとの判定基準」の「スコアと判定基準」と「該当する記載が論文にない場合」で決める。該当する記載がないときは、quote に「記載なし」と書く。
3. 非直接性は、本CQのP(がん種・化学療法の種類)・I・C・Oと、本文の記載を1つずつ比べる。対照(C)は、無治療、偽薬、通常のケアのいずれも、本CQ の対照に一致する(統括委員長の決定 2026-12-17)。

測定尺度・人数・効果(本文から写す。計算や推測で作らない):
- study.instrument = このアウトカムを測った尺度の名称と、判定の基準(例: CTCAE の Grade 2 以上、FACT-NTX の得点)。
- アウトカムが「CIPN」の場合は、CIPN の症状の有無で数える(統括委員長の決定)。counts は、群ごとの「症状ありの人数(num)/ 解析対象の人数(den)」。
- 本文に人数の記載がなければ counts は null のままにする。本文が得点(連続量)だけを報告している場合も null とし、effect に本文の値を入れる。
- effect は、本文に記載された効果の指標と値、信頼区間だけを入れる。記載がなければ null。信頼区間の水準(95、90 など。本文のまま)を effect.ci_level に入れる。本文に水準の記載がなければ null。
- numbers.evidence に、測定尺度・人数・効果を読み取った段落IDを入れ、numbers.quote に原文を短く写す。

JSONを1つだけ返す:
{{
  "design": "RCT | non_RCT | meta_analysis | other",
  "study": {{"cancer": "がん種", "chemo_drugs": "化学療法の薬剤名(本文のまま)", "chemo_class": "{chemo_classes} のいずれか", "n_total": 数値またはnull, "n_int": 数値またはnull,
             "intervention_detail": "介入の内容", "comparator_detail": "対照の内容", "followup": "評価時点", "instrument": "このアウトカムの測定尺度"}},
  "items": {{ {item_fields} }},
  "counts": {{"ctrl_den": null, "ctrl_num": null, "int_den": null, "int_num": null}},
  "effect": {{"measure": "RR|OR|HR|MD|SMD|null", "value": null, "ci_low": null, "ci_high": null, "ci_level": null}},
  "numbers": {{"evidence": ["段落ID"], "quote": "人数・効果の原文の短い引用または「記載なし」"}}
}}
items の各値は {{"v": 0|-1|-2|null, "evidence": ["段落ID"], "quote": "原文の短い引用または「記載なし」"}}

--- 項目ごとの判定基準 ---
{criteria}

--- 論文本文の段落 ---
{paras}
"""


DESIGNS = ("RCT", "non_RCT", "meta_analysis", "other")


COMPARATOR = "無治療(偽薬、通常のケアを含む)"   # 対照(C)。全ての CQ・FRQ で同じ(統括委員長の決定 2026-12-17: C に偽薬・通常のケアを含む)


def draft(cq_title, population, intervention, outcome, paras, model_id=None, comparator=COMPARATOR):
    item_fields = ", ".join(f'"{k}": {{"v": null, "evidence": [], "quote": ""}}' for k in ITEM_KEYS)
    body = "\n".join(f"[{p['id']}] ({p['section']}, p.{p['page']}) {p['text']}" for p in paras)
    prompt = PROMPT.format(cq_title=cq_title, population=population or "がん薬物療法に伴う末梢神経障害のあるがん患者、またはそのリスクのあるがん患者", intervention=intervention, comparator=comparator, outcome=outcome,
                           chemo_classes="/".join(CHEMO_CLASSES), item_fields=item_fields, criteria=criteria_text(), paras=body)
    out = normalize(_ask_json(SYSTEM, prompt, 4000, model_id), paras)
    # 判定が 1つもなく、研究特性もない応答は、下書きとして扱わない(中身のない下書きを、記録に残さない)
    if not any(it["v"] is not None for it in out["items"].values()) and not any(v not in (None, "", "null") for v in (out.get("study") or {}).values()): raise ValueError("AI の応答に、判定と研究特性がありません")
    return out


def normalize(out, paras):
    """LLM の出力を検査する。存在しない段落IDを捨て、判定値を 0/-1/-2/None に限り、盲検化の -2 を -1 に直す"""
    valid = {p["id"] for p in paras}
    def ids(v):   # 根拠の段落 ID。AI が、文字列で返したとき、かっこを付けて返したとき([ID])も、受け付ける。本文にない ID は、捨てる
        v = re.split(r"[,、\s]+", v) if isinstance(v, str) else (v or [])
        return [e for e in dict.fromkeys(str(x).strip().strip("[]()()【】「」 ") for x in v) if e in valid]
    items = {}
    for k in ITEM_KEYS:
        it = (out.get("items") or {}).get(k) or {}
        v = it.get("v")
        if v not in (0, -1, -2, None):
            v = None
        if k in ("blinding_participants", "blinding_assessors") and v == -2:
            v = -1
        ev = ids(it.get("evidence"))
        items[k] = {"v": v, "evidence": ev, "quote": str(it.get("quote") or "")[:400]}
    out["items"] = items
    nb = out.get("numbers") or {}
    out["numbers"] = {"evidence": ids(nb.get("evidence")), "quote": str(nb.get("quote") or "")[:400]}
    d = out.get("design"); out["design"] = (str(d).strip()[:100] or None) if d not in (None, "null") else None   # AI が返した語のまま残す(選択肢でない語を、プログラムが選択肢に置き換えない。選ぶのは、委員)
    if isinstance(out.get("effect"), dict):
        lv = out["effect"].get("ci_level"); lv = re.sub(r"[^0-9.]", "", str(lv)) if lv not in (None, "") else ""
        out["effect"]["ci_level"] = (int(float(lv)) if lv and 50 <= float(lv) <= 99.9 else None)
    return out


# ---------- 論文情報(研究特性)の抽出 ----------
# 「論文」の表に出す情報(研究デザイン、がん種、化学療法、対象者数、介入、対照、評価時点)を、論文の段落(PDF の本文。登録の前は、抄録)から読み取る。
# SR-5 の下書きが、同じ情報(study)を返したときは、それを使う。SR-5 の下書きに情報がないとき、下書きを作れなかったとき、委員が「抽出し直す」を押したときに、この抽出を行う。
# 結果は下書きであり、委員が、論文と照らして確かめ、直す(欄ごとに、読み取った段落 ID と、原文の引用を付ける)。
INFO_REV = "論文情報 2"   # 2: 研究デザインと化学療法の分類を、AI が返した語のまま残す
INFO_KEYS = ("design", "cancer", "chemo_drugs", "chemo_class", "n_total", "n_int", "intervention_detail", "comparator_detail", "followup")
INFO_SYSTEM = "あなたは、診療ガイドラインのシステマティックレビューで、論文から研究特性を読み取る。渡された段落に書かれていることだけを写し、書かれていない欄は空にする。推測で埋めない。指定の JSON だけを返す。"
INFO_PROMPT = """CQ: {cq_title}
対象(P): {population}
介入(I): {intervention}

次の論文の段落(段落 ID 付き)から、研究特性を読み取る。
- design: 研究デザイン。RCT(ランダム化比較試験)、non_RCT(非ランダム化比較試験。コホート研究、症例対照研究、単群の介入研究、後ろ向き研究を含む)、meta_analysis(システマティックレビュー・メタアナリシス)、other(症例報告、基礎研究、総説、研究計画 など)のいずれか。
- cancer: がん種(日本語で書く。2つ以上のときは、並べる)。
- chemo_drugs: 化学療法の薬剤名・レジメン(本文の表記のまま)。
- chemo_class: {chemo_classes} のいずれか(薬剤名から分類する。分類できないときは「不明」)。
- n_total: 対象者数(ランダム化または登録された人数。数字だけ)。
- n_int: 介入群の人数(数字だけ)。
- intervention_detail: 介入の内容(薬剤・方法、用量、期間)。
- comparator_detail: 対照の内容(プラセボ、無治療、通常のケア など)。
- followup: 評価時点(評価した時期・期間)。
各欄に、読み取った段落の ID(evidence)と、原文の短い引用(quote)を付ける。段落に書かれていない欄は、v を "" にし、quote を「記載なし」にする。

JSON を 1つだけ返す:
{{ {fields} }}

--- 論文の段落 ---
{paras}
"""


def extract_info(cq_title, population, intervention, paras, model_id=None):
    """論文の段落から、研究特性を読み取る。戻り値: {{"chars": {{欄: 値}}, "src": {{欄: {{"evidence": [段落ID], "quote": 引用}}}}}}。全ての欄が空のときは、エラーにする(中身のない結果を、記録に残さない)。"""
    fields = ", ".join(f'"{k}": {{"v": "", "evidence": [], "quote": ""}}' for k in INFO_KEYS)
    body = "\n".join(f"[{p['id']}] ({p['section']}, p.{p['page']}) {p['text']}" for p in paras)
    out = normalize_info(_ask_json(INFO_SYSTEM, INFO_PROMPT.format(cq_title=cq_title, population=population or "がん薬物療法を受ける患者", intervention=intervention, chemo_classes="/".join(CHEMO_CLASSES), fields=fields, paras=body), 2000, model_id), paras)
    if not any(out["chars"].values()): raise ValueError("論文の段落から、研究特性を読み取れませんでした")
    return out


def normalize_info(out, paras):
    """AI の出力を検査する。人数は、数字だけにする。本文にない段落 ID は、捨てる。値は、文字列にそろえる(欄だけを返したとき(値を直接書いたとき)も、受け付ける)。
    研究デザインと化学療法の分類は、AI が返した語のまま残す(統括委員長の指示 2026-12-07: AI は、候補と根拠の提示だけを行う。決めるのは、委員。AI が選択肢でない語で返したとき、プログラムが、語から選択肢を決めない)。"""
    valid = {p["id"] for p in paras}; chars = {}; src = {}
    for k in INFO_KEYS:
        it = (out or {}).get(k); it = it if isinstance(it, dict) else {"v": it}
        v = it.get("v"); v = "" if v in (None, "null", "記載なし", "不明な場合は空") else str(v).strip()
        if k in ("n_total", "n_int"): m = re.search(r"\d[\d,]*", v); v = m.group(0).replace(",", "") if m else ""
        ev = it.get("evidence"); ev = re.split(r"[,、\s]+", ev) if isinstance(ev, str) else (ev or [])
        chars[k] = v[:300]; src[k] = {"evidence": [e for e in dict.fromkeys(str(x).strip().strip("[]()()【】「」 ") for x in ev) if e in valid][:5], "quote": str(it.get("quote") or "")[:300]}
    return {"chars": chars, "src": src}


ETD_REV = "解説 3"   # 推奨文案・解説文案の下書きの作り方の版。変えると、作り直す(2: 2023年版の解説と同等の文章。引用は番号と PMID。内部の ID と記録の状態を、本文に書かない。3: 介入の内容、評価尺度、評価時点と、解説に記載する研究を、解説に書く。統括委員長の決定 2026-12-17)
ETD_SYSTEM = ("あなたは、診療ガイドライン(Minds 診療ガイドライン作成マニュアル 2020)の、推奨と解説の下書きを書く。"
              "ガイドラインの解説で最も大切なことは、エビデンスの総体をまとめることである。渡された資料(個別研究の評価、エビデンス総体の評価、2023年版の記述)だけを根拠に、2023年版の解説と同じ文体・構成で書き、指定の JSON だけを返す。"
              "資料にないことは書かない。推奨の強さと、エビデンスの確実性の記号(A〜D)は決めない(推奨の投票と、委員の判定による)。")
ETD_PROMPT = """CQ: {cq_title}
P: {P}
I: {I}
C: {C}
O: {O}

解説文案(narrative)の書き方(2023年版の解説と同等の文章にする):
1. 第1文で、評価した研究の数を、研究デザイン(RCT、メタアナリシス など)ごとに述べる。化学療法の分類(白金製剤、タキサン系 など)が異なるときは、分けて述べる。
2. RCT を 1件ずつ述べる(RCT が 5 件を超えるときは、対象者数が多い順に 5 件までを 1件ずつ述べ、残りは、化学療法の分類と結果の方向ごとに、まとめて述べる): 筆頭著者(「Oki ら」の形)、対象(がん種、化学療法)、介入の内容(用量、方法、期間)と対照、評価尺度と評価時点、結果(人数、効果の指標と信頼区間。資料にある値だけ。信頼区間の水準は、資料に水準があるときだけ書く)、結果の解釈に関わる限界(非盲検、症例数が少ない など)。
3. 2023年版で述べられている研究と結論は、「2023年版では、…」の形でまとめ、2023年版の後に加わった研究を、その後に述べる。
4. エビデンスの総体を述べる: 結果の一貫性、精確性、直接性(本CQ の対象との一致)、バイアスリスクを、文章で述べる。
5. 「解説に記載する研究」の欄に文献があるときは、「以上より、」の段落の前に、段落を分けて、研究ごとに 1〜2文で紹介する(対象、研究デザイン、結果の要点。資料にある内容だけ)。この欄の研究は、推奨の根拠に数えない研究であり、その旨を、段落の初めに書く。欄が「(なし)」のときは、この段落を書かない。
6. 最後の段落を「以上より、」で始め、推奨文案の結論につなげる。
- 文体は「である」体。2023年版の解説の用語に合わせる。段落は、空行で分ける。解説文案は、1500 字以内(2023年版の解説は、270〜1300 字)。
- 文献の番号(1)、2）など)は、書かない(番号は、後で、プログラムが付ける)。
- 介入の内容(用量、方法、期間)、評価尺度、評価時点は、PICO では限定せず、解説に記載する(統括委員長の決定 2026-12-17)。資料に記載がある研究について書き、記載がない研究には、書かない。
- 根拠に数えるのは、「個別研究(根拠に数える研究)」の欄の研究だけである。「研究(根拠に数えない)」の欄の文献(基礎研究、総説、プロトコル など)は、本文に書かない。
- 研究に言及する文の末尾(句点の前)に、その研究を [PMID:番号] の形で示す(例: …有意差を示せなかった [PMID:12345678]。)。複数のときは [PMID:1][PMID:2] と並べる。「引用できる文献」にない PMID は、書かない。
- 次のものは、書かない: 記録の ID(F45-、SR8-、GL2023- で始まるもの)、「AI下書き」「委員の確認前」などの記録の状態、評価のスコア(0、-1、-2)、推奨の強さ、エビデンスの確実性の記号(A〜D)。

推奨文案(rec_draft): 適用するがん種と化学療法の分類(白金製剤/タキサン系 など)を明記し、予防か治療かを明記する。1〜2文。2023年版の推奨文の形式に合わせる。引用は付けない。
考慮事項(considerations。益と害のバランス、エビデンスの確実性、患者の価値観・希望、コスト・資源): それぞれ 1〜3文。解説文案と同じ規則で書く(引用は [PMID:番号])。「エビデンスの確実性」は、確実性を下げる要因(バイアスリスク、非一貫性、不精確性、非直接性)を、文章で述べる。資料に根拠がない項目は、「該当する資料がない」と書く。
2023年版からの変更点(changes_from_2023): 加わった研究と、結論の変化の有無を、1〜3文で書く。
{frq}
JSON を 1つだけ返す:
{{"rec_draft": "", "considerations": {{"benefit_harm": {{"text": ""}}, "certainty": {{"text": ""}}, "values": {{"text": ""}}, "cost": {{"text": ""}}}}, "narrative": "", "changes_from_2023": ""}}

--- 個別研究(根拠に数える研究) ---
{studies}
--- 研究(根拠に数えない。本文に書かない) ---
{others}
--- 解説に記載する研究(推奨の根拠に数えない。スクリーニングで、委員が「解説に記載」の理由で除外した文献。抄録の内容だけを根拠に書く) ---
{commentary}
--- エビデンス総体の評価(アウトカムごと。評価の値は、本文に書かない) ---
{sr8}
--- 2023年版の記述 ---
{gl}
--- 引用できる文献 ---
{citable}
"""


FRQ_RULE = "- この項目は FRQ(Future Research Question)である。推奨は作らない。rec_draft には、現在のエビデンスの要約と、今後の研究で明らかにする課題を書く。"
DESIGN_JA = {"RCT": "RCT", "non_RCT": "非ランダム化比較試験", "meta_analysis": "システマティックレビュー・メタアナリシス", "other": "その他(比較のある臨床研究でない)"}
UNCOUNTED = ("other",)   # 解説で、根拠に数えない研究デザイン(AI の候補、または委員の確定が「その他」の文献)。ほかの語(選択肢でない語を含む)と、記載がない文献は、数える(委員が確かめる)
GRADE_JA = {0: "懸念なし", -1: "懸念あり", -2: "深刻な懸念あり", 1: "上げる要因あり", 2: "強く上げる要因あり"}
CITE = re.compile(r"\[\s*PMID\s*[::]?\s*(\d{5,9})\s*\]")
REFMARK = re.compile(r"(?<=[ぁ-んァ-ヶー一-龥a-zA-Z）)」])\^?\d{1,3}[)）]\^?(?:\s*[～〜~，、,\-－]?\s*\^?\d{1,3}[)）]\^?)*")   # 2023年版の本文の、文献の番号(1）～5）、6）7）、^1)^ の形)


def strip_refmarks(text):
    """2023年版の本文から、文献の番号を除く(AI に渡す前。新しい番号と混ざらないように)。かっこを閉じる「）」(例:（mFOLFOX6）)は、文献の番号ではないので、残す。"""
    def repl(m):
        head = m.string[:m.start()]; sent = head[max(head.rfind("。"), head.rfind("\n")) + 1:]
        return m.group(0) if sent.count("（") + sent.count("(") > sent.count("）") + sent.count(")") else ""
    return REFMARK.sub(repl, str(text or ""))


INTERNAL = re.compile(r"\[\s*(?:F45|SR8|GL2023)[^\]]*\]|[((]\s*AI\s*下書き[^))]*[))]")   # 本文に残った、内部の ID と、記録の状態


def first_author(authors):
    """著者の一覧(「Kono T, Hata T」)から、筆頭著者の姓。"""
    a = str(authors or "").split(",")[0].strip(); return a.rsplit(" ", 1)[0] if " " in a else a


def ref_text(b):
    """引用文献の表記(筆頭著者, et al. 誌名. 年.)。書誌がないときは、空。"""
    au = str((b or {}).get("authors") or ""); fa = au.split(",")[0].strip()
    return " ".join(x for x in [(fa + (", et al." if "," in au else ".")) if fa else "", (str(b.get("journal")) + ".") if (b or {}).get("journal") else "", (str(b.get("year")) + ".") if (b or {}).get("year") else ""] if x)


def number_citations(fields, allowed):
    """文中の [PMID:番号] を、出現の順の番号(2023年版と同じ「1)」の形)に置き換える。連続する 3つ以上の番号は「1)〜3)」にまとめる。引用できる文献にない PMID の印と、内部の ID・記録の状態は、除く。
    戻り値: (置き換えた文の一覧, 番号の順の PMID の一覧)"""
    order = []; asc = lambda ch: ch.isascii() and ch.isalnum()
    nxt = lambda m: m.string[m.end()] if m.end() < len(m.string) else ""; prv = lambda m: m.string[m.start() - 1] if m.start() else ""
    def repl(m):
        pm = m.group(1)
        if pm not in allowed: return "\x01"
        if pm not in order: order.append(pm)
        return f"\x00{order.index(pm) + 1}\x00"
    def run(m):
        ns = sorted(dict.fromkeys(int(x) for x in re.findall(r"\x00(\d+)\x00", m.group(0)))); out = []; i = 0
        while i < len(ns):
            j = i
            while j + 1 < len(ns) and ns[j + 1] == ns[j] + 1: j += 1
            out.append(f"{ns[i]})〜{ns[j]})" if j - i >= 2 else "".join(f"{n})" for n in ns[i:j + 1])); i = j + 1
        return "".join(out) + (" " if asc(nxt(m)) else "")
    def one(text):
        t = CITE.sub(repl, INTERNAL.sub("\x01", str(text or "")))
        t = re.sub(r"[ \t]*\x01(?:[ \t]*\x01)*[ \t]*", lambda m: " " if asc(prv(m)) and asc(nxt(m)) else "", t)   # 除いた印の前後の空白を詰める(英語の語の間は、空白を 1つ残す)
        t = re.sub(r"[ \t]*(?:\x00\d+\x00[ \t]*)+", run, t)
        return re.sub(r"[ \t]{2,}", " ", re.sub(r"[ \t]+([。、,.])", r"\1", t)).strip()
    return [one(f) for f in fields], order


def study_line(f, p):
    """個別研究の 1件を、解説の資料の 1行にする(SR-5 の記録 f と、論文の記録 p。研究特性と書誌を含む)。内部の ID と、記録の状態は、渡さない。"""
    ch = p.get("chars") or {}; c = f.get("counts") or {}; e = f.get("effect") or {}; it = f.get("items") or {}; has = lambda v: v not in (None, "", "null")
    who = (first_author(p.get("authors")) + " ら" if p.get("authors") else "著者の記載なし") + (f"({p.get('year')})" if p.get("year") else "")
    res = []
    if has(c.get("ctrl_den")) or has(c.get("int_den")): res.append(f"対照群 {c.get('ctrl_num')}/{c.get('ctrl_den')}、介入群 {c.get('int_num')}/{c.get('int_den')}")
    if has(e.get("measure")) and has(e.get("value")):
        res.append(f"{e['measure']} {e['value']}" + ((f"({e['ci_level']}%信頼区間 {e.get('ci_low')}〜{e.get('ci_high')})" if has(e.get("ci_level")) else f"(信頼区間 {e.get('ci_low')}〜{e.get('ci_high')}。水準の記載なし)") if has(e.get("ci_low")) else ""))
    lim = [f"{ITEM_JA[k]}: {str((it.get(k) or {}).get('quote') or '記載なし')[:80]}" for k in ITEM_KEYS if k not in ("bias_summary", "ind_summary") and (it.get(k) or {}).get("v") in (-1, -2)][:6]
    inst = f.get("instrument") or (f.get("study") or {}).get("instrument") or ch.get("instrument") or "記載なし"
    return (f"PMID {f['pmid']} | {who} | {p.get('title', '')} | デザイン: {DESIGN_JA.get(ch.get('design'), ch.get('design') or '記載なし')} | がん種: {ch.get('cancer') or '記載なし'} | 化学療法: {ch.get('chemo_drugs') or '記載なし'}({ch.get('chemo_class') or '分類の記載なし'})"
            f" | 介入: {ch.get('intervention_detail') or '記載なし'} | 対照: {ch.get('comparator_detail') or '記載なし'} | 対象者数: 全体 {ch.get('n_total') or '記載なし'}、介入群 {ch.get('n_int') or '記載なし'} | 評価時点: {ch.get('followup') or '記載なし'}"
            f" | アウトカム「{f.get('outcome', '')}」の評価尺度: {inst} | 結果: {'; '.join(res) or '人数・効果の記載なし'} | 結果の解釈に関わる限界: {'; '.join(lim) or '該当なし'}")


def draft_etd(cq, sr8_rows, finals, papers, gl2023, model_id=None, biblio=None, commentary=None):
    """EtD(推奨文案、考慮事項、解説文案)の下書き。sr8_rows: SR-8(承認済み。なければ AI下書き)。finals: SR-5(確定。なければ AI下書き)。papers: 論文の記録(研究特性 chars、書誌 authors・journal・year を含む)。
    biblio: PMID → 書誌(2023年版が引用した文献など。引用文献の表記に使う)。解説文案は、2023年版の解説と同等の文章にする: 内部の ID と、記録の状態(AI下書き)を、本文に書かない。
    引用は、本文では番号(1)、2)…)、引用文献の一覧(refs)では PMID で示す。比較のある臨床研究でない文献(研究デザインが「その他」)は、根拠に数えない(uncounted に PMID を返す)。
    commentary: 解説に記載する研究(推奨の根拠に数えない。[{pmid, title, authors, journal, year, reason, abstract}]。統括委員長の決定 2026-12-17)。解説で紹介し、引用できる文献に加える(commentary に PMID を返す)。"""
    notes = [n for n in (commentary or []) if n.get("pmid")]
    pm = {p["pmid"]: p for p in papers}; g = gl2023 or {}; bib = {**(biblio or {}), **{n["pmid"]: n for n in notes if n.get("authors")}, **{p["pmid"]: p for p in papers if p.get("authors")}}
    design = lambda f: (pm.get(f["pmid"], {}).get("chars") or {}).get("design") or ""
    counted = [f for f in finals if design(f) not in UNCOUNTED]; others = [f for f in finals if f not in counted]
    refs23 = [str(x) for r in g.get("recs") or [] for x in r.get("pmids") or []]
    who = lambda p: (first_author((bib.get(p) or {}).get("authors")) + " ら" if (bib.get(p) or {}).get("authors") else "") + (f"({bib[p].get('year')})" if (bib.get(p) or {}).get("year") else "")
    studies = "\n".join(study_line(f, pm.get(f["pmid"], {"pmid": f["pmid"]})) for f in counted) or "(なし)"
    other_lines = "\n".join(f"PMID {f['pmid']} | {pm.get(f['pmid'], {}).get('title', '')}" for f in others) or "(なし)"
    sr8 = "\n".join(f"アウトカム「{r['outcome']}」: 研究数 {sum(1 for f in counted if f['outcome'] == r['outcome'])}。バイアスリスク {GRADE_JA.get(r.get('rob'), '記載なし')}、非一貫性 {GRADE_JA.get(r.get('inconsistency'), '記載なし')}、不精確性 {GRADE_JA.get(r.get('imprecision'), '記載なし')}、"
                    f"非直接性 {GRADE_JA.get(r.get('indirectness'), '記載なし')}、その他(出版バイアスなど){GRADE_JA.get(r.get('publication_bias'), '記載なし')}。理由: " + INTERNAL.sub("", "; ".join(f"{v}" for v in (r.get("reasons") or {}).values() if v))[:1200]
                    + f"。層別: {r.get('strata') or 'なし'}。効果の要約: {r.get('effect_summary') or 'なし'}" for r in sr8_rows) or "(記入なし)"
    gl = ("推奨文: " + str(g.get("rec", "")) + "\n解説: " + strip_refmarks("".join(p["text"] for p in g.get("paragraphs", []))) + ("\n2023年版の解説が引用した文献: " + "、".join(f"PMID {p}" + (f"({who(p)})" if who(p) else "") for p in refs23) if refs23 else "")) if g else "(2023年版に、この項目の記述はない)"
    counted_pm = {f["pmid"] for f in counted}; notes = [n for n in notes if n["pmid"] not in counted_pm]   # 採用した研究は、解説に記載する研究に入れない
    note_lines = "\n".join(f"PMID {n['pmid']} | {who(n['pmid']) or '著者の記載なし'} | {n.get('title', '')} | 解説に記載する理由: {n.get('reason', '')} | 抄録: {str(n.get('abstract') or '抄録の記録なし')[:1200]}" for n in notes) or "(なし)"
    allowed = list(dict.fromkeys([f["pmid"] for f in counted] + refs23 + [n["pmid"] for n in notes]))
    citable = "\n".join(f"PMID {p}" + (f": {who(p)} {(bib.get(p) or {}).get('title', '')}".rstrip() if bib.get(p) else "") for p in allowed) or "(なし)"
    prompt = ETD_PROMPT.format(cq_title=cq["title"], P=cq["pico"].get("P", ""), I=cq["pico"].get("I", ""), C=cq["pico"].get("C", ""), O=cq["pico"].get("O", ""), studies=studies, others=other_lines, commentary=note_lines, sr8=sr8, gl=gl, citable=citable,
                               frq=FRQ_RULE if cq.get("kind") == "FRQ" else "")
    out = _ask_json(ETD_SYSTEM, prompt, 6000, model_id); keys = ("benefit_harm", "certainty", "values", "cost")
    if not str(out.get("narrative") or "").strip() and not str(out.get("rec_draft") or "").strip(): raise ValueError("AI の応答に、推奨文案と解説文案がありません")
    raw = [str(out.get("narrative") or "")[:12000], str(out.get("rec_draft") or "")[:1000]] + [str(((out.get("considerations") or {}).get(k) or {}).get("text") or "")[:3000] for k in keys] + [str(out.get("changes_from_2023") or "")[:3000]]
    txt, order = number_citations(raw, set(allowed))
    cons = {k: {"text": txt[2 + i], "evidence": [p for p in dict.fromkeys(CITE.findall(raw[2 + i])) if p in allowed]} for i, k in enumerate(keys)}
    return {"rec_draft": txt[1], "considerations": cons, "narrative": txt[0], "changes_from_2023": txt[6], "refs": [{"n": i + 1, "pmid": p, "cite": ref_text(bib.get(p))} for i, p in enumerate(order)],
            "counted": [f["pmid"] for f in counted], "uncounted": [f["pmid"] for f in others], "commentary": [n["pmid"] for n in notes], "rev": ETD_REV}


SR8_SYSTEM = ("あなたは診療ガイドライン(Minds診療ガイドライン作成マニュアル2020)の系統的レビュー担当の補助です。"
              "渡された個別研究の評価(SR-5。確定した記録、または、委員の確定前の AI下書き。各記録にIDがある)だけを根拠に、エビデンス総体(SR-8)の下書きを作り、指定のJSONのみを返してください。"
              "統合値(メタアナリシス)と絶対効果は、あなたは計算しません(ポータルが、決まった式で計算します)。下書きであり、担当の委員 2名が、それぞれ確かめて承認します。")
SR8_PROMPT = """CQ: {cq_title}
アウトカム: {outcome}

規則(Minds SR-8):
- バイアスリスク、非一貫性、不精確性、非直接性、その他(出版バイアスなど)を、0 / -1 / -2 で評価する。上昇要因は 0 / 1 / 2(RCT は 0)。
- バイアスリスクと非直接性は、個別研究の「まとめ」を総合する。結果への寄与が大きい研究を重く見る。
- 非一貫性は、研究間の効果の方向と大きさで評価する。研究が 1 件のときは、評価できない旨を理由に書き、0 とする。
- 不精確性は、症例数、イベント数、信頼区間の幅で評価する。
- エビデンスの確実性は、RCT は A から始め、減点と上昇要因を加減して、{cert} のいずれかにする。
- strata には、化学療法の分類ごとに効果の方向が異なる場合に、分類ごとの結論を書く。異ならなければ空にする。
- 各項目の理由を reasons に書き、根拠にした研究を「(PMID 12345678)」の形で文中に示す。記録の状態(AI下書き など)と、記録の ID は、書かない。記録にない内容は書かない。

JSONを1つだけ返す:
{{"rob": 0, "inconsistency": 0, "imprecision": 0, "indirectness": 0, "publication_bias": 0, "upgrade": 0, "certainty": "", "strata": "", "effect_summary": "",
  "reasons": {{"rob": "", "inconsistency": "", "imprecision": "", "indirectness": "", "publication_bias": "", "upgrade": "", "certainty": ""}}}}

--- SR-5(個別研究の評価) ---
{f45}
"""


def draft_sr8(cq, outcome, finals, papers, cert, model_id=None):
    """SR-8 の下書き。渡された SR-5(確定した記録。委員の確定前は、AI下書き。state で区別する)だけを根拠にする。値は 0/-1/-2(上昇要因は 0/1/2)と、確実性の選択肢に限る。"""
    pm = {p["pmid"]: p for p in papers}
    line = lambda f: (f"PMID {f['pmid']} | {pm.get(f['pmid'], {}).get('title', '')} / デザイン {(pm.get(f['pmid'], {}).get('chars') or {}).get('design', '')} / がん種 {(pm.get(f['pmid'], {}).get('chars') or {}).get('cancer', '')}"
                      f" / 化学療法の分類 {(pm.get(f['pmid'], {}).get('chars') or {}).get('chemo_class', '')} / バイアスリスクまとめ {((f.get('items') or {}).get('bias_summary') or {}).get('v')} / 非直接性まとめ {((f.get('items') or {}).get('ind_summary') or {}).get('v')}"
                      f" / 対照群 {(f.get('counts') or {}).get('ctrl_num')}/{(f.get('counts') or {}).get('ctrl_den')} 介入群 {(f.get('counts') or {}).get('int_num')}/{(f.get('counts') or {}).get('int_den')}"
                      f" / 効果 {(f.get('effect') or {}).get('measure')} {(f.get('effect') or {}).get('value')} [{(f.get('effect') or {}).get('ci_low')}, {(f.get('effect') or {}).get('ci_high')}]"
                      + (f"({(f.get('effect') or {}).get('ci_level')}%信頼区間)" if (f.get("effect") or {}).get("ci_level") not in (None, "", "null") else "(信頼区間の水準の記載なし)") + f" / 測定尺度 {f.get('instrument') or (f.get('study') or {}).get('instrument') or ''}")
    prompt = SR8_PROMPT.format(cq_title=cq["title"], outcome=outcome, cert=" / ".join(cert), f45="\n".join(line(f) for f in finals))
    out = normalize_sr8(_ask_json(SR8_SYSTEM, prompt, 3000, model_id), cert)
    if all(out.get(k) is None for k in ("rob", "inconsistency", "imprecision", "indirectness", "publication_bias")) and not out.get("certainty"): raise ValueError("AI の応答に、評価の値がありません")
    out["reasons"] = {k: number_citations([v], set())[0][0] for k, v in (out.get("reasons") or {}).items()}   # 理由の文に残った、内部の ID と記録の状態を除く(「(PMID 12345678)」の形の引用は、残る)
    return out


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
    text = converse(TITLE_SYSTEM, prompt, 4000, model_id, mode, region, read_timeout=110)
    try: out = _json(text)
    except ValueError: out = {"exclude": _rows(text, "exclude")}   # JSON として読めない応答(根拠の語句の中の引用符など)は、文献ごとに読み取る
    res = {str(r.get("pmid")): {**r, "decision": "除外"} for r in (out.get("exclude") or []) if isinstance(r, dict)}
    res.update({str(r.get("pmid")): r for r in (out.get("results") or []) if isinstance(r, dict)})   # 以前の形式(全ての文献を返す)も受け付ける
    return {str(it["pmid"]): res.get(str(it["pmid"])) or {"pmid": str(it["pmid"]), "decision": "抄録へ"} for it in items}   # 返されなかった文献は、抄録へ(除外しない)


# ---------- 抄録の判定(統括委員長の選択 2026-12-21「下書きを付ける」。タイトルスクリーニングを通り、論理式に当たらない文献。結果は下書きで、判定は委員が記録する) ----------
ABS_SYSTEM = "あなたは、診療ガイドラインのシステマティックレビューで、文献のタイトルと抄録による一次スクリーニングの下書きを作る。与えられた規則だけに従う。JSON だけを返す。"
ABS_PROMPT = """対象の CQ・FRQ の介入: {cq_title}(がん薬物療法に伴う末梢神経障害(CIPN)の予防または治療)

除外基準:
{exc_rules}

除外基準の「適格基準」(全ての CQ・FRQ に共通。Scope):
{criteria}

次の各文献について、タイトルと抄録を読み、対象者、介入、効果の指標、研究デザインを、上の適格基準と照らして、「採用候補」または「除外」と判定してください。
- 除外は、タイトルと抄録から、除外基準のどれか 1つに当たることが明確な場合に限る。
{extra}
- 対象の介入が、別の語で書かれている場合(対象の介入の一種、別の呼び方)は、対象の介入として扱う。
- 適格性が不明な場合、迷う場合は、「採用候補」とする(全文を読む委員が判定する)。
- 全ての文献に、判定の根拠の語句(basis。タイトルまたは抄録にある文字のまま、1か所、150字以内)を付ける。除外のときは、除外基準の番号(criterion)も付ける。

文献(PMID、タイトル、抄録):
{items}

全ての文献を、次の形式の JSON で返す: {{"results": [{{"pmid": "...", "decision": "採用候補" または "除外", "criterion": 除外のときだけ 1〜{n}, "basis": "..."}}]}}"""


def screen_abstracts(cq_title, rule, items, model_id=None, mode=None, region=None):
    """items: [{{"pmid", "title", "abstract"}}] → {{pmid: {{"decision", "criterion", "basis"}}}}(AI が返した文献だけ)。検めは title_filter.check_abstract_result で行う。
    rule: title_filter.TITLE(除外基準、適格基準、AI への指示は、タイトルスクリーニングと同じ文)。"""
    lines = "\n\n".join(f"PMID {it['pmid']}\nタイトル: {it['title']}\n抄録: {it['abstract']}" for it in items)
    prompt = ABS_PROMPT.format(cq_title=cq_title, exc_rules="\n".join(f"{i + 1}. {t}" for i, t in enumerate(rule["除外基準"])), items=lines, n=len(rule["除外基準"]),
                               criteria="\n".join(f"- {t}" for t in rule.get("適格基準") or []), extra="\n".join(f"- {t}" for t in rule.get("AI への指示") or []))
    rows = _rows(converse(ABS_SYSTEM, prompt, 4000, model_id, mode, region, read_timeout=170), "results")
    return {str(r.get("pmid")): r for r in rows if r.get("pmid") is not None}


CHECK_TITLES = [{"pmid": "1", "title": "Check item A: effect of an agent on neuropathy in a rat model"},
                {"pmid": "2", "title": "Check item B: an agent for chemotherapy-induced peripheral neuropathy in patients with cancer: a randomized controlled trial"}]   # モデルの確認用のタイトル(文献ではない。記録しない)


def check_model(model, mode, region=None):
    """モデルを実際に 1回呼び、タイトルスクリーニングの形式の応答(確認用のタイトル 2件の判定)が返ることを確かめる。返らないときは、例外。"""
    import title_filter
    out = screen_titles("確認", title_filter.TITLE, [{**t, "terms": title_filter.title_terms(t["title"])} for t in CHECK_TITLES], model_id=model, mode=mode, region=region)
    got = {k: (out.get(k) or {}).get("decision") for k in ("1", "2")}
    if not all(v in ("除外", "抄録へ") for v in got.values()): raise ValueError(f"応答が、指定の形式でない: {got}")
    return got
