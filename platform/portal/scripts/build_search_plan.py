"""検索計画(platform/data/search_plan.json)を作る。
  python3 platform/portal/scripts/build_search_plan.py
統括委員長の指示(2026-11-30): 検索式は、共通＋介入成分名(なるべくMesh)のルールに従う。
共通は、前回Scope の ASCO の式の P節と C節。介入成分名は、MeSH の見出し語がある成分は "見出し語"[Mesh]、ない成分(牛車腎気丸、ミロガバリン、メコバラミン)は成分名。見出し語は PubMed で確認した(2026-11-30)。
統括委員長の指定(2026-12-02): ビタミンB12 は mecobalamin。F1 に、mecobalamin の検索(F1-M2)を加えた。"Vitamin B 12"[Mesh] の検索(F1-M1)は、残している。
検索期間は 2026年11月30日まで(統括委員長の指示 2026-11-30。2026-11-20 の決定の 10月1日から延ばした)。開始日は、前回の検索の終了日の翌日。2026-11-29 までの式(前回の式と案)は、OLD に記録として残す。"""
import json, os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
END = "2026/11/30"
P = '((survivor OR (survivor AND cancer) OR "cancer survivor" OR cancer))'
C = ('((neuropathy OR "neuropathy" OR "neuropathies" OR chemotherapy-induced OR "chemotherapy-induced neuropathy" OR "chemotherapy-induced peripheral neuropathy" OR CIPN '
     'OR peripheral nervous system/drug effects OR peripheral nerve diseases/chemically induced OR antineoplastic agents/adverse effects OR neoplasms/drug therapy OR neoplasms/complications))')
asco = lambda term: f"{P} AND {C} AND {term}"
A = "ASCO の式(P・C)+介入語"; T = "手引き2017 の式"
GL = "2023年版 第1章5「文献検索」と CQ の解説の記載(検索期間 2021年6月)"
NSAIDS = ('Cancer peripheral (neuropathy OR neurotoxi*) ("non steroidal anti inflammatory drugs" OR NSAIDs OR Aspirin OR Acemetacin OR Ampiroxicam OR Ibuprofen OR Indometacin OR Ethenzamide OR Etodolac '
          'OR Oxaprozin OR Zaltoprofen OR Diclofenac OR Sulindac OR Celecoxib OR Tiaprofenic acid OR Nabumetone OR Naproxen OR Piroxicam OR Pranoprofen OR Flufenamic acid OR Mefenamic acid OR Meloxicam '
          'OR Loxoprofen OR Lornoxicam OR Ketoprofen OR Sodium salicylate) (effect OR management OR treat* OR therapy) NOT diabet*')

