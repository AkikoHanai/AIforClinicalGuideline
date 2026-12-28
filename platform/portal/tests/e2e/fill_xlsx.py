"""Excel のファイルの、指定したセルに値を入れて、別の名前で保存する(通し確認で、委員が Excel で記入する操作の代わり)。
  python3 fill_xlsx.py <元のファイル> <保存するファイル> <シートの名前> <セル=値> [<セル=値> ...]      例: 判定 I5=採用 I6=除外 J6=がん患者でない
値を入れた後に、入れたセルの内容を 1行で表示する。"""
import sys
import openpyxl

src, dst, sheet, *pairs = sys.argv[1:]
wb = openpyxl.load_workbook(src); ws = wb[sheet]
for p in pairs:
    cell, _, value = p.partition("="); ws[cell] = value
wb.save(dst)
print("、".join(f"{p.partition('=')[0]}={ws[p.partition('=')[0]].value}" for p in pairs))
