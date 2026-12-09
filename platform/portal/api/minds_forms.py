"""Minds 診療ガイドライン作成マニュアル 2020 ver.3.0 の公式テンプレートの白紙(minds_forms/<様式>.xlsx)に、ポータルの記録を記入して、様式ごとの Excel を作る。
白紙は、platform/minds/build_form_skeletons.py が、公式テンプレートから取り出したもの(書式・結合・入力規則は、テンプレートのまま)。
記入する内容は、ポータルの記録だけ(検索の記録、スクリーニングの結果、SR-5・SR-8 の確定した記録)。委員の確定の前は、AI下書きを記入し、その旨を様式の中に書く
(統括委員長の指示 2026-12-02: 採用候補を含め、Minds の書類を、テンプレートに沿って先に用意し、委員が確認・修正する)。
選択の欄(推奨の強さ、エビデンスの強さ、はい／いいえ)は、記入しない(判断は委員が行う)。記録がない欄は、空のままにする。
作る様式: SR-1 SR-2 SR-3 SR-4 SR-5-1 SR-8 SR-9 SR-11 SR-12、FRQ は SR-15、CQ は RC-1 RC-4 RC-5"""
import copy, io, json, math, os, re, zipfile
import openpyxl
from openpyxl.styles import Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

HERE = os.path.dirname(os.path.abspath(__file__)); DIR = os.path.join(HERE, "minds_forms")
DRAFT = "AI下書き"   # 委員の確定・承認の前の記録の印
CERT_SR8 = {"A": "強(A)", "B": "中(B)", "C": "弱(C)", "D": "非常に弱(D)"}   # SR-8 の「エビデンスの強さ」の選択肢(テンプレートの入力規則の語)
CERT_SOF = {"A": "高", "B": "中", "C": "低", "D": "非常に低"}                # SR-12 の「エビデンス確実性」の選択肢(テンプレートの入力規則の語)
ITEM_JA = ["ランダム化", "コンシールメント", "盲検化(実行)", "盲検化(検出)", "ITT", "アウトカム不完全報告", "選択的アウトカム報告", "早期試験中止", "その他のバイアス", "バイアスリスクのまとめ",
           "非直接性 対象", "非直接性 介入", "非直接性 対照", "非直接性 アウトカム", "非直接性のまとめ"]   # SR-5-1 の C〜Q 列
SR8_JA = (("rob", "バイアスリスク"), ("inconsistency", "非一貫性"), ("imprecision", "不精確性"), ("indirectness", "非直接性"), ("publication_bias", "その他(出版バイアスなど)"), ("upgrade", "上昇要因"), ("certainty", "エビデンスの強さ"))
LINE = 16.5   # 1行の高さ
THIN = Side(style="thin", color="000000")
NS = {"r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships", "xdr": "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing",
      "x14": "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main", "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006"}


def _load(code):
    wb = openpyxl.load_workbook(os.path.join(DIR, f"{code}.xlsx")); return wb, wb.active


def _bytes(wb, code=None):
    for ws in wb.worksheets:   # 印刷・PDF で、横幅を 1ページに収める(行を足した様式や、本文で行が高くなった様式が、横に分かれないように)
        ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0; ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    b = io.BytesIO(); wb.save(b); return _transplant(b.getvalue(), code) if code else b.getvalue()


