"""委員が Word・Excel で直したファイルを読む(統括委員長の指示 2026-12-09:「なるべく今まで通りWordとEXCELで作成したいというニーズ」)。
このモジュールは、ファイルの内容を読むだけである(記録は、handler.imports が、画面からの操作と同じ処理で行う)。
  read_sr5(data, keys)        SR-5 の様式(公式テンプレート。minds_forms.sr5 が出力した Excel)
  read_sr8(data)              SR-8 の様式(公式テンプレート。minds_forms.sr8 が出力した Excel)
  screening_book(...)         スクリーニングの判定用の一覧(Excel)を作る
  read_screening(data)        判定用の一覧(Excel)を読む
  read_update(data, frq)      CQ・FRQ の Update 版(Word。guideline.build_cq が作った文書)の、推奨文(記載)と解説
読めない値は、置き換えずに、問題(problems)として返す。"""
import io, re
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

MINUS = str.maketrans({"−": "-", "－": "-", "‐": "-", "–": "-", "—": "-", "＋": "+", "　": " ", "．": ".", **{chr(0xFF10 + i): str(i) for i in range(10)}})
SR5_COUNT_COLS = {"R": "ctrl_den", "S": "ctrl_num", "U": "int_den", "V": "int_num"}   # T・W は割合(記録しない)
SR8_COLS = {"B": "design_n", "C": "rob", "D": "inconsistency", "E": "imprecision", "F": "indirectness", "G": "publication_bias", "H": "upgrade", "I": "ctrl_den", "J": "ctrl_num", "L": "int_den", "M": "int_num",
            "O": "eff_type", "P": "eff_val", "Q": "eff_ci", "R": "certainty", "S": "importance", "T": "note", "V": "abs_val", "W": "abs_ci"}
SCREEN_HEAD = ["PMID", "タイトル", "著者", "誌名", "年", "出典", "AI の一次スクリーニング(下書き)", "AI の理由", "一次の判定", "一次の除外理由", "二次の対象", "二次の判定", "二次の除外理由", "判定を変える理由", "抄録"]
SCREEN_SHEET = "判定"


def text(v):
    """セルの値を、文字にする(数は、整数なら小数点を付けない)。前後の空白を除く。"""
    if v is None: return ""
    if isinstance(v, bool): return str(v)
    if isinstance(v, float) and v == int(v): return str(int(v))
    return str(v).translate(MINUS).strip()


def book(data):
    try: return openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    except Exception: return None


def _find(ws, col, starts, first=1, last=None):
    """列 col の中で、文字が starts で始まる最初の行の番号。なければ 0"""
    for r in range(first, (last or ws.max_row) + 1):
        if text(ws[f"{col}{r}"].value).replace("（", "(").startswith(starts): return r
    return 0


def ci_parts(s):
    """信頼区間の文字(「0.50〜1.20」「0.50-1.20(90%信頼区間)」)を、下限・上限・水準に分ける。読めないときは None"""
    s = text(s)
    if not s: return {"ci_low": "", "ci_high": "", "ci_level": ""}
    m = re.search(r"\((\d+)\s*%\s*信頼区間\)", s); level = m.group(1) if m else ""
    if m: s = (s[:m.start()] + s[m.end():]).strip()
    num = r"[+-]?\d+(?:\.\d+)?"
    m = re.fullmatch(rf"({num})\s*(?:〜|～|~|to|,|、|-)\s*({num})", s)
    return {"ci_low": m.group(1), "ci_high": m.group(2), "ci_level": level} if m else None


def read_sr5(data, keys):
    """SR-5 の様式(Excel)。アウトカムごとのシートから、研究ごとの行(項目の値、人数、効果指標)と、コメントの行を読む。
    戻り値: {"sheets": [{"sheet", "outcome", "rows": [{"row", "code", "pmid", "items": {項目: 文字}, "counts", "effect", "ci", "comment"}]}], "problems": [文]}"""
    wb = book(data)
    if wb is None: return {"sheets": [], "problems": ["Excel のファイル(.xlsx)として開けるファイルを選んでください"]}
    out, problems = [], []
    for ws in wb.worksheets:
        if not text(ws["A2"].value).startswith("【SR-5"): continue
        head = _find(ws, "A", "研究コード", 9, 14); com = _find(ws, "B", "コメント", head + 1 if head else 12)
        if not head or not com: problems.append(f"シート「{ws.title}」: SR-5 の様式の見出し(「研究コード」と「コメント」)がある、ポータルが出力したファイルを使ってください"); continue
        comments = {}
        for r in range(com + 1, ws.max_row + 1):
            c = text(ws[f"A{r}"].value)
            if c: comments[c] = text(ws[f"B{r}"].value)
        rows = []
        for r in range(head + 1, com):
            code = text(ws[f"A{r}"].value)
            if not code: continue
            m = re.search(r"PMID\s*(\d+)", code)
            row = {"row": r, "code": code, "pmid": m.group(1) if m else "", "items": {k: text(ws.cell(r, 3 + i).value) for i, k in enumerate(keys)},
                   "counts": {k: text(ws[f"{col}{r}"].value) for col, k in SR5_COUNT_COLS.items()}, "effect": {"measure": text(ws[f"X{r}"].value), "value": text(ws[f"Y{r}"].value)}, "ci": text(ws[f"Z{r}"].value), "comment": comments.get(code, "")}
            rows.append(row)
        out.append({"sheet": ws.title, "outcome": text(ws["C8"].value), "rows": rows})
    if not out and not problems: problems.append("SR-5 の様式のシート(A2 が「【SR-5」で始まるシート)があるファイルを選んでください")
    return {"sheets": out, "problems": problems}


