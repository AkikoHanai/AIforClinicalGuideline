"""Minds 診療ガイドライン作成マニュアル 2020 ver.3.0 の公式テンプレート(all_template_2020ver3_0_r3.xlsx)から、ポータルが記入する様式の白紙を、様式ごとの Excel にして取り出す。
  python3 platform/minds/build_form_skeletons.py <公式テンプレートのパス>      出力: platform/portal/api/minds_forms/<様式>.xlsx、<様式>.parts.json
テンプレートの書式(罫線・結合・列幅・行の高さ・入力規則・数式)は、そのまま残す。「目次に戻る」のリンクと、記入方法・記入例のシートは、入れない。
図形(SR-2 の矢印)と、選択のボタン(RC-1、RC-4)は、openpyxl では保存されないため、テンプレートの部品(XML)を <様式>.parts.json に取り出す。ポータルは、記入の後に、この部品を出力へ戻す。
テンプレートと変える点は 1つ: RC-1 の「エビデンスの強さ」は、テンプレートでは「A(強)」が選ばれた状態である。選択は委員の判断のため、どれも選ばれていない状態にする。
ポータル(portal/api/minds_forms.py)は、この白紙のセルに記入して、様式ごとのファイルを出力する(統括委員長の指示 2026-12-02: Minds の書類を、テンプレートに沿って用意する)。
公式テンプレートは Minds(公益財団法人 日本医療機能評価機構)の著作物である。白紙は、本ガイドラインの作成のためにだけ使う。"""
import json, os, re, sys, zipfile
import openpyxl
from openpyxl.styles.cell_style import StyleArray
from openpyxl.utils.indexed_list import IndexedList

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "portal", "api", "minds_forms")
FORMS = ["SR-1", "SR-2", "SR-3", "SR-4", "SR-5-1", "SR-8", "SR-9", "SR-11", "SR-12", "SR-15", "RC-1", "RC-4", "RC-5"]   # ポータルが記入する様式
KEEP = ("drawing", "vmlDrawing", "ctrlProp")   # 出力へ戻す部品の種類(印刷の設定は戻さない)


def parts(z, sheet_path):
    """シートの図形・選択のボタンの部品。なければ None。
    戻り値: {"tail": シートの XML の末尾に入れる要素, "rels": [[Id, Type, Target]], "parts": {部品のパス: XML}, "overrides": {部品のパス: ContentType}, "defaults": {拡張子: ContentType}}"""
    rp = sheet_path.replace("worksheets/", "worksheets/_rels/") + ".rels"
    if rp not in z.namelist(): return None
    rels = []
    for m in re.finditer(r"<Relationship ([^>]*)/>", z.read(rp).decode("utf-8")):
        a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1)))
        if a["Type"].rsplit("/", 1)[-1] in KEEP: rels.append(a)
    if not rels: return None
    x = z.read(sheet_path).decode("utf-8"); i = x.find("<drawing "); j = x.rindex("</worksheet>")
    if i < 0: return None
    tail = x[i:j]; ct = z.read("[Content_Types].xml").decode("utf-8"); out = {"tail": tail, "rels": [], "parts": {}, "overrides": {}, "defaults": {}}
    for k, a in enumerate(rels):   # Id を、出力のシートのほかの関係と重ならない名前にする
        new = f"rIdT{k + 1}"; tail = re.sub(rf'r:id="{a["Id"]}"', f'r:id="{new}"', tail); path = "xl/" + a["Target"].replace("../", "")
        xml = z.read(path).decode("utf-8")
        xml = xml.replace(' checked="Checked"', "").replace("<x:Checked>1</x:Checked>", "")   # テンプレートは、RC-1 の「A(強)」が選ばれた状態である。選択は委員の判断のため、どれも選ばれていない状態にする
        out["rels"].append([new, a["Type"], a["Target"]]); out["parts"][path] = xml
        if path.replace("xl/", "xl/").rsplit("/", 1)[0] + "/_rels/" + path.rsplit("/", 1)[1] + ".rels" in z.namelist(): sys.exit(f"{path} が、ほかの部品を参照しています(画像など)。この部品は、取り出せません")
        m = re.search(rf'<Override PartName="/{re.escape(path)}" ContentType="([^"]+)"/>', ct)
        if m: out["overrides"]["/" + path] = m.group(1)
        else:
            ext = path.rsplit(".", 1)[1]; m = re.search(rf'<Default Extension="{ext}" ContentType="([^"]+)"/>', ct); out["defaults"][ext] = m.group(1)
    out["tail"] = tail; return out


def main(template):
    os.makedirs(OUT, exist_ok=True); z = zipfile.ZipFile(template)
    wbx = z.read("xl/workbook.xml").decode("utf-8"); rid = {}
    for m in re.finditer(r"<Relationship ([^>]*)/>", z.read("xl/_rels/workbook.xml.rels").decode("utf-8")):
        a = dict(re.findall(r'(\w+)="([^"]*)"', m.group(1))); rid[a["Id"]] = "xl/" + a["Target"].lstrip("/").replace("xl/", "")
    sheet_path = {name: rid[r] for name, r in re.findall(r'<sheet [^>]*name="([^"]+)"[^>]*r:id="([^"]+)"', wbx)}
    for code in FORMS:
        wb = openpyxl.load_workbook(template); name = f"{code}　テンプレート"
        if name not in wb.sheetnames: sys.exit(f"テンプレートに、シート「{name}」がありません")
        for ws in list(wb.worksheets):
            if ws.title != name: wb.remove(ws)
        ws = wb[name]; ws.title = code; ws["A1"].hyperlink = None; ws["A1"].value = None
        for dn in list(wb.defined_names): del wb.defined_names[dn]   # ほかのシートを指す名前の定義を残さない
        wb._cell_styles = IndexedList([StyleArray()])   # 書式の表を、このシートが使う書式だけにする(テンプレート全体の 685種類を残すと、読み書きが遅い)。セルの書式は、セルが持っているため、変わらない
        wb.save(os.path.join(OUT, f"{code}.xlsx")); p = parts(z, sheet_path[name]); pj = os.path.join(OUT, f"{code}.parts.json")
        if p: json.dump(p, open(pj, "w", encoding="utf-8"), ensure_ascii=False)
        elif os.path.exists(pj): os.remove(pj)
        print(code, ws.dimensions, ("部品 " + "、".join(sorted({t.rsplit("/", 1)[-1] for _, t, _ in p["rels"]})) + f" {len(p['rels'])}件") if p else "")


if __name__ == "__main__":
    if len(sys.argv) < 2: sys.exit(__doc__)
    main(sys.argv[1])