# (id, CQ, フォルダ, 式, 式の種類, 式の出典, 確認済みか, 前回の終了, 開始日, 開始日の根拠, 注意)
S = [
 ("P1-1", "P1", "CQ1-牛車腎気丸", "goshajinkigan (neuropathy OR neurotoxi*) (prevent* OR management* OR effect*)", T, "2023年版の委員ワークシート(PubMed 2020〜2021.6、53件)", True, "2021-06", "2021/07/01", "前回の検索の終了月(2021年6月)の翌月", []),
 ("P2-1", "P2", "CQ1-プレガバリン", asco("Pregabalin"), A, "検索過程 プレガバリン・ミロガバリン.docx(治療の CQ と同じ文書。予防の CQ だけの記録はない)", True, "2021-08-12", "2021/08/13", "前回の検索の終了日(2021年8月12日)の翌日", []),
 ("P2-2", "P2", "CQ1-プレガバリン", asco("Mirogabalin"), "案(予防にミロガバリンを加える)", "統括委員長の決定(2026-11-27): 予防のガバペンチノイドに、ミロガバリンを加える。2023年版の予防の CQ はプレガバリンだけで、ミロガバリンの予防の検索の記録はない。介入語は、治療の検索(T3-2)と同じ語", False, "", "2021/08/13", "案: プレガバリン(P2-1)と同じ開始日。期間を置かない場合も、件数は同じ(PubMed コネクタ 2026-11-27: どちらも 21 件)", ["介入語(Mirogabalin)と開始日を、統括委員長が確認する。確認まで、検索を実行しない", "T3-2(治療)と同じ式のため、同じ文献が、予防と治療の両方に入る"]),
 ("P3-1", "P3", "CQ1-カルニチン-アセチル‒L‒カルニチン", asco("Acetyl-L-carnitine"), A, "カルニチン 平山検索過程.docx(検索式1)", True, "2021-06-30", "2021/07/01", "前回の検索の終了日(2021年6月30日)の翌日", ["2023年版は「検索式2」でも検索している(2件)。検索式2 の式は記録に残っていない"]),
 ("N1-1", "N1", "CQ1-冷却・圧迫", asco("Cryotherapy"), A, "検索過程_冷却_山田華井.docx「検索式: ASCO 検索式(Cryotherapy のみ)」", True, "2021-08-03", "2021/08/04", "前回の検索の日(2021年8月3日)の翌日", []),
 ("N1-2", "N1", "CQ1-冷却・圧迫", asco('"Compression Bandages"[Mesh]'), A, "圧迫の 2023年版の検索式は記録に残っていない。介入語は委員会提示の語", False, "", "2021/07/01", GL, ["圧迫の前回の式と検索の終了日を確認する"]),
 ("N1-3", "N1", "CQ1-冷却・圧迫", asco('(Cryotherapy OR cooling OR "frozen glove*" OR compression OR "Compression Bandages"[Mesh])'), "案(2023年版の引用文献で再現率を確認した式)", "冷却と圧迫を 1つの式にした案。2023年版の冷却・圧迫の引用文献 13件のうち 11件を拾う(拾えない 2件は、ASCOガイドラインとメタアナリシス)。N1-1(冷却)と N1-2(圧迫)を置き換える。統括委員会の承認が必要", False, "2021-08-03", "2021/07/01", "圧迫の前回の検索の終了日が記録にないため、冷却の終了日(2021年8月3日)より前の 2021/07/01。重複は取り込みのときに除く", ["案である。N1-1 と N1-2 の代わりに使う場合は、統括委員会の承認が必要", "「Cryotherapy」だけでは、「regional cooling」の論文(Sato 2016、PMID 27891244)を拾えない。「cooling」「frozen glove*」を加えた"]),
 ("N2-1", "N2", "CQ1-運動", asco('("Exercise"[Mesh] OR "Exercise Therapy"[Mesh])'), A, "【運動】検索過程.docx は C の部分だけが記録に残っている(867件)。介入語は委員会提示の語", False, "2021-09-04", "2021/09/05", "前回の検索の終了日(2021年9月4日)の翌日", ["運動の前回の式(介入語の部分)を、検索過程の原本で確認する"]),
 ("N3-1", "N3", "CQ1-鍼灸", asco("acupuncture"), A, "検索式.docx", True, "2021", "2021/07/01", GL, ["記録の検索期間は「2019,9から2021」で、終了の月日がない。開始日を確認する"]),
 ("T1-1", "T1", "CQ2-デュロキセチン", asco("(duloxetine)"), A, "検索過程 武井_デュロキセチン.docx、検索過程 神林＿デュロキセチン.docx", True, "2021-12-12", "2021/12/13", "前回の検索の終了日(2021年12月12日)の翌日", []),
 ("T2-1", "T2", "CQ2-アミトリプチリン", asco("amitriptyline/ketamine"), A, "前回Scope(2021-07-02)の ASCO の式の介入語「amitriptyline/ketamine」(担当者が該当しない用語を省いてよい、と前回Scope に記載)。2023年版の検索過程の記録はない", True, "", "2021/07/01", GL, ["「amitriptyline/ketamine」は MeSH になく、PubMed は語句として検索する。2021/07〜2026/10 の件数は 0 に近い(コネクタでの確認: 0 件)。アミトリプチリン全般を拾う案は T2-2"]),
 ("T2-2", "T2", "CQ2-アミトリプチリン", asco("amitriptyline"), "案(アミトリプチリン全般)", "T2-1 は、外用ゲル(amitriptyline/ketamine)の語句で、アミトリプチリンの内服の文献を拾えない。「amitriptyline」を介入語にした案。統括委員会の承認が必要", False, "", "2021/07/01", GL, ["案である。T2-1 の代わりに使う場合は、統括委員会の承認が必要"]),
 ("T3-1", "T3", "CQ2-プレガバリン", asco("Pregabalin"), A, "検索過程 プレガバリン・ミロガバリン.docx", True, "2021-08-12", "2021/08/13", "前回の検索の終了日(2021年8月12日)の翌日", []),
 ("T3-2", "T3", "CQ2-ミロガバリン", asco("Mirogabalin"), A, "検索過程 プレガバリン・ミロガバリン.docx は、プレガバリンの式だけが記録に残っている。介入語は仮の語", False, "2021-08-12", "2021/08/13", "前回の検索の終了日(2021年8月12日)の翌日", ["ミロガバリンの前回の式を、検索過程の原本で確認する"]),
 ("N4-1", "N4", "CQ2-運動", asco('("Exercise"[Mesh] OR "Exercise Therapy"[Mesh])'), A, "【運動】検索過程.docx は C の部分だけが記録に残っている(867件)。介入語は委員会提示の語", False, "2021-09-04", "2021/09/05", "前回の検索の終了日(2021年9月4日)の翌日", ["運動の前回の式(介入語の部分)を、検索過程の原本で確認する"]),
 ("N5-1", "N5", "CQ2-鍼灸", asco("acupuncture"), A, "検索式.docx", True, "2021", "2021/07/01", GL, ["記録の検索期間は「2019,9から2021」で、終了の月日がない。開始日を確認する"]),
 ("F1-1", "F1", "CQ2-ビタミン-B12", asco('"Vitamin B 12"[Mesh]'), A, "CIPN SR_VB12 検索過程.docx に式が残っていない(2023年版は手引き2017 の式で 2016年6月〜2021年6月)。介入語は委員会提示の語", False, "2021-06", "2021/07/01", "前回の検索の終了月(2021年6月)の翌月", ["ビタミンB12 の前回の式(手引き2017 の式)を確認する"]),
 ("F2-1", "F2", "CQ2-非ステロイド性消炎鎮痛薬-NSAIDs", NSAIDS, T, "NSAIDs 松坂 検索式記録.docx", True, "2021-06-30", "2021/07/01", "前回の検索の終了日(2021年6月30日)の翌日", []),
 ("F3-1", "F3", "CQ2-オピオイド", asco('"Analgesics, Opioid"[Mesh]'), A, "2023年版の検索過程の記録がない(2023年版は手引き2017 の式)。介入語は委員会提示の語", False, "", "2021/07/01", GL, ["オピオイドの前回の式(手引き2017 の式)と検索の終了日を確認する"]),
 ("F4-1", "F4", "CQ2-薬物の併用療法", asco('("combination therapy" OR "combined therapy")'), A, "統括委員長の指示(2026-11-22): 併用療法の語は combination therapy / combined therapy。P節・C節は ASCO の式。前回の式の記録はない", False, "", "2021/07/01", GL, ["件数が 8,000 件を超える(コネクタでの確認: 8,305 件)。ASCO の C 節が「neoplasms/drug therapy」などの MeSH を含み、がん薬物療法の文献の大半に当たり、「combination therapy」はがん薬物療法の一般的な語のため。ポータルに登録できない", "絞り込んだ案は F4-2"]),
 ("F4-2", "F4", "CQ2-薬物の併用療法", '((survivor OR (survivor AND cancer) OR "cancer survivor" OR cancer)) AND ("combination therapy"[tiab] OR "combined therapy"[tiab]) AND (neuropathy[tiab] OR "chemotherapy-induced peripheral neuropathy"[tiab] OR CIPN[tiab])', "案(神経障害の語をタイトル・抄録に限定した式)", "F4-1 の C 節を、タイトル・抄録の神経障害の語に限定した案。コネクタでの確認では 57 件(2021/07〜2026/10)。CIPN の語に限ると 11 件。統括委員会の承認が必要", False, "", "2021/07/01", GL, ["案である。F4-1 の代わりに使う場合は、統括委員会の承認が必要。前回の式ではない"]),
]