def read_sr8(data):
    """SR-8 の様式(Excel)。アウトカムごとの行(判定、人数、効果指標、確実性、重要性、コメント)を読む。
    戻り値: {"rows": [{"row", "outcome", 欄: 文字, "comment"}], "problems": [文]}"""
    wb = book(data)
    if wb is None: return {"rows": [], "problems": ["Excel のファイル(.xlsx)として開けるファイルを選んでください"]}
    ws = next((w for w in wb.worksheets if text(w["A2"].value).startswith("【SR-8")), None)
    if ws is None: return {"rows": [], "problems": ["SR-8 の様式のシート(A2 が「【SR-8」で始まるシート)があるファイルを選んでください"]}
    head = _find(ws, "A", "アウトカム", 8, 12); com = _find(ws, "A", "コメント", head + 1 if head else 10)
    if not head or not com: return {"rows": [], "problems": ["SR-8 の様式の見出し(「アウトカム」と「コメント」)がある、ポータルが出力したファイルを使ってください"]}
    comments = {}
    for r in range(com + 1, ws.max_row + 1):
        c = text(ws[f"A{r}"].value)
        if c: comments[c] = text(ws[f"B{r}"].value)
    rows = []
    for r in range(head + 1, com):
        o = text(ws[f"A{r}"].value)
        if o: rows.append({"row": r, "outcome": o, **{k: text(ws[f"{col}{r}"].value) for col, k in SR8_COLS.items()}, "comment": comments.get(o, "")})
    return {"rows": rows, "problems": []}


def comment_field(comment, label):
    """コメントの欄の中の、「<label>: 」で始まる行の内容(SR-8 の「効果の要約」「化学療法の分類ごとの結論」)。その行がなければ None"""
    for line in str(comment or "").split("\n"):
        if line.strip().startswith(label + ":") or line.strip().startswith(label + "："): return line.strip()[len(label) + 1:].strip()
    return None


def added_lines(comment, generated):
    """コメントの欄の中の、委員が書き足した行(ポータルが出力した行を除いたもの)。"""
    gen = {l.strip() for l in generated}
    return "\n".join(l.strip() for l in str(comment or "").split("\n") if l.strip() and l.strip() not in gen)


