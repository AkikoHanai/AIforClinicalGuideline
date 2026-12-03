"""LLM_ROB(統括委員長が 2026-12-03 に提供した LLM_ROB-main.zip)から、バイアスリスクと非直接性の判定の指示文を取り出し、ポータルの SR-5 の AI下書きが使う形(JSON)にする。
  python3 -I platform/minds/build_rob_criteria.py <LLM_ROB-main のフォルダ>      出力: platform/portal/api/rob_criteria.json
統括委員長の指示(2026-12-03):「学生のROBシステムプロンプトは取り込んでみてください」。規則 12(学生の成果物を取り込まない)の例外として、指示文だけを取り込む。
取り出すもの(rob_assess_v2.py の minds2017 版。LLM_ROB の README が「現時点 best」とする版。SR-5 の 9項目と同じ項目):
  システムプロンプト 2つ(バイアスリスク用 SYSTEM_BIAS_MINDS2017、非直接性用 SYSTEM_INDIRECTNESS)
  項目ごとの判定基準 13項目(定義、確認する論点、該当する記載が論文にない場合、スコアと判定基準)と、評価の単位の文
取り出さないもの: 判定例(few-shot)、プログラム、評価用のデータ、正解データ、実験の結果、論文(卒業研究)の原稿。
統括委員長の指示(2026-12-03):「判定基準の中に、運動介入やがんサバイバーを例にした文は全てのぞいて」。該当する文を除く(REMOVE)。除いた後に、該当の語(BANNED)が残っていれば、止める。
盲検化の 2項目は、値の基準(該当する記載が論文にない場合、スコアと判定基準)を取り出さない(統括委員長の盲検化の規則に置き換えるため、使わない。運動の介入を例にした文を含む)。
ほかの文は、原文のまま保存する。ポータルでの読み替え(統括委員長の盲検化の規則など)は、portal/api/draft45.py が行う。
rob_assess_v2.py は、実行しない(構文を解析して、文字列だけを読む)。"""
import ast, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "portal", "api", "rob_criteria.json")
# LLM_ROB の項目名 → (ポータルの項目名, LLM_ROB の文書 docs/rob1_minds2017_domain_blocks.md の番号。指示文の中の「D3a」「D1〜D7」などの参照先)
KEYS = {"random_sequence": ("randomization", "D1"), "allocation_concealment": ("concealment", "D2"), "blinding_performance": ("blinding_participants", "D3a"), "blinding_detection": ("blinding_assessors", "D3b"),
        "itt": ("itt", "D4"), "incomplete_outcome": ("incomplete_outcome", "D5"), "selective_reporting": ("selective_reporting", "D6"), "early_termination": ("early_stopping", "D7"), "other_bias": ("other_bias", "D8"),
        "ind_population": ("ind_population", ""), "ind_intervention": ("ind_intervention", ""), "ind_comparator": ("ind_comparator", ""), "ind_outcome": ("ind_outcome", "")}

# 除く文(項目, 欄, 除く文字列)。文の全体が例のときは、文を除く。基準の文の中の例は、その部分だけを除く(基準の文を残すため)。
REMOVE = [("blinding_participants", "steps", "Q2. 運動・身体活動・リハビリ・生活指導など、参加者の盲検化が構造的に不可能な介入か？"),
          ("ind_population", "definition", "\n例）CQでは18〜64歳のがんサバイバーを対象としているが、研究では年齢制限を設けていない（高齢者を含む）。"),
          ("ind_comparator", "definition", "\n例）CQの対照は「運動なし（通常ケア）」だが、研究の対照が「別の運動プログラム」。"),
          ("ind_comparator", "scoring", "（例：対照も運動介入）")]
BANNED = ("運動", "サバイバー", "身体活動", "リハビリ", "生活指導", "行動介入")
BLINDING = ("blinding_participants", "blinding_assessors")


def main(folder):
    tree = ast.parse(open(os.path.join(folder, "rob_assess_v2.py"), encoding="utf-8").read()); top = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name): top[node.targets[0].id] = node.value
    lit = lambda name: ast.literal_eval(top[name])
    specs = {**lit("DOMAIN_SPECS_MINDS2017_BIAS"), **lit("INDIRECTNESS_SPECS")}
    if set(specs) != set(KEYS): sys.exit(f"項目が、想定と異なります: {sorted(set(specs) ^ set(KEYS))}")
    block = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "domain_block"); consts = [n.value for n in ast.walk(block) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    one = lambda mark: next(c for c in consts if mark in c).split("\n")[-1]   # 「## 評価の単位」の見出しの次の行
    items = {}
    for k, (key, d) in KEYS.items():
        s = specs[k]; ae = s["absent_evidence"]
        items[key] = {"d": d, "ja": s["ja"], "outcome_dependent": bool(s["outcome_dependent"]), "definition": s["definition"], "steps": list(s["steps"])}
        if key not in BLINDING: items[key].update({"absent_evidence": "".join(ae) if isinstance(ae, (tuple, list)) else ae, "scoring": dict(s["scoring"])})
    for key, field, text in REMOVE:
        v = items[key][field]
        if field == "steps":
            if v.count(text) != 1: sys.exit(f"除く文が、見つかりません: {key} {text}")
            v.remove(text)
        elif field == "scoring":
            hit = [k_ for k_, x in v.items() if text in x]
            if len(hit) != 1: sys.exit(f"除く文が、見つかりません: {key} {text}")
            v[hit[0]] = v[hit[0]].replace(text, "")
        else:
            if v.count(text) != 1: sys.exit(f"除く文が、見つかりません: {key} {text}")
            items[key][field] = v.replace(text, "")
    out = {"source": "LLM_ROB の rob_assess_v2.py(minds2017 版)。統括委員長が 2026-12-03 に提供し、取り込みを指示した。運動の介入・がんサバイバーを例にした文を除いた(統括委員長の指示 2026-12-03)。ほかの文は原文のまま",
           "system_bias": lit("SYSTEM_BIAS_MINDS2017"), "system_indirectness": lit("SYSTEM_INDIRECTNESS"),
           "unit": {"outcome": one("この項目は評価対象アウトカムごとに判断が変わりうる"), "study": one("この項目は研究全体の属性であり")},
           "steps_header": next(c for c in consts if "確認する論点" in c).replace("#", "").strip(), "items": items}
    left = [w for w in BANNED if w in json.dumps({k_: v_ for k_, v_ in out.items() if k_ != "source"}, ensure_ascii=False)]   # 指示文の全体(出典の注記を除く)
    if left: sys.exit(f"運動の介入・がんサバイバーの語が、残っています: {left}")
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("項目", len(items), "/ システムプロンプト", len(out["system_bias"]), "字と", len(out["system_indirectness"]), "字 / 出力", os.path.getsize(OUT), "バイト")


if __name__ == "__main__":
    if len(sys.argv) < 2: sys.exit(__doc__)
    main(sys.argv[1])