OLD = S   # 2026-11-29 までの式(前回の式と案)。search_plan.json の replaced に、記録として残す
RULE = "共通+介入成分名(MeSH の見出し語と、成分名の語)"; RULE_N = "共通+介入成分名(MeSH の見出し語がない成分)"
NSAID_WORDS = '"non steroidal anti inflammatory drugs" OR NSAIDs OR aspirin OR acemetacin OR ampiroxicam OR ibuprofen OR indometacin OR ethenzamide OR etodolac OR oxaprozin OR zaltoprofen OR diclofenac OR sulindac OR celecoxib OR "tiaprofenic acid" OR nabumetone OR naproxen OR piroxicam OR pranoprofen OR "flufenamic acid" OR "mefenamic acid" OR meloxicam OR loxoprofen OR lornoxicam OR ketoprofen OR "sodium salicylate"'
SRC = "統括委員長の指示(2026-11-30): 共通＋介入成分名(なるべくMesh)。統括委員長の決定(2026-12-10): MeSH の見出し語だけでなく、成分名の語(タイトル・抄録などの全ての項目)も加える。件数は、PubMed で確認した(2026-12-10)"
# (以前の検索の ID, 新しい ID, 介入成分名, MeSH の見出し語か, 実行するか, 件数(2026-11-30 PubMed), 注意)
MAP = [("P1-1", "P1-M1", "goshajinkigan", False, True, 18, ["牛車腎気丸は MeSH の見出し語がない(補助概念 gosha-jinki-gan)。成分名で検索する"]),
       ("P2-1", "P2-M1", '("Pregabalin"[Mesh] OR pregabalin)', True, True, 74, []), ("P2-2", "P2-M2", "Mirogabalin", False, True, 21, ["ミロガバリンは MeSH の見出し語がない(補助概念)。成分名で検索する"]),
       ("P3-1", "P3-M1", '("Acetylcarnitine"[Mesh] OR acetylcarnitine OR "acetyl-L-carnitine")', True, True, 14, []), ("N1-1", "N1-M1", '("Cryotherapy"[Mesh] OR cryotherapy)', True, True, 246, []), ("N1-2", "N1-M2", '("Compression Bandages"[Mesh] OR compression)', True, True, 1630, []),
       ("N2-1", "N2-M1", '("Exercise"[Mesh] OR "Exercise Therapy"[Mesh] OR exercise)', True, True, 2237, []), ("N3-1", "N3-M1", '("Acupuncture Therapy"[Mesh] OR acupuncture)', True, True, 749, []),
       ("T1-1", "T1-M1", '("Duloxetine Hydrochloride"[Mesh] OR duloxetine)', True, True, 117, []), ("T2-1", "T2-M1", '("Amitriptyline"[Mesh] OR amitriptyline)', True, True, 31, []),
       ("T3-1", "T3-M1", '("Pregabalin"[Mesh] OR pregabalin)', True, True, 74, []), ("T3-2", "T3-M2", "Mirogabalin", False, True, 21, ["ミロガバリンは MeSH の見出し語がない(補助概念)。成分名で検索する"]),
       ("N4-1", "N4-M1", '("Exercise"[Mesh] OR "Exercise Therapy"[Mesh] OR exercise)', True, True, 2237, []), ("N5-1", "N5-M1", '("Acupuncture Therapy"[Mesh] OR acupuncture)', True, True, 749, []),
       ("F1-1", "F1-M1", '("Vitamin B 12"[Mesh] OR "vitamin B 12")', True, True, 55, []),
       ("F1-1", "F1-M2", "mecobalamin", False, True, 20, ["統括委員長の指定(2026-12-02): ビタミンB12 は mecobalamin。mecobalamin は MeSH の見出し語がない(補助概念)。成分名で検索する",
                                                         "件数は、2026-12-10 に数え直して 20(2026-12-02 は 19)。F1-M1 と合わせた、重複を除く件数は 70。2026-12-02 の確認: 19件のうち 14件は、F1-M1(\"Vitamin B 12\"[Mesh]。同じ期間で 45件)に含まれない。F1-M1 の 45件のうち、タイトル・抄録に mecobalamin がある文献は 2件、methylcobalamin がある文献は 5件"]),
       ("F2-1", "F2-M1", '("Anti-Inflammatory Agents, Non-Steroidal"[Mesh] OR ' + NSAID_WORDS + ')', True, True, 3155, ["成分名の語は、2023年版の検索式(手引き2017 の式)の NSAIDs の語。件数 3,155 は、2026-12-10 に PubMed コネクタで数えた(コネクタの演算子の数の上限(20)のため、介入語を分けて検索し、PMID を突き合わせて重複を除いた)。MeSH の見出し語だけの式は 357件。語 NSAIDs は、PubMed が、薬理作用(Pharmacological Action)の索引にも広げる"]),
       ("F3-1", "F3-M1", '("Analgesics, Opioid"[Mesh] OR opioid)', True, True, 1439, []),
       ("F4-1", "F4-M1", '("Drug Therapy, Combination"[Mesh:NoExp] OR "combination therapy"[tiab] OR "combined therapy"[tiab]) AND ("Peripheral Nervous System Diseases/chemically induced"[Mesh] OR CIPN OR "chemotherapy-induced peripheral neuropathy" OR "chemotherapy-induced neuropathy" OR "chemotherapy-related neuropathy" OR "chemotherapy-induced neurotoxicity") NOT "combination chemotherapy"[tiab]', True, True, 14,
        ["統括委員長の指示(2026-11-30): Combination を必須、CIPN に対するもの、がんの併用化学療法(combination cancer chemotherapy)を除外する",
         "Combination: MeSH の見出し語(下位の見出し語「Antineoplastic Combined Chemotherapy Protocols」を含めない指定 NoExp)、またはタイトル・抄録の combination therapy / combined therapy。CIPN: MeSH の「Peripheral Nervous System Diseases/chemically induced」、または CIPN 特異的用語(A群)。除外: タイトル・抄録の combination chemotherapy",
         "3条件を MeSH の見出し語だけで書くと 0 件になる(下の「併用療法の条件ごとの件数」)。件数 14 は、PubMed コネクタの演算子の上限のため、共通の部分を同値の短い式((survivor OR cancer))に置き換えて数えた"])]
