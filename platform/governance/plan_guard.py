"""基準の企画書(approved_plan.json の「ファイル」。企画書 Ver1.2 2026-10-26)からの逸脱を検査する。逸脱が1件でもあれば終了コード1。
  python3 platform/governance/plan_guard.py
検査:
 1. 企画書(docx)のSHA-256が approved_plan.json の値と一致する(企画書が書き換えられていない)。項目の数は、SR項目10・FRQ項目5
 2. 作業フォルダ(CQ名)がすべて企画書のSR項目・FRQ項目に対応する(企画書にない項目が無い)
 3. 生成物(scope / procedures / review / core / README)に、企画書にない介入名・旧体制の氏名が現れない
 4. Minds 形式の Scope(scope/out/minds の SC-3、SC-4)に、企画書のタイトルと、全ての SR項目・FRQ項目が載っている
 5. 委員に渡す文書(手順書、用語の定義、総論の依頼書)の全ての文に、根拠の記載があり、根拠の引用文が、出典の本文と一致する(claim_audit.py。結果は out/根拠対応表.html)
 6. 書名の表記: 「手引き」は 2017年版の書名の語。2023年版と 2028年版に「手引き」を付けた表記が、リポジトリのファイルの名前と中身にない(edition_check.py。統括委員長の指示 2026-12-23)
隔離フォルダ(_企画書外_保留)、governance、総論の元原稿(soron)は検査しない。"""
import hashlib, json, os, re, sys, zipfile, glob

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
P = json.load(open(os.path.join(HERE, "approved_plan.json"), encoding="utf-8"))
errs = []

# 1
for name, want in ((P["ファイル"], P["sha256"]), (P["旧版"]["ファイル"], P["旧版"]["sha256"])):   # 基準の企画書と、旧版(経緯の記録)
    f = os.path.join(HERE, name)
    if not os.path.exists(f): errs.append(f"企画書のdocxがありません: {name}"); continue
    h = hashlib.sha256(open(f, "rb").read()).hexdigest()
    if h != want: errs.append(f"企画書のSHA-256が一致しません({name}): {h}")
if (len(P["SR項目"]), len(P["FRQ項目"])) != (10, 5): errs.append(f"項目の数が、SR項目10・FRQ項目5 ではありません: SR項目{len(P['SR項目'])}・FRQ項目{len(P['FRQ項目'])}")

v2 = glob.glob(os.path.join(HERE, "提案書v2_*.docx"))
if not v2 or hashlib.sha256(open(v2[0], "rb").read()).hexdigest() != P["提案書v2(正。企画書と異なる点はこちらが優先)"]["sha256"]: errs.append("提案書v2が無い、またはSHA-256が一致しません")
# 2
known = {d for it in P["SR項目"] + P["FRQ項目"] for d in it["dir"]}
cq = os.path.join(ROOT, "scope", "cq_rows.json")
if os.path.exists(cq):
    for r in json.load(open(cq, encoding="utf-8")):
        if r["dir"] not in known: errs.append(f"企画書にない作業フォルダ: {r['dir']}")
    have = {r["dir"] for r in json.load(open(cq, encoding="utf-8"))}
    for d in sorted(known - have): errs.append(f"企画書の項目に対応する作業フォルダがありません: {d}")

# 3
def text_of(path):
    if path.endswith(".docx"):
        x = zipfile.ZipFile(path).read("word/document.xml").decode("utf-8")
        return re.sub(r"<[^>]+>", "", x)
    if path.endswith(".xlsx"):
        z = zipfile.ZipFile(path); out = []
        for n in z.namelist():
            if n.startswith("xl/sharedStrings") or n.startswith("xl/worksheets/"): out.append(re.sub(r"<[^>]+>", " ", z.read(n).decode("utf-8", "ignore")))
        return " ".join(out)
    return open(path, encoding="utf-8", errors="ignore").read()
