"""LLM_ROB(統括委員長が 2026-12-03 に提供した LLM_ROB-main.zip)から、バイアスリスクと非直接性の判定の指示文を取り出し、ポータルの SR-5 の AI下書きが使う形(JSON)にする。
  python3 -I platform/minds/build_rob_criteria.py <LLM_ROB-main のフォルダ>      出力: platform/portal/api/rob_criteria.json
統括委員長の指示(2026-12-03):「学生のROBシステムプロンプトは取り込んでみてください」。規則 12(学生の成果物を取り込まない)の例外として、指示文だけを取り込む。
取り出すもの(rob_assess_v2.py の minds2017 版。LLM_ROB の README が「現時点 best」とする版。SR-5 の 9項目と同じ項目):
  システムプロンプト 2つ(バイアスリスク用 SYSTEM_BIAS_MINDS2017、非直接性用 SYSTEM_INDIRECTNESS)
  項目ごとの判定基準 13項目(定義、確認する論点、該当する記載が論文にない場合、スコアと判定基準)と、評価の単位の文
取り出さないもの: 判定例(few-shot)、プログラム、評価用のデータ、正解データ、実験の結果、論文(卒業研究)の原稿。
文は、原文のまま保存する。ポータルでの読み替え(統括委員長の盲検化の規則など)は、portal/api/draft45.py が行う。
rob_assess_v2.py は、実行しない(構文を解析して、文字列だけを読む)。"""
import ast, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "portal", "api", "rob_criteria.json")
# LLM_ROB の項目名 → (ポータルの項目名, LLM_ROB の文書 docs/rob1_minds2017_domain_blocks.md の番号。指示文の中の「D3a」「D1〜D7」などの参照先)
KEYS = {"random_sequence": ("randomization", "D1"), "allocation_concealment": ("concealment", "D2"), "blinding_performance": ("blinding_participants", "D3a"), "blinding_detection": ("blinding_assessors", "D3b"),
        "itt": ("itt", "D4"), "incomplete_outcome": ("incomplete_outcome", "D5"), "selective_reporting": ("selective_reporting", "D6"), "early_termination": ("early_stopping", "D7"), "other_bias": ("other_bias", "D8"),
        "ind_population": ("ind_population", ""), "ind_intervention": ("ind_intervention", ""), "ind_comparator": ("ind_comparator", ""), "ind_outcome": ("ind_outcome", "")}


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
        items[key] = {"d": d, "ja": s["ja"], "outcome_dependent": bool(s["outcome_dependent"]), "definition": s["definition"], "steps": list(s["steps"]),
                      "absent_evidence": "".join(ae) if isinstance(ae, (tuple, list)) else ae, "scoring": dict(s["scoring"])}
    out = {"source": "LLM_ROB の rob_assess_v2.py(minds2017 版)。統括委員長が 2026-12-03 に提供し、取り込みを指示した。文は原文のまま",
           "system_bias": lit("SYSTEM_BIAS_MINDS2017"), "system_indirectness": lit("SYSTEM_INDIRECTNESS"),
           "unit": {"outcome": one("この項目は評価対象アウトカムごとに判断が変わりうる"), "study": one("この項目は研究全体の属性であり")},
           "steps_header": next(c for c in consts if "確認する論点" in c).replace("#", "").strip(), "items": items}
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("項目", len(items), "/ システムプロンプト", len(out["system_bias"]), "字と", len(out["system_indirectness"]), "字 / 出力", os.path.getsize(OUT), "バイト")


if __name__ == "__main__":
    if len(sys.argv) < 2: sys.exit(__doc__)
    main(sys.argv[1])