def screening_book(title, cq_name, member, rows, reasons, reasons_s2_only):
    """スクリーニングの判定用の一覧(Excel)。1人の委員が、採否と除外理由を記入する。rows: [{pmid, title, authors, journal, year, source, ai, ai_reason, s1, s1_reason, s2_target, s2, s2_reason, abstract}]
    記入する列(一次の判定、一次の除外理由、二次の判定、二次の除外理由、判定を変える理由)に、色を付け、選択肢を設定する。"""
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = SCREEN_SHEET
    ws.append([title]); ws.append([f"スクリーニングの判定用の一覧: {cq_name}", "", "", "", "", "", f"判定する委員: {member}"])
    ws.append(["色を付けた列に記入します。一次の判定は「採用」「除外」「保留」、二次の判定は「採用」「除外」から選びます。「除外」には、除外理由を選びます。二次の判定は、「二次の対象」が「対象」の行に記入します。記入の後、ポータルの「Word・Excel の取り込み」の画面で取り込みます。"])
    ws.append(SCREEN_HEAD); bold = Font(bold=True); fill = PatternFill("solid", fgColor="FFF2CC"); wrap = Alignment(wrap_text=True, vertical="top")
    for c in ws[4]: c.font = bold; c.alignment = wrap
    for r in rows:
        ws.append([r["pmid"], r.get("title", ""), r.get("authors", ""), r.get("journal", ""), str(r.get("year", "") or ""), r.get("source", ""), r.get("ai", ""), r.get("ai_reason", ""), r.get("s1", ""), r.get("s1_reason", ""),
                   "対象" if r.get("s2_target") else "", r.get("s2", ""), r.get("s2_reason", ""), "", r.get("abstract", "")])
    last = max(5, ws.max_row)
    opt = wb.create_sheet("選択肢")   # 選択肢の一覧(入力規則の参照先)
    r1 = [x for x in reasons if x not in reasons_s2_only]
    for i, x in enumerate(r1, 1): opt.cell(i, 1).value = x
    for i, x in enumerate(reasons, 1): opt.cell(i, 2).value = x
    for col, formula in (("I", '"採用,除外,保留"'), ("J", f"'選択肢'!$A$1:$A${max(1, len(r1))}"), ("L", '"採用,除外"'), ("M", f"'選択肢'!$B$1:$B${max(1, len(reasons))}")):
        dv = DataValidation(type="list", formula1=formula, allow_blank=True); dv.add(f"{col}5:{col}{last}"); ws.add_data_validation(dv)
    for col in "IJLMN":
        for r in range(4, last + 1): ws[f"{col}{r}"].fill = fill
    for col, w in zip("ABCDEFGHIJKLMNO", (11, 60, 24, 18, 6, 14, 14, 30, 10, 34, 9, 10, 34, 24, 90)): ws.column_dimensions[col].width = w
    for r in range(5, last + 1):
        for col in "BHO": ws[f"{col}{r}"].alignment = wrap
    ws.freeze_panes = "C5"
    buf = io.BytesIO(); wb.save(buf); return buf.getvalue()


def read_screening(data):
    """判定用の一覧(Excel)を読む。戻り値: {"rows": [{"row", "pmid", "s1", "s1_reason", "s2", "s2_reason", "change_reason"}], "problems": [文]}"""
    wb = book(data)
    if wb is None: return {"rows": [], "problems": ["Excel のファイル(.xlsx)として開けるファイルを選んでください"]}
    ws = wb[SCREEN_SHEET] if SCREEN_SHEET in wb.sheetnames else wb.worksheets[0]
    head = _find(ws, "A", "PMID", 1, 10)
    cols = {text(ws.cell(head, c).value): c for c in range(1, ws.max_column + 1)} if head else {}
    need = ["PMID", "一次の判定", "一次の除外理由", "二次の判定", "二次の除外理由"]
    if not head or any(k not in cols for k in need): return {"rows": [], "problems": ["ポータルの「判定用の一覧(Excel)」を使ってください(見出しの行に、" + "、".join(need) + " の列があるファイル)"]}
    g = lambda r, k: text(ws.cell(r, cols[k]).value) if k in cols else ""
    rows = []
    for r in range(head + 1, ws.max_row + 1):
        pm = re.sub(r"\D", "", g(r, "PMID"))
        if pm: rows.append({"row": r, "pmid": pm, "s1": g(r, "一次の判定"), "s1_reason": g(r, "一次の除外理由"), "s2": g(r, "二次の判定"), "s2_reason": g(r, "二次の除外理由"), "change_reason": g(r, "判定を変える理由")})
    return {"rows": rows, "problems": []}


def read_update(blocks, frq):
    """CQ・FRQ の Update 版(Word)の本文(guideline.from_view の結果: [("label" | "p" | "table", 内容)])から、推奨文(FRQ は記載)と解説を読む。
    戻り値: {"rec": 文, "narrative": 文, "tables": 推奨文と解説の中の表の数(文には入れない), "problems": [文]}"""
    first = "記載" if frq else "推奨文"; rec, narr, cur, tables = [], [], "", 0
    skip = ("推奨の強さ:", "投票:", "下の推奨文と解説は、2023年版の記述である")
    for kind, v in blocks:
        t = v.strip() if isinstance(v, str) else ""
        if kind == "label" or t in (first, "解説", "文献"):
            if t == first: cur = "rec"
            elif t == "解説": cur = "narr"
            elif t == "文献" or t.startswith("参考") or cur != "narr": cur = ""
            else: narr.append(t)   # 解説の中の小見出し
            continue
        if kind == "table" and cur in ("rec", "narr"): tables += 1
        if kind != "p" or not t or t.startswith(skip): continue
        if cur == "rec": rec.append(t)
        elif cur == "narr": narr.append(t)
    problems = []
    if not rec: problems.append(f"見出し「{first}」の下の文を読み取れるファイルを選んでください(見出しの語「{first}」「解説」「文献」を残したファイル)")
    if not narr: problems.append("見出し「解説」の下の文を読み取れるファイルを選んでください(見出しの語「解説」「文献」を残したファイル)")
    return {"rec": "\n".join(rec), "narrative": "\n".join(narr), "tables": tables, "problems": problems}