S = []; COUNTS = {}
ITEM_COUNTS = {"P1": 18, "P2": 85, "P3": 14, "N1": 1862, "N2": 2237, "N3": 749, "T1": 117, "T2": 31, "T3": 85, "N4": 2237, "N5": 749, "F1": 70, "F2": 3155, "F3": 1439, "F4": 14}   # 項目ごとの件数(同じ項目の 2つの検索の重複を除く。PubMed コネクタ、2026-12-10、検索期間 2026/11/30 まで)
ITEM_COUNTS_MESH = {"P1": 18, "P2": 50, "P3": 7, "N1": 162, "N2": 1113, "N3": 333, "T1": 40, "T2": 12, "T3": 50, "N4": 1113, "N5": 333, "F1": 61, "F2": 357, "F3": 868, "F4": 14}   # 以前の式(MeSH の見出し語だけ。第2回)の、項目ごとの件数(同じ日、同じ期間で数えた)
for old_id, new_id, term, mesh, ok, n, notes in MAP:
    o = next(x for x in OLD if x[0] == old_id); COUNTS[new_id] = n
    S.append((new_id, o[1], o[2], asco(term), RULE if mesh else RULE_N, SRC, ok, o[7], o[8], o[9], notes))

plan = json.load(open(os.path.join(ROOT, "governance", "approved_plan.json"), encoding="utf-8"))
names = {it["id"]: it["名称"] for it in plan["SR項目"] + plan["FRQ項目"]}; dirs = {d for it in plan["SR項目"] + plan["FRQ項目"] for d in it["dir"]}
out = []
for sid, cq, d, q, kind, src, ok, prior_end, start, basis, notes in S:
    assert cq in names and d in dirs and q.count("(") == q.count(")"), sid
    out.append({"id": sid, "cq": cq, "cq_name": names[cq], "dir": d, "database": "PubMed", "query": q, "formula_kind": kind, "formula_source": src, "confirmed": ok, "prior_end": prior_end,
                "start": start, "start_basis": basis, "end": END, "notes": notes, "full_query": f'({q}) AND ("{start}"[dp] : "{END}"[dp])'})