def _transplant(data, code):
    """図形(SR-2 の矢印)と選択のボタン(RC-1、RC-4)を、出力に戻す。openpyxl は、これらを保存しないため、テンプレートから取り出した部品(<様式>.parts.json)を、保存の後に入れる。
    部品の位置は、セルの番地で決まる。この 3つの様式は、行を足さない。"""
    pj = os.path.join(DIR, f"{code}.parts.json")
    if not os.path.exists(pj): return data
    p = json.load(open(pj, encoding="utf-8")); zin = zipfile.ZipFile(io.BytesIO(data)); out = io.BytesIO(); sheet = "xl/worksheets/sheet1.xml"; rels = "xl/worksheets/_rels/sheet1.xml.rels"
    rel_xml = "".join(f'<Relationship Id="{i}" Type="{t}" Target="{g}"/>' for i, t, g in p["rels"])
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
        for it in zin.infolist():
            b = zin.read(it.filename)
            if it.filename == sheet:
                x = b.decode("utf-8"); i = x.index("<worksheet"); j = x.index(">", i); root = x[i:j]
                for k, uri in NS.items():
                    if f"xmlns:{k}=" not in root: root += f' xmlns:{k}="{uri}"'
                x = x[:i] + root + x[j:]; e = x.rindex("</worksheet>"); b = (x[:e] + p["tail"] + x[e:]).encode("utf-8")
            elif it.filename == rels: b = b.decode("utf-8").replace("</Relationships>", rel_xml + "</Relationships>").encode("utf-8")
            elif it.filename == "[Content_Types].xml":
                x = b.decode("utf-8")
                add = "".join(f'<Default Extension="{e}" ContentType="{c}"/>' for e, c in p["defaults"].items() if f'Extension="{e}"' not in x) + "".join(f'<Override PartName="{n}" ContentType="{c}"/>' for n, c in p["overrides"].items())
                b = x.replace("</Types>", add + "</Types>").encode("utf-8")
            zo.writestr(it.filename, b)
        if rels not in zin.namelist(): zo.writestr(rels, '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + rel_xml + "</Relationships>")
        for name, xml in p["parts"].items(): zo.writestr(name, xml)
    return out.getvalue()


def _v(x):
    """セルに入れる値。None は空。数は数のまま(DynamoDB の Decimal は、整数か小数にする)。"""
    if x is None: return ""
    from decimal import Decimal
    if isinstance(x, Decimal): return int(x) if x == x.to_integral_value() else float(x)
    return x


def _num(x):
    try: return float(x) if x not in (None, "") else None
    except (TypeError, ValueError): return None


def _int(x):
    """人数の欄: 数字だけの文字(委員が画面で入力した値)は、数にする(Excel で、数として扱えるように)。"""
    return int(x) if isinstance(x, str) and x.isdigit() else x


def _pct(n, d):
    n, d = _num(n), _num(d); return round(100 * n / d, 1) if n is not None and d else ""


def _put(ws, ref, value):
    ws[ref].value = _v(value)


def _span(ws, ref):
    """セル(結合セルの左上)の範囲: (先頭の行, 末尾の行, 先頭の列, 末尾の列)"""
    c = ws[ref]
    for r in ws.merged_cells.ranges:
        if r.min_row == c.row and r.min_col == c.column: return r.min_row, r.max_row, r.min_col, r.max_col
    return c.row, c.row, c.column, c.column


def _width(ws, c1, c2):
    d = ws.sheet_format.defaultColWidth or 8.43; dims = ws.column_dimensions
    return sum((dims[get_column_letter(c)].width if get_column_letter(c) in dims and dims[get_column_letter(c)].width else d) for c in range(c1, c2 + 1))


def _lines(text, width):
    """本文が、この幅(半角の字数)で何行になるか。全角は 2字に数える。"""
    cpl = max(4, width * 1.1)   # 列幅 1 は、およそ半角 1.1字(游ゴシック 10〜11pt)
    return sum(max(1, math.ceil(sum(2 if ord(ch) > 0x2E80 else 1 for ch in p) / cpl)) for p in str(text).split("\n"))


def _text(ws, ref, text, horizontal="left"):
    """セル(結合セルは左上)に本文を書き、本文が収まるように行の高さを上げる(テンプレートの高さより低くしない)。"""
    text = "" if text is None else str(_v(text)); c = ws[ref]; c.value = text
    c.alignment = Alignment(wrap_text=True, vertical="top", horizontal=horizontal)
    if not text: return
    r1, r2, c1, c2 = _span(ws, ref); need = _lines(text, _width(ws, c1, c2)) * LINE + 6
    have = sum((ws.row_dimensions[r].height or ws.sheet_format.defaultRowHeight or 15.0) for r in range(r1, r2 + 1))
    if need > have:
        for r in range(r1, r2 + 1): ws.row_dimensions[r].height = min(409, need / (r2 - r1 + 1))   # Excel の行の高さの上限は 409


def _area(ws, add):
    """行を足したとき、印刷範囲の末尾の行を、足した行数だけ下げる。"""
    m = re.search(r"\$?([A-Z]+)\$?(\d+):\$?([A-Z]+)\$?(\d+)", str(ws.print_area or ""))
    if m and add: ws.print_area = f"{m.group(1)}{m.group(2)}:{m.group(3)}{int(m.group(4)) + add}"


def _grow(ws, first, last, need, tail_last=None):
    """データの行(first〜last)が need 行より少ないとき、足りない行を last の次に足す。その下の行(last+1〜tail_last)は、足した行数だけ下げる。
    足した行には、last の行の書式・高さ・行内の結合・入力規則・条件付き書式を写す。戻り値: 足した行数"""
    add = need - (last - first + 1)
    if add <= 0: return 0
    tail_last = max(tail_last or ws.max_row, last); ncol = ws.max_column; merged = list(ws.merged_cells.ranges)
    tail = [(r.min_row, r.min_col, r.max_row, r.max_col) for r in merged if r.min_row > last]; inrow = [(r.min_col, r.max_col) for r in merged if r.min_row == last == r.max_row]
    for r in merged:
        if r.min_row > last: ws.unmerge_cells(str(r))
    heights = {r: ws.row_dimensions[r].height for r in range(last, tail_last + 1)}
    if tail_last > last: ws.move_range(f"A{last + 1}:{get_column_letter(ncol)}{tail_last}", rows=add)
    for r in range(last + 1, tail_last + 1): ws.row_dimensions[r + add].height = heights[r]
    for r1, c1, r2, c2 in tail: ws.merge_cells(start_row=r1 + add, start_column=c1, end_row=r2 + add, end_column=c2)
    for i in range(1, add + 1):
        ws.row_dimensions[last + i].height = heights[last]
        for col in range(1, ncol + 1):
            if any(a < col <= b for a, b in inrow): continue   # 行内の結合の 2列目以降は、結合のときに作られる
            src = ws.cell(last, col); dst = ws.cell(last + i, col); dst._style = copy.copy(src._style); dst.value = None
        for c1, c2 in inrow: ws.merge_cells(start_row=last + i, start_column=c1, end_row=last + i, end_column=c2)
    rng = lambda r: f"{get_column_letter(r.min_col)}{last + 1}:{get_column_letter(r.max_col)}{last + add}"
    for dv in (ws.data_validations.dataValidation if ws.data_validations else []):
        for r in list(dv.sqref.ranges):
            if r.min_row <= last <= r.max_row: dv.sqref.add(rng(r))
    for cf in list(ws.conditional_formatting):
        for r in list(cf.sqref.ranges):
            if r.min_row <= last <= r.max_row:
                for rule in cf.rules: ws.conditional_formatting.add(rng(r), copy.copy(rule))
    _area(ws, add); return add


def cite(x):
    """書誌情報: 著者. タイトル. 雑誌. 年. PMID"""
    return ". ".join(str(v).rstrip(".") for v in (x.get("authors_all") or x.get("authors"), x.get("title"), x.get("journal"), x.get("year")) if v) + (f". PMID {x['pmid']}" if x.get("pmid") else "")


def code(x):
    """研究コード: 筆頭著者 発行年(PMID)。著者の記録がないときは、PMID"""
    first = re.split(r"[,;]", str(x.get("authors_all") or x.get("authors") or ""))[0].strip()
    return (f"{first} {x.get('year', '')}".strip() + f" (PMID {x['pmid']})") if first else f"PMID {x['pmid']}"


def sr1(d):
    """SR-1 データベース検索結果。検索の記録 1件を、1枚のシートにする。検索式は、記録のまま 1行に記入する(式の行ごとの件数は、記録していない)。"""
    wb, ws0 = _load("SR-1"); recs = d["searches"] or [{}]
    for i in range(1, len(recs)): wb.copy_worksheet(ws0).title = f"SR-1({i + 1})"
    for ws, s in zip(wb.worksheets, recs):
        _put(ws, "C3", d["title"]); _put(ws, "C4", f"{d['cq']['id']} {d['cq']['title']}"); _put(ws, "C5", s.get("database", "")); _put(ws, "C6", s.get("date", "")); _put(ws, "C7", s.get("searcher", ""))
        if not s: continue
        _put(ws, "A10", 1); ws["A10"].alignment = Alignment(horizontal="center", vertical="top"); _text(ws, "B10", s.get("query", "")); _put(ws, "H10", s.get("hits", "")); row = 11
        for label, k in (("検索期間", "period"), ("備考", "note")):
            if s.get(k): _text(ws, f"B{row}", f"{label}: {s[k]}"); row += 1
    return _bytes(wb)


def sr2(d):
    """SR-2 文献検索フローチャート。記録の件数だけを記入する。記録がない枠(先行研究、研究登録、取得しなかった報告など)は、空のままにする。
    左の列は、一次スクリーニングを経た文献。右の列(他の方法)は、一次を経ずに加えた文献。ポータルの記録の単位は、文献(報告)であり、「研究」の数の枠は、記入しない。"""
    wb, ws = _load("SR-2"); f = d["flow"]
    def n(ref, value, label=None):
        _put(ws, ref, value)
        if label: _put(ws, label, "(n=")   # テンプレートの「(n=      )」の空白に、数が重ならないようにする
    dbs = {"pubmed": "I4", "central": "L4", "cochrane": "L4", "医中誌": "O4", "embase": "R4", "psycinfo": "U4", "cinahl": "X4"}; other = []
    for name, hits in (f.get("by_db") or {}).items():
        ref = next((r for k, r in dbs.items() if k in str(name).lower()), None)
        if ref: n(ref, hits)
        else: other.append(f"{name} {hits}")
    if other: n("AA4", "、".join(other))
    if f.get("searches"): n("N9", f.get("db_hits", 0)); n("Z9", f.get("duplicates", 0))
    if f.get("other_sources"): _put(ws, "AG12", "、".join(f"{k} (n={v})" for k, v in f["other_sources"].items()) + " など"); _put(ws, "AH12", "")   # 出典の名前は、ポータルの記録のまま(テンプレートの「など」の行に書く)
    if f.get("cands"):
        n("J16", f.get("s1_target", 0), "I16"); n("V16", f.get("s1_exclude", 0), "U16"); n("J19", f.get("s2_from_s1", 0), "I19"); n("J22", f.get("s2_done_s1", 0), "I22"); n("J28", f.get("s2_include", 0), "I28")
        if f.get("direct"): n("AH19", f.get("direct", 0), "AG19"); n("AH22", f.get("s2_done_direct", 0), "AG22")
    for reasons, col, num in ((f.get("reasons_s1") or {}, "U", "Z"), (f.get("reasons_direct") or {}, "AP", "AU")):
        top = sorted(reasons.items(), key=lambda x: -x[1])
        if len(top) > 3: top = top[:2] + [(f"その他の理由({len(top) - 2}種類)", sum(k for _, k in top[2:]))]
        for (reason, k), row in zip(top, (22, 23, 24)): _put(ws, f"{col}{row}", reason); n(f"{num}{row}", k)
    return _bytes(wb, "SR-2")


def sr3(d):
    """SR-3 二次スクリーニング後の一覧表。二次スクリーニングの対象の文献と、AI 採用候補(委員の判定前)の文献。"""
    wb, ws = _load("SR-3"); rows = d["sr3"]; _grow(ws, 4, 25, len(rows))
    for i, r in enumerate(rows):
        for col, k in (("A", "cite"), ("C", "design"), ("E", "P"), ("G", "I"), ("I", "C"), ("K", "O"), ("M", "exclude"), ("O", "comment")): _text(ws, f"{col}{4 + i}", r.get(k, ""))
    return _bytes(wb)


def sr4(d):
    """SR-4 引用文献リスト。採用論文、不採用論文(二次スクリーニングで除外)、その他の引用論文。文献ごとに 1行にする(テンプレートの 1つの枠を、文献の数の行に分ける)。"""
    wb, ws = _load("SR-4"); box = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
    for top, key in ((20, "others"), (12, "rejected"), (4, "adopted")):   # 下の枠から(上の枠に行を足すと、下の枠の行が動くため)
        xs = d["sr4"].get(key) or []; n = max(8, len(xs))
        for rng in (f"A{top}:B{top + 7}", f"C{top}:F{top + 7}", f"G{top}:I{top + 7}"): ws.unmerge_cells(rng)
        _grow(ws, top, top + 7, n)
        for i in range(n):
            r = top + i; x = xs[i] if i < len(xs) else {}
            for col in range(1, 10): ws.cell(r, col).border = box
            ws.merge_cells(f"C{r}:F{r}"); ws.merge_cells(f"G{r}:I{r}"); _text(ws, f"C{r}", x.get("label", "")); _text(ws, f"G{r}", x.get("cite", ""))
        ws.merge_cells(f"A{top}:B{top + n - 1}")
    return _bytes(wb)


def item_reason(it):
    """SR-5 のコメントの行の、項目の根拠の文(本文の引用と段落の ID)。"""
    it = it or {}
    return " ".join(x for x in (str(it.get("quote") or "")[:200], "[" + ", ".join(it.get("evidence") or []) + "]" if it.get("evidence") else "") if x)


def sr5_lines(r, K):
    """SR-5 のコメントの行(研究ごとに 1つのセル)に書く行: 記録の状態、備考、-1・-2 の項目の根拠(「項目名(値): 根拠」)。
    state_text があれば、それを状態の行にする(委員が受け取る、その委員の評価を入れたファイル)。"""
    it = r.get("items") or {}
    state = r.get("state_text") or ("確定" if r.get("state") == "確定" else DRAFT + "(委員の確定前" + ("。抄録から" if r.get("basis") == "抄録" else "") + ")")
    why = [f"{ja}({(it.get(k) or {}).get('v')}): " + item_reason(it.get(k)) for k, ja in zip(K, ITEM_JA) if (it.get(k) or {}).get("v") in (-1, -2) and ((it.get(k) or {}).get("quote") or (it.get(k) or {}).get("evidence"))]
    return [state] + ([r["note"]] if r.get("note") else []) + why


def sr5(d):
    """SR-5-1 評価シート 介入研究(二値変数用)。アウトカムごとに、1枚のシート。確定した記録がない研究は、AI下書きを記入し、コメントの行に、その旨を書く。
    コメントの行は、研究ごとに 1行。-1・-2 の項目の根拠(本文の引用と段落の ID)を、1つのセルにまとめて書く。"""
    wb, ws0 = _load("SR-5-1"); outs = d["cq"].get("outcomes") or [""]; K = d["item_keys"]; P = d["cq"]["pico"]
    for i in range(1, len(outs)):   # 写したシートには、入力規則と条件付き書式が写らないため、付け直す
        ws = wb.copy_worksheet(ws0); ws.title = f"SR-5-1({i + 1})"
        for dv in ws0.data_validations.dataValidation: ws.add_data_validation(copy.deepcopy(dv))
        for cf in ws0.conditional_formatting:
            for rule in cf.rules: ws.conditional_formatting.add(str(cf.sqref), copy.copy(rule))
    for ws, o in zip(wb.worksheets, outs):
        for ref, val in (("C3", d["title"]), ("C4", f"{d['cq']['id']} {d['cq']['title']}"), ("C5", P.get("P", "")), ("C6", P.get("I", "")), ("C7", P.get("C", "")), ("C8", o)): _put(ws, ref, val)
        rows = [r for r in d["evid"] if r["outcome"] == o]; n = max(6, len(rows)); add = _grow(ws, 12, 17, n, 24); c0 = 19 + add; _grow(ws, c0, c0 + 5, n, c0 + 5)
        for j in range(n): ws.merge_cells(f"B{c0 + j}:Z{c0 + j}")
        for j, r in enumerate(rows):
            row = 12 + j; p = {**(d["papers"].get(r["pmid"]) or {}), "pmid": r["pmid"]}; it = r.get("items") or {}; cnt = r.get("counts") or {}; e = r.get("effect") or {}
            _text(ws, f"A{row}", code(p), horizontal="center"); _put(ws, f"B{row}", (p.get("chars") or {}).get("design") or r.get("design") or "")
            for col, k in zip(range(3, 3 + len(K)), K): ws.cell(row, col).value = _v((it.get(k) or {}).get("v"))
            ci = f"{_v(e.get('ci_low'))}〜{_v(e.get('ci_high'))}" if e.get("ci_low") not in (None, "") and e.get("ci_high") not in (None, "") else ""
            if ci and str(e.get("ci_level") or "") not in ("", "95"): ci += f"({_v(e.get('ci_level'))}%信頼区間)"   # 論文の信頼区間が 95% でないとき、水準を書く(様式の列の名は、95%信頼区間)
            for col, val in zip("RSTUVWXYZ", (_int(cnt.get("ctrl_den")), _int(cnt.get("ctrl_num")), _pct(cnt.get("ctrl_num"), cnt.get("ctrl_den")), _int(cnt.get("int_den")), _int(cnt.get("int_num")), _pct(cnt.get("int_num"), cnt.get("int_den")), e.get("measure"), e.get("value"), ci)): _put(ws, f"{col}{row}", val)
            _text(ws, f"A{c0 + j}", code(p), horizontal="center"); _text(ws, f"B{c0 + j}", "\n".join(sr5_lines(r, K)))
    return _bytes(wb)


def sr8(d):
    """SR-8 評価シート エビデンス総体(絶対効果指標の結果を記入する場合)。2名の承認の前は、AI下書きを記入し、コメントの行に、その旨を書く。
    コメントの行は、アウトカムごとに 1行。各項目の評価の理由を、1つのセルにまとめて書く。統合値と絶対効果は、委員が記入した値だけを記入する(ポータルは計算しない)。"""
    wb, ws = _load("SR-8"); P = d["cq"]["pico"]; rows = d["sr8"]; n = max(6, len(rows))
    for ref, val in (("B3", d["title"]), ("B4", P.get("P", "")), ("B5", P.get("I", "")), ("B6", P.get("C", ""))): _put(ws, ref, val)
    add = _grow(ws, 10, 15, n, 22); c0 = 17 + add; _grow(ws, c0, c0 + 5, n, c0 + 5)
    for j in range(n): ws.merge_cells(f"B{c0 + j}:W{c0 + j}")
    for j, r in enumerate(rows):
        row = 10 + j; up = _v(r.get("upgrade"))
        vals = (r["outcome"], r.get("design_n", ""), r.get("rob"), r.get("inconsistency"), r.get("imprecision"), r.get("indirectness"), r.get("publication_bias"), (f"+{up}" if up in (1, 2) else up),
                r.get("ctrl_den"), r.get("ctrl_num"), _pct(r.get("ctrl_num"), r.get("ctrl_den")), r.get("int_den"), r.get("int_num"), _pct(r.get("int_num"), r.get("int_den")),
                r.get("eff_type", ""), r.get("eff_val", ""), r.get("eff_ci", ""), CERT_SR8.get(str(r.get("certainty") or "")[:1], ""), r.get("importance"), r.get("note", ""), "", r.get("abs_val", ""), r.get("abs_ci", ""))
        for col, val in zip(range(1, 24), vals): ws.cell(row, col).value = _v(val)
        _text(ws, f"A{row}", r["outcome"], horizontal="center"); _text(ws, f"B{row}", r.get("design_n", ""), horizontal="center"); _text(ws, f"T{row}", r.get("note", ""))
        rs = r.get("reasons") or {}; state = r.get("state_text") or ("2名の承認が一致" if r.get("state") == "確定" else DRAFT + "(委員の承認前" + (f"。SR-5 の AI下書き {_v(r.get('drafts'))}件を含む" if r.get("drafts") else "") + ")")
        body = [state] + ([f"人数: {r['sums_note']}"] if r.get("sums_note") else []) + [f"{ja}: {rs[k]}" for k, ja in SR8_JA if rs.get(k)] + [f"{ja}: {r[k]}" for k, ja in (("effect_summary", "効果の要約"), ("strata", "化学療法の分類ごとの結論")) if r.get(k)]
        _text(ws, f"A{c0 + j}", r["outcome"], horizontal="center"); _text(ws, f"B{c0 + j}", "\n".join(body))
    return _bytes(wb)


def sr9(d):
    """SR-9 定性的システマティックレビュー。SR-8 の評価の理由(承認の前は AI下書き)を、まとめの欄に記入する。まとめの欄は、アウトカム 1 にだけあるため、2つ目以降は、アウトカムの欄にまとめて書く。"""
    wb, ws = _load("SR-9"); P = d["cq"]["pico"]
    _text(ws, "D3", d["cq"]["id"], horizontal="center"); _text(ws, "E3", d["cq"]["title"]); _text(ws, "D6", P.get("P", "")); _text(ws, "D9", P.get("I", "")); _text(ws, "D12", P.get("C", "")); _text(ws, "D15", d["cq"].get("context", ""))
    for i, (r, ref) in enumerate(zip(d["sr8"][:3], ("D19", "D35", "D39"))):
        rs = r.get("reasons") or {}; note = "" if r.get("state") == "確定" else f"({DRAFT}。委員の承認前)"
        other = " ".join(x for x in (rs.get("inconsistency"), rs.get("imprecision"), rs.get("publication_bias")) if x); com = " ".join(x for x in (r.get("effect_summary"), r.get("strata"), rs.get("certainty")) if x)
        if i == 0:
            _text(ws, ref, f"{r['outcome']}{note}"); _text(ws, "D22", rs.get("indirectness", "")); _text(ws, "D25", rs.get("rob", "")); _text(ws, "D28", other); _text(ws, "D31", com)
        else:
            _text(ws, ref, "\n".join([f"{r['outcome']}{note}"] + [f"{ja}: {t}" for ja, t in (("非直接性のまとめ", rs.get("indirectness")), ("バイアスリスクのまとめ", rs.get("rob")), ("非一貫性その他のまとめ", other), ("コメント", com)) if t]))
    return _bytes(wb)


def text_form(form, text):
    """本文だけの様式(SR-11、SR-15、RC-5)。"""
    wb, ws = _load(form); _text(ws, "A3", text); return _bytes(wb)


def sr12(d):
    """SR-12 結果のまとめ(SoF表)。アウトカム 4つまで。相対効果と絶対効果は、委員が記入した値だけを記入する(ポータルは計算しない)。使わない枠の、記入例の語(高・中・低)は、消す。"""
    wb, ws = _load("SR-12"); P = d["cq"]["pico"]
    _put(ws, "C3", d["cq"].get("issue", "")); _put(ws, "C4", P.get("P", "")); _put(ws, "B6", P.get("I", "")); _put(ws, "B7", P.get("C", ""))
    #          アウトカムの名前, 対象者数(研究数), 効果の値の行, 確実性
    blocks = (("A11", "A15", 14, "L15"), ("A20", "A22", 20, "L21"), ("A23", "A25", 23, "L24"), ("A26", "A28", 26, "L27"))
    for ref in ("L15", "L18", "L21", "L24", "L27"): _put(ws, ref, "")
    for i, (r, (name, nref, top, cert)) in enumerate(zip(d["sr8"][:4], blocks)):
        _text(ws, name, f"アウトカム{i + 1}：{r['outcome']}" + ("" if r.get("state") == "確定" else f"\n({DRAFT}。委員の承認前)"))
        tot = (int(_num(r.get("ctrl_den")) or 0) + int(_num(r.get("int_den")) or 0)) or ""; _text(ws, nref, f"対象者数（研究数）:\n{tot}（{r.get('k', '')}）")
        if r.get("eff_val"): _text(ws, f"D{top}", f"{r.get('eff_type', '')} {r['eff_val']}" + (f"（{r['eff_ci']}）" if r.get("eff_ci") else ""))
        for col, num, den in (("F", "ctrl_num", "ctrl_den"), ("H", "int_num", "int_den")):
            if _pct(r.get(num), r.get(den)) != "": _put(ws, f"{col}{top}", f"{_pct(r.get(num), r.get(den))}％")
        if r.get("abs_val"): _text(ws, f"J{top}", f"{r['abs_val']}" + (f"（{r['abs_ci']}）" if r.get("abs_ci") else ""))
        _put(ws, cert, CERT_SOF.get(str(r.get("certainty") or "")[:1], "")); _text(ws, f"M{top}", r.get("effect_summary", ""))
    return _bytes(wb)


def _rec(e):
    return e["rec"] + (f"\n({e['rec_state']})" if e.get("rec") and e.get("rec_state") else "")


def rc1(d):
    """RC-1 推奨文草案(Individual perspective)。CQ、推奨文草案、評価項目の説明を記入する。エビデンスの強さ(A〜D)と、判定(はい／いいえ)の選択は、記入しない。"""
    wb, ws = _load("RC-1"); e = d["etd"]; c = e["cons"]
    _text(ws, "A4", f"{d['cq']['id']} {d['cq']['title']}"); _text(ws, "A7", _rec(e)); _text(ws, "K17", c.get("certainty", "")); _text(ws, "K22", c.get("benefit_harm", ""))
    _text(ws, "A31", "\n".join(f"{ja}: {c[k]}" for k, ja in (("values", "患者の価値観・希望"), ("cost", "コスト・資源")) if c.get(k)))
    return _bytes(wb, "RC-1")


def rc4(d):
    """RC-4 推奨提示。CQ と推奨文を記入する。推奨の強さとエビデンスの強さの選択は、記入しない(委員会の記録があるときは、推奨文の欄に、文字で添える)。"""
    wb, ws = _load("RC-4"); e = d["etd"]
    _text(ws, "B3", f"{d['cq']['id']} {d['cq']['title']}"); _text(ws, "C6", _rec(e) + (f"\n{e['decided']}" if e.get("decided") else ""))
    return _bytes(wb, "RC-4")


def build(d):
    """様式ごとのファイル。戻り値: [{"form": 様式の名前, "folder": 共有ドライブのフォルダ, "prefix": ファイル名の先頭, "sheets": [様式], "data": bytes}]"""
    frq = d["cq"].get("kind") == "FRQ"; e = d["etd"]
    out = [("SR-1 データベース検索結果", "SR_1", "chap4_SR_1", "SR-1", sr1(d)), ("SR-2 文献検索フローチャート", "SR_2", "chap4_SR_2", "SR-2", sr2(d)),
           ("SR-3 二次スクリーニング後の一覧表", "SR_3", "chap4_SR_3", "SR-3", sr3(d)), ("SR-4 引用文献リスト", "SR_4", "chap4_SR_4", "SR-4", sr4(d)),
           ("SR-5 評価シート 介入研究", "SR_5", "chap4_SR_5", "SR-5-1", sr5(d)), ("SR-8 評価シート エビデンス総体", "SR_8", "chap4_SR_8", "SR-8", sr8(d)),
           ("SR-9 定性的システマティックレビュー", "SR_9", "chap4_SR_9", "SR-9", sr9(d)), ("SR-11 システマティックレビューレポートのまとめ", "SR_11", "chap4_SR_11", "SR-11", text_form("SR-11", d["report"])),
           ("SR-12 結果のまとめ(SoF表)", "SR_12", "chap4_SR_12", "SR-12", sr12(d))]
    if frq: out.append(("SR-15 Future Research Question", "SR_15", "chap4_SR_15", "SR-15", text_form("SR-15", "\n\n".join(x for x in (_rec(e), e.get("narrative", "")) if x))))
    else: out += [("RC-1 推奨文草案", "Chap6_推奨", "chap6_RC_1", "RC-1", rc1(d)), ("RC-4 推奨提示", "Chap6_推奨", "chap6_RC_4", "RC-4", rc4(d)), ("RC-5 推奨作成の経過", "Chap6_推奨", "chap6_RC_5", "RC-5", text_form("RC-5", d["process"]))]
    return [{"form": f, "folder": folder, "prefix": pre, "sheets": [sh], "data": data} for f, folder, pre, sh, data in out]
