"""書名の表記の検査(統括委員長の指示 2026-12-23:「手引きでなくガイドライン。絶対に間違えてはいけない。」)。
書名: 2017年版は「がん薬物療法に伴う末梢神経障害マネジメントの手引き2017年版」。2023年版と 2028年版は「がん薬物療法に伴う末梢神経障害診療ガイドライン」。
検査: 「手引き」の語に、2023年版または 2028年版の年が続く表記(順が逆の表記を含む)を、ファイルとフォルダの名前、ファイルの中身から探す。
対象は、リポジトリ(plan_guard.py)と、共有ドライブの「ポータル出力」(fetch.sh。scan にフォルダを渡す)。名前と中身は、NFKC で比べる(macOS の分解形と、全角の数字を、同じとみなす)。
対象の外: 企画書の Word(原本。総論 L の表記が、この誤りを含む)、企画書の表記を記録する決定の記録(approved_plan.json)、隔離フォルダ、外部のライブラリ。
  python3 platform/governance/edition_check.py     見つかった箇所を表示する(0件なら OK)"""
import os, re, sys, unicodedata, zipfile

HERE = os.path.dirname(os.path.abspath(__file__)); REPO = os.path.dirname(os.path.dirname(HERE))
PAT = re.compile(r"手引き[\s　]*[「『（(]?[\s　]*20(?:23|28)|20(?:23|28)[\s　]*年版?[\s　]*の[\s　]*手引き")
SKIP_DIRS = {".git", "_企画書外_保留", "node_modules", "__pycache__", "cdk.out", ".venv", "venv", ".pytest_cache", "pypdf", "openpyxl", "et_xmlfile"}
SKIP_FILES = {"approved_plan.json", "企画書_Ver1.2_2026-10-26.docx", "承認済み企画書_Ver1_2026-06-17.docx"}
BINARY = (".pdf", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".zip", ".gz", ".pyc", ".woff", ".woff2", ".ttf", ".otf", ".xls", ".doc", ".ppt", ".db", ".sqlite", ".bin", ".pkl", ".parquet")
OFFICE = (".docx", ".xlsx", ".xlsm", ".pptx")
MAX_BYTES = 30 * 1024 * 1024


def text_of(path):
    """ファイルの中身の文字。Word・Excel・PowerPoint は、中の XML から、タグを除いた文字(語が複数の区切りに分かれていても、つながる)。"""
    if path.lower().endswith(OFFICE):
        z = zipfile.ZipFile(path)
        return "\n".join(re.sub(r"<[^>]+>", "", z.read(n).decode("utf-8", "ignore")) for n in z.namelist() if n.endswith(".xml"))
    return open(path, encoding="utf-8", errors="ignore").read()


def scan(root=REPO):
    """誤った表記の一覧: [(root からの相対の場所, 見つかった箇所の文字)]。名前に含むときは、箇所を「ファイルの名前」「フォルダの名前」とする。"""
    out = []
    for dp, dn, fn in os.walk(root):
        dn[:] = sorted(d for d in dn if d not in SKIP_DIRS)
        out += [(os.path.relpath(os.path.join(dp, d), root), "フォルダの名前") for d in dn if PAT.search(unicodedata.normalize("NFKC", d))]
        for n in sorted(fn):
            p = os.path.join(dp, n); rel = os.path.relpath(p, root); name = unicodedata.normalize("NFKC", n)
            if name in SKIP_FILES: continue
            if PAT.search(name): out.append((rel, "ファイルの名前"))
            if name.lower().endswith(BINARY) or os.path.islink(p): continue
            try:
                if os.path.getsize(p) > MAX_BYTES: continue
                t = unicodedata.normalize("NFKC", text_of(p))
            except Exception:
                continue
            for m in PAT.finditer(t):
                out.append((rel, t[max(0, m.start() - 15):m.end() + 15].replace("\n", " ")))
    return out


if __name__ == "__main__":
    hits = scan()
    for rel, where in hits: print(f" - {rel}: {where}")
    print("OK: 「手引き」に 2023年版・2028年版が続く表記は 0件です" if not hits else f"【書名の表記の誤り {len(hits)}件】")
    sys.exit(1 if hits else 0)