for s_ in out: s_["proposal"] = False   # 案はない(全ての式が、規則で決まる)
assert {s["cq"] for s in out} == set(names)
_old = os.path.join(ROOT, "data", "search_plan.json"); _keep = {k: v for k, v in (json.load(open(_old, encoding="utf-8")) if os.path.exists(_old) else {}).items() if k not in ("decision", "date_field", "searches", "replaced", "counts_2026-11-30", "counts_2026-12-10", "sr_version")}   # 確認結果(mesh_check、count_check、recall_check)は残す
json.dump({**_keep, "sr_version": "2026-12-10 第3回(検索式に、成分名の語を加えた。検索期間 2026/11/30 まで)",   # SR の版(統括委員長の指示 2026-11-30: 11月30日付で再SR)。版を変えると、setup_portal.sh が、プログラムが登録した検索の記録と、データベース検索の文献を除いて、検索し直す。第2回: 2026-12-01 の実行で、以前に取り込んだ検索の記録(以前の式)と文献が除かれなかったため、やり直す
           "decision": "統括委員長の指示(2026-11-30): 検索式は、共通＋介入成分名(なるべくMesh)のルールに従う。統括委員長の決定(2026-12-10): MeSH の見出し語だけでなく、成分名の語(タイトル・抄録などの全ての項目)も加える。併用療法の式は、現行のまま。検索期間は 2026年11月30日まで(2026-11-30 に、10月1日から延ばした)。開始日は、前回の検索の終了日の翌日(終了が月だけの記録は翌月の 1 日)",
           "counts_2026-12-10": {"period_end": "2026/11/30", "by": "PubMed コネクタ(2026-12-10)で、全 19 検索の式と期間をそのまま検索した件数。共通の部分は、PubMed の解釈(query translation)が同じになる短い式((survivor OR cancer) と、neuropathy の語に含まれる句を除いた式)に置き換えた。F2-M1(NSAIDs)は、コネクタの演算子の数の上限(20)のため、介入語を分けて検索し、PMID を突き合わせて重複を除いた(3,046 + 109)。項目ごとの件数は、同じ項目の 2つの検索を OR で結んで数えた",
                                 "counts": COUNTS, "項目ごとの件数(重複を除く)": ITEM_COUNTS, "項目ごとの件数の合計": sum(ITEM_COUNTS.values()),
                                 "以前の式(MeSH の見出し語だけ)の項目ごとの件数(同じ日、同じ期間)": ITEM_COUNTS_MESH, "以前の式の項目ごとの件数の合計": sum(ITEM_COUNTS_MESH.values())},
           "counts_2026-11-30": {"period_end": "2026/10/01(件数を数えた時の検索期間の終わり。2026/11/30 までの件数は、実行した時の検索の記録に出る)", "by": "式と期間をそのまま検索した件数。P1-M1・P2-M1・P3-M1・N1-M1・N3-M1・N5-M1・T1-M1・T2-M1・T3-M1・F2-M1・F4-M1 は PubMed コネクタ(2026-11-30)。N1-M2・N2-M1・N4-M1・F1-M1・F3-M1 は 2026-11-22 の件数、P2-M2・T3-M2 は 2026-11-27 の件数(式が同じ)。F1-M2 は 2026-12-02 の件数(検索期間 2026/11/30 まで)。件数は、MeSH の見出し語だけの式(2026-12-10 に成分名の語を加える前)のもの",
                                 "比較(同じ期間。以前の式の件数は 2026-11-22・11-27 の記録)": {"プレガバリン": "成分名 73 → MeSH 34", "アセチルLカルニチン": "成分名 14 → MeSH 7", "冷却": "成分名 242 → MeSH 128", "鍼灸": "成分名 734 → MeSH 327", "デュロキセチン": "成分名 114 → MeSH 40", "ミロガバリン": "成分名 21、補助概念の指定 9", "牛車腎気丸": "手引き2017 の式 19、成分名 18、補助概念の指定 6", "NSAIDs": "手引き2017 の式 22 → MeSH 355", "アミトリプチリン": "amitriptyline/ketamine 31 → MeSH 12"},
                                 "併用療法の条件ごとの件数(2021/07/01〜2026/10/01)": {"共通 AND Drug Therapy, Combination[Mesh]": 25840, "共通 AND Drug Therapy, Combination[Mesh:NoExp](がんの併用化学療法の見出し語を含めない)": 528,
                                                                             "Combination[Mesh] AND CIPN(MeSH または A群)": 119, "同 NOT Antineoplastic Combined Chemotherapy Protocols[Mesh]": 0, "Combination[Mesh:NoExp] AND CIPN(MeSH または A群)": 0,
                                                                             "Combination[Mesh:NoExp] AND (neuropathy / neuropathic / neurotoxicity[tiab] または Peripheral Nervous System Diseases[Mesh])": 8,
                                                                             "採用した式(Combination は MeSH NoExp または語、CIPN は MeSH または A群、combination chemotherapy の語を除外)": 14}},
           "replaced": [{"id": o[0], "cq": o[1], "query": o[3], "formula_kind": o[4]} for o in OLD],
           "date_field": "dp(出版日。2023年版の記録と同じ)", "searches": out}, open(os.path.join(ROOT, "data", "search_plan.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(len(out), "検索(案を除く", sum(not s["proposal"] for s in out), "。確認済み", sum(s["confirmed"] for s in out), "/ 未確認", sum(not s["confirmed"] and not s["proposal"] for s in out), "/ 案", sum(s["proposal"] for s in out), ")")