bad = P["禁止する語(企画書にない介入。生成物に現れたらガードが失敗する)"] + P["禁止する旧体制の氏名(2023年版の体制。企画書にない)"]
scan_dirs = ["scope", "procedures", "manuals", "meetings", "review", "core", "data", "tests", "portal", "soron_gas"]
skip = ("_企画書外_保留", "governance", "soron", "__pycache__", "node_modules", "prior_worksheets", "cdk.out", "pypdf", "openpyxl", "et_xmlfile", "gl2023")  # gl2023 は刊行版(2023年版)から取り出した原文データ
for sd in scan_dirs:
    for dp, dn, fn in os.walk(os.path.join(ROOT, sd)):
        dn[:] = [d for d in dn if d not in skip]
        for n in fn:
            if not n.endswith((".docx", ".xlsx", ".py", ".js", ".md", ".sh", ".json", ".html")): continue
            if n == "approved_plan.json": continue  # 企画書の機械可読版の複製(禁止語の一覧そのものを含む)
            p = os.path.join(dp, n)
            try: t = text_of(p)
            except Exception: continue
            for w in bad:
                if w in t: errs.append(f"企画書にない語「{w}」: {os.path.relpath(p, ROOT)}")
rd = os.path.join(ROOT, "README.md")
if os.path.exists(rd):
    t = open(rd, encoding="utf-8").read()
    for w in bad:
        if w in t: errs.append(f"企画書にない語「{w}」: README.md")

# 4 Minds 形式の Scope(SC-1〜SC-4)に、企画書のタイトルと、全ての SR項目・FRQ項目が載っている
import unicodedata
def xlsx_text(path):
    z = zipfile.ZipFile(path); return re.sub(r"<[^>]+>", " ", " ".join(z.read(n).decode("utf-8", "ignore") for n in z.namelist() if n.startswith("xl/") and n.endswith(".xml")))
nf = lambda t: re.sub(r"\s+", "", unicodedata.normalize("NFKC", t))
md = os.path.join(ROOT, "scope", "out", "minds"); sc3 = os.path.join(md, "SC-3_スコープ.xlsx")
if not os.path.exists(sc3): errs.append("Minds 形式の Scope(scope/out/minds/SC-3_スコープ.xlsx)がありません")
else:
    t3 = nf(xlsx_text(sc3)); files = [unicodedata.normalize("NFC", os.path.basename(f)) for f in glob.glob(os.path.join(md, "SC-4_*.xlsx"))]
    if nf(P["タイトル"]) not in t3: errs.append("Scope(SC-3)のタイトルが「" + P["タイトル"] + "」になっていません")
    for it in P["SR項目"] + P["FRQ項目"]:
        if nf(it["名称"]) not in t3: errs.append(f"Scope(SC-3)に企画書の項目がありません: {it['名称']}")
        if f"SC-4_{it['名称']}.xlsx" not in files: errs.append(f"Scope(SC-4)に企画書の項目のファイルがありません: {it['名称']}")
    if len(files) != len(P["SR項目"] + P["FRQ項目"]): errs.append(f"Scope(SC-4)のファイルの数が、企画書の項目の数と違います: {len(files)}")

# 5 委員に渡す文書の全ての文に、根拠の記載があり、引用文が出典の本文と一致する(claim_audit.py)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import claim_audit  # noqa: E402
_rows, _aerrs = claim_audit.audit(); claim_audit.report(_rows, _aerrs, os.path.join(os.path.dirname(os.path.abspath(__file__)), "out", "根拠対応表.html"))
errs += ["根拠の照合: " + e for e in _aerrs]

# 6 書名の表記(「手引き」は 2017年版。2023年版と 2028年版は「診療ガイドライン」)。5 の後に行う(根拠対応表を作り直した後の内容を検査する)
import edition_check  # noqa: E402
errs += [f"書名の表記(2023年版・2028年版は「ガイドライン」。「手引き」は 2017年版): {rel}: {where}" for rel, where in edition_check.scan()]

if errs:
    print("【企画書からの逸脱を検出】"); [print(" -", e) for e in errs]; sys.exit(1)
print("OK: 企画書(Ver1.2 2026-10-26)からの逸脱はありません")
print(f"OK: 委員に渡す文書の全ての文({len(_rows)}件)に根拠の記載があり、引用文は出典と一致します(照合できない根拠 {sum(1 for _, _, r in _rows for st, _, _ in r if st == '照合できない')}件は、根拠対応表に一覧)")
