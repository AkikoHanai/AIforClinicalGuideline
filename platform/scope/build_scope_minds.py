"""Scope を、Minds診療ガイドライン作成マニュアル2020 ver.3.0 の公式テンプレート(all_template_2020ver3_0_r3.xlsx)の SC-1〜SC-4 に記入して、Excel で出力する。
  python3 platform/scope/build_scope_minds.py [テンプレートのパス]     出力: platform/scope/out/minds/
    SC-1_疾患トピックの基本的特徴.xlsx / SC-2_診療アルゴリズム.xlsx / SC-3_スコープ.xlsx / SC-4_<番号>_<名称>.xlsx(CQ・FRQごとに 15件)
テンプレートの書式(罫線・結合・入力規則)をそのまま使い、記入するセルだけを書く。セルの高さと一部の列幅だけを、本文が収まるように変える。
出典: 提案書v2、承認済み企画書、前回Scope(2021-07-02)、統括委員長の決定(approved_plan.json と指示)、2023年版 総論(units.json。原文のまま引用)。出典にない項目は書かない。
公式テンプレートは Minds の著作物であり、リポジトリには置かない(引数または環境変数 MINDS_TEMPLATE で指定する)。
テンプレートがないときは、出力済みのファイルを土台にして、企画書で変わる箇所(SC-2 の区分、SC-3 の CQ・FRQ の一覧、SC-4 の全項目)だけを書き直す。"""
import json, math, os, re, sys
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out", "minds")
DEFAULT_TEMPLATE = "/root/.claude/uploads/35fc0347-4843-50a8-8bae-67db746000d0/b454e3c2-all_template_2020ver3_0_r3.xlsx"
PLAN = json.load(open(os.path.join(HERE, "..", "governance", "approved_plan.json"), encoding="utf-8"))
UNITS = {u["key"]: u for u in json.load(open(os.path.join(HERE, "..", "data", "gl2023", "units.json"), encoding="utf-8"))}
TITLE = PLAN["タイトル"]; ITEMS = PLAN["SR項目"] + PLAN["FRQ項目"]
LINE = 16.5   # 1行の高さ(11pt)


# 推奨の決定の方法(SC-3 の F68)。投票の方法は、統括委員長の指示(2026-12-07)で改めた: 全ての CQ を 1回で投票、EtD の提出と COI の確認の後に開始、棄権は一致の割合の分母から除く。統括委員長の決定(2026-12-10): 棄権した委員は、参加(75%)に数えない。会議についての文は、置かない(統括委員長の指摘 2026-12-07:「Minds の会議の記載など存在しない」)
F68_HEAD = "推奨の決定は、エビデンスの評価と統合で作成した資料を参考に、「アウトカム全体にわたる総括的なエビデンスの確実性」「望ましい効果と望ましくない効果のバランス」「患者・市民の価値観と希望」を考慮して行う。資源の利用(コスト)は、特に高額が予想される場合にのみ検討する。"
F68_VOTE = "投票: ポータルの電子投票で行う(1人1回、投票後は変更不可、無記名、終了まで集計を表示しない)。全てのCQを、1回で投票する(FRQは、推奨を作成しない項目であり、投票の対象外とする)。投票は、統括委員会が、全てのCQのEtDの提出(担当の委員が「提出」を押したCQが、投票可能になる)と、委員のCOIを確認した後に開始する。投票者は、COIを確認した統括委員会と診療ガイドライン作成グループの委員であり、患者代表は含めない。COIなどで除外された委員、直接評価された論文の筆頭著者、そのCQのSRを行った委員は、そのCQに投票しない。\n成立: 資格のある委員の75%以上が参加し(参加は、1〜5のどれかに投票した委員。棄権は、参加の人数の外とする)、最多の選択肢が、棄権を除いた票の80%以上のとき。意見の一致をみないときは、投票を繰り返し、3回で一致をみないときは「推奨なし」とする。"
F68_TAIL = "推奨の強さ: 1 強い推奨(行う)、2 弱い推奨(行う)、3 なし(明確な推奨はできない)、4 弱い推奨(行わない)、5 強い推奨(行わない)。"
F68 = F68_HEAD + "\n" + F68_VOTE + "\n" + F68_TAIL


# 統括委員長の決定(2026-12-10)で改めた文: (以前の文, 改めた文)。出力済みの SC-3 を土台に更新するときに、置き換える
UPD_1210 = [("介入成分名(MeSH の見出し語。見出し語がない成分は、成分名)", "介入成分名(MeSH の見出し語と、成分名の語。見出し語がない成分は、成分名の語)"),
            ("バイアスリスクと非直接性を、0/-1/-2で、2名が独立に評価する。盲検化は、", "バイアスリスクと非直接性を、0/-1/-2で、2名が独立に評価する。AIが下書きを示し、担当の委員が修正する(既存のガイドラインが評価した研究、2023年版の引用文献として登録した文献も、同じ手順で評価する)。2名の内容が違うときは、ポータルが2名に協議の依頼を通知し、2名が協議して確定する。盲検化は、"),
            ("統合値と絶対効果は、委員が記入する。アウトカムは、全CQ・FRQで「CIPN」の1つである。", "統合値(リスク比と95%信頼区間。逆分散法、ランダム効果モデル)と絶対効果は、ポータルが、SR-5の分母・分子から自動で計算し、担当の委員が、確かめて修正する。アウトカムは、全CQ・FRQで「CIPN」の1つである。害のアウトカムは、CIPNの悪化である。"),
            ("草案に対して、外部評価とパブリックコメントを募集する。評価を参考にして、最終調整する。", "草案に対して、外部評価とパブリックコメントを募集する。草案は、PDFで、学会ホームページから配布する。評価を参考にして、最終調整する。")]


def sentences(key, idx):
    t = re.sub(r"\^[^^]*\^", "", UNITS[key]["paras"][idx])
    t = re.sub(r"[（(](?:表|図)\s*[0-9０-９]+[）)]", "", t)   # 2023年版の図表への参照は、この様式にはないため除く
    return [s.strip() for s in re.split(r"(?<=。)", t) if s.strip()]


def quote(key, idx, which):
    return "".join(sentences(key, idx)[i] for i in which)


def units(s):
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in s)


def lines_needed(text, width_units):
    cpl = max(8, width_units * 0.80)
    return sum(max(1, math.ceil(units(p) / cpl)) for p in str(text).split("\n"))


def load(template, sheet, new_title):
    """テンプレートを読み、指定のシートだけを残す(目次への戻りリンクは外す)。"""
    wb = openpyxl.load_workbook(template)
    for ws in list(wb.worksheets):
        if ws.title != sheet: wb.remove(ws)
    ws = wb[sheet]; ws.title = new_title
    ws["A1"].hyperlink = None; ws["A1"].value = None
    return wb, ws


def fit(ws, area):
    """印刷・PDFで、横幅を1ページに収める。"""
    ws.print_area = area; ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = openpyxl.worksheet.properties.PageSetupProperties(fitToPage=True)


def width(ws, c1, c2):
    from openpyxl.utils import get_column_letter as L, column_index_from_string as I
    return sum((ws.column_dimensions[L(c)].width or 8.43) for c in range(I(c1), I(c2) + 1))


def set_text(ws, anchor, text, r1, r2, c1, c2, wrap_center=False):
    """結合セルに本文を書き、本文が収まるように行の高さを上げる(既存の高さより低くしない)。"""
    cell = ws[anchor]; cell.value = text
    cell.alignment = Alignment(wrap_text=True, vertical="top", horizontal=cell.alignment.horizontal)
    need = lines_needed(text, width(ws, c1, c2)) * LINE + 14; have = sum((ws.row_dimensions[r].height or 15.0) for r in range(r1, r2 + 1))
    if need > have:
        for r in range(r1, r2 + 1): ws.row_dimensions[r].height = need / (r2 - r1 + 1)


# ---------------------------------------------------------------- SC-1
def sc1(template):
    wb, ws = load(template, "SC-1　テンプレート", "SC-1")
    for c in "ABCDEFGHI": ws.column_dimensions[c].width = 12
    feat = ("がん薬物療法に伴う末梢神経障害(CIPN)は、がん薬物療法に関連して高頻度にみられる有害事象である。主な症状には、しびれ、疼痛、感覚低下、異常感覚、運動障害などがあり、患者の生活の質(quality of life:QOL)の低下、日常生活動作(activities of daily living:ADL)の制限、治療継続への影響、および全人的苦痛の増大につながる重要な病態である。\n"
            + quote("B", 0, [0, 1]))
    epi = quote("A", 0, [0, 2]) + "\n" + quote("E", 0, [0])
    flow = quote("H", 1, [0]) + "\n" + quote("J_1", 5, [0]) + "\n本ガイドラインは、CIPNの予防(薬物療法・非薬物療法)と治療(薬物療法・非薬物療法)をCQとして扱う。"
    for anchor, text, r1, r2 in (("A4", feat, 4, 14), ("A16", epi, 16, 26), ("A28", flow, 28, 38)): set_text(ws, anchor, text, r1, r2, "A", "I")
    fit(ws, "A2:I38")
    return wb


# ---------------------------------------------------------------- SC-2
def sc2_labels():
    """SC-2 の枠の文(左: 予防、右: 治療)。個別の介入は載せない(介入を行うかどうかは、推奨で決まる。CQ・FRQ の一覧は SC-3、PICO は SC-4)。
    区分は、企画書の SR項目の区分。FRQ のある区分には「・FRQ」を付ける(FRQ項目の「分類」)。"""
    cat = []
    for x in PLAN["SR項目"]:
        c = re.sub(r"\(監修.*?\)$", "", x["区分"])
        if c not in cat: cat.append(c)
    frq = {x.get("分類") for x in PLAN["FRQ項目"]}
    lab = lambda c: f"{c}(CQ{'・FRQ' if c in frq else ''})"
    left = [(lab(c), False) for c in cat if c.endswith("予防")]
    right = [("CIPNの評価", False), ("↓", None), ("被疑薬の延期・減量・中止", False), ("↓", None)] + [(lab(c), False) for c in cat if c.endswith("治療")]
    return left, right


def sc2(template):
    wb, ws = load(template, "SC-2　テンプレート", "SC-2")
    for rng in list(ws.merged_cells.ranges):
        if str(rng) == "A4:I14": ws.unmerge_cells(str(rng))
    ws["A4"].value = None
    for c in "ABCDEFGHI": ws.column_dimensions[c].width = 15
    thin = Side(style="thin", color="000000"); border = Border(left=thin, right=thin, top=thin, bottom=thin)
    font = Font(name="游ゴシック Medium", size=11); head = PatternFill("solid", fgColor="DAE3F3"); grp = PatternFill("solid", fgColor="EDEDED")

    def box(r, c1, c2, text, fill=None, bold=False):
        ws.merge_cells(start_row=r, start_column=c1, end_row=r, end_column=c2)
        for c in range(c1, c2 + 1): ws.cell(row=r, column=c).border = border
        cell = ws.cell(row=r, column=c1, value=text); cell.font = Font(name=font.name, size=11, bold=bold); cell.alignment = Alignment(wrap_text=True, horizontal="center", vertical="center")
        if fill: cell.fill = fill
        ws.row_dimensions[r].height = 22 if lines_needed(text, (c2 - c1 + 1) * 15) < 2 else 40

    def arrow(r, c1, c2):
        ws.merge_cells(start_row=r, start_column=c1, end_row=r, end_column=c2); cell = ws.cell(row=r, column=c1, value="↓"); cell.alignment = Alignment(horizontal="center"); cell.font = font
    box(4, 1, 9, "がん薬物療法を受ける患者(CIPNを呈しうる、あるいは呈している)", head, True); arrow(5, 1, 9)
    box(6, 1, 4, "予防", head, True); box(6, 6, 9, "治療(CIPNを呈している患者)", head, True)
    left, right = sc2_labels()
    for k, (t, g) in enumerate(left): box(7 + k, 1, 4, t, grp if g else None, g)
    for k, (t, g) in enumerate(right):
        if g is None: arrow(7 + k, 6, 9)
        else: box(7 + k, 6, 9, t, grp if g else None, g)
    end = 7 + max(len(left), len(right))
    fit(ws, f"A2:I{end}")
    return wb


# ---------------------------------------------------------------- SC-3
def cq_list():
    return "【SR項目(CQ)】\n" + "\n".join(f"・{x['名称']}" for x in PLAN["SR項目"]) + "\n【FRQ】\n" + "\n".join(f"・{x['名称']}" for x in PLAN["FRQ項目"])


def sc3(template):
    wb, ws = load(template, "SC-3　テンプレート", "SC-3")
    for c in "IJK": ws.column_dimensions[c].width = 24
    ws["D3"].value = SC3_VERSION; ws["C4"].value = SC3_DATE; ws["C5"].value = "ガイドライン統括委員会 委員長 華井明子"
    cq = cq_list()
    V = {  # アンカー: (本文, 先頭行, 末尾行, 先頭列, 末尾列)
      "F7": (TITLE + "(日本がんサポーティブケア学会 編)", 7, 9),
      "F10": ("がん薬物療法に伴う末梢神経障害(chemotherapy-induced peripheral neuropathy:CIPN)を有する、または発症する可能性のある成人がん患者を対象とし、医師、看護師、薬剤師、作業療法士、理学療法士などを含む多職種医療チームが診療に活用できる指針を示すことを目的とする。\n改善するアウトカム: 予防としてはCIPNの発症頻度や症状(しびれ、疼痛)の軽減、治療としては症状(しびれ、疼痛)の軽減。", 10, 12),
      "F13": ("がん薬物療法に伴う末梢神経障害(CIPN)の診療(予防・治療)", 13, 15),
      "F16": ("Individual perspective(個人の視点)", 16, 18),
      "F19": ("医師、看護師、薬剤師、理学療法士、作業療法士など、がん薬物療法に関わる医療者。がん薬物療法に関わる医療施設。", 19, 21),
      "F22": ("米国臨床腫瘍学会(ASCO)2014年版、ASCO 2020年update版、欧州臨床腫瘍学会(ESMO)2020年版のガイドライン、およびがん薬物療法に伴う末梢神経障害マネジメントの手引き2017年版が存在する。本ガイドラインは、2023年版の改訂であり、今回新規の海外ガイドラインはない。", 22, 24),
      "F25": ("カバーする範囲: がん薬物療法に伴う末梢神経障害を呈しうる、あるいは呈している成人(18歳以上)のがん患者。性別は、男性・女性を含む(がん種による差がある)。地理的要件はない。" + F25_1217 + "\nカバーしない範囲: 急性神経障害、神経疾患の合併例。糖尿病性神経障害や脊髄・脳病変など他の原因による神経障害、診断・治療上の境界領域は、必要に応じて総論で解説する。小児患者のCIPN対策は、総論Nとしてガイドライン委員会に依頼する。", 25, 27),
      "F52": ("記載しない", 52, 54),
      "F55": ("文献データベース: PubMed(英語)。Cochrane Library、医中誌Webは検索しない(理由は方法に記載する)。\n検索期間: 前回の検索の終了日の翌日から2026年11月30日まで。\n検索式: 全ての CQ・FRQ に共通の式(前回Scope の式の、がん患者の語と、末梢神経障害の語)と、各 CQ・FRQ の介入成分名(MeSH の見出し語と、成分名の語。見出し語がない成分は、成分名の語)を、AND で結ぶ。各 CQ・FRQ の式は、ポータルの「検索の記録」に示す。\n既存のガイドライン: ASCO 2014年版・2020年update版、ESMO 2020年版。\n文献のソース: ① PubMedを用いた系統的文献検索、② 既存のガイドラインに引用されている文献、③ がん薬物療法に伴う末梢神経障害マネジメントの手引き2017年版に引用されている文献、④ 作成委員の任意のサーベイランスにより抽出した文献。\n検索の過程は、再現できるように記録し、ガイドライン内に記載する。効果のサーベイランスの範囲は、CIPNに限定する。", 55, 60),
      "F61": ("適格基準: 18歳以上を対象とする。英語(総説および原著)で記載されている。対象患者はがん患者である。国内で施行可能な方法・薬物である(保険適応の有無は問わない)。原著は、メタアナリシス、無作為化比較試験、または分析疫学的研究(コホート研究、症例対照研究、横断研究)、記述研究(症例報告、ケースシリーズ)のいずれかである。記述研究と英語総説の内容は、解説で紹介してよいが、推奨の根拠にはしない。原著は英語に限定する(予備調査で、評価に値する日本語論文がなかったため)。\n" + F61_1217 + "\n選択の手順: 一次スクリーニング(タイトル・抄録)と二次スクリーニング(全文)を、それぞれ2名が独立に行う。2名の判定が一致しないときは、2名の協議に第三者の意見(SR委員長への報告)を加えて決める。" + F61_PROC_1217, 61, 63),
      "F64": ("個別研究の評価: Minds SR-5(旧称 様式4-5)。バイアスリスクと非直接性を、0/-1/-2で、2名が独立に評価する。AIが下書きを示し、担当の委員が修正する(既存のガイドラインが評価した研究、2023年版の引用文献として登録した文献も、同じ手順で評価する)。2名の内容が違うときは、ポータルが2名に協議の依頼を通知し、2名が協議して確定する。盲検化は、二重盲検=0、単盲検=-1、非盲検=-1、記載なし=-1とし、-2は使わない。\n研究特性: がん種、薬剤名、化学療法の分類を記録し、エビデンス総体(SR-8)とSoFは、分類で層別する。\nエビデンス総体: Minds SR-8(絶対効果指標の結果を記入する場合)。確実性は、A(強)〜D(非常に弱い)。統合値(リスク比と95%信頼区間。逆分散法、ランダム効果モデル)と絶対効果は、ポータルが、SR-5の分母・分子から自動で計算し、担当の委員が、確かめて修正する。アウトカムは、全CQ・FRQで「CIPN」の1つである。害のアウトカムは、CIPNの悪化である。", 64, 66),
      "F68": (F68, 68, 70),
      "F71": ("追加すべき事項(活用方法、評価方法など)を記載し、草案を作成する。草案に対して、外部評価とパブリックコメントを募集する。草案は、PDFで、学会ホームページから配布する。評価を参考にして、最終調整する。", 71, 73),
      "F74": ("外部評価委員(仮。松岡歩、横田知哉、浜野純、桜井なおみ)が、Scopeの完成前と、ガイドラインの完成前に、個別にコメントを提出する。診療ガイドライン作成グループは、各コメントについて、内容を変更する必要性を討議して、対応を決定する。パブリックコメントも同様とする。", 74, 76),
      "F77": ("外部評価とパブリックコメントへの対応が終了したら、診療ガイドライン統括委員会が公開の最終決定をする。出版は2028年6月頃。書籍(予定出版社 金原出版)、学会ホームページ(出版1年後より)、Mindsホームページ。継続的な改訂体制は、有り。", 77, 79)}
    for anchor, (text, r1, r2) in V.items(): set_text(ws, anchor, text, r1, r2, "F", "K")
    # (8) 重要臨床課題
    issue2 = ("CIPNの治療(薬物療法および非薬物療法)。日本国内で使用されているものの海外ガイドラインでは扱いが少ない薬剤(ビタミンB12製剤、漢方薬、NSAIDs、オピオイドなど)と、冷却、圧迫、運動療法、鍼灸などの非薬物療法について、有効性と安全性を検討し、国内の診療実態に即した推奨を示す。前回エビデンスが不足していた項目は、FRQ(Future Research Question)として今回新設した。")
    set_text(ws, "H28", "CIPNの予防(薬物療法および非薬物療法)", 28, 30, "H", "K")
    ws["F34"].value = None   # 重要臨床課題は2つ(3は該当なし)。課題3の枠は、課題2の枠に合わせる
    ws.unmerge_cells("H31:K33"); ws.unmerge_cells("H34:K40"); ws.merge_cells("H31:K40"); set_text(ws, "H31", issue2, 31, 40, "H", "K")
    # (9) CQリスト: 15行を1つの枠に書く(テンプレートの CQ1〜CQ3 の枠を、1つの結合セルにまとめる)
    for rng in ("G41:K42", "G43:K44", "G45:K50"): ws.unmerge_cells(rng)
    for c in ("F43", "F45"): ws[c].value = None
    ws["F41"].value = "CQ・FRQ："; ws.merge_cells("F41:F50"); ws.merge_cells("G41:K50")
    ws["F41"].alignment = Alignment(wrap_text=True, vertical="top"); set_text(ws, "G41", cq, 41, 50, "G", "K")
    fit(ws, "A2:K79")
    return wb


# ---------------------------------------------------------------- SC-4
def plain(n):
    """介入の名称。項目の名称(「〜による予防」「〜による治療」。統括委員長の指示 2026-12-07)から、「による予防」「による治療」を除く。"""
    return re.sub(r"による(治療|予防)$", "", n)


def sc4(template, x):
    wb, ws = load(template, "SC-4　テンプレート", "SC-4")
    sc4_fill(ws, x)
    return wb


def sc4_fill(ws, x):
    """SC-4 の記入(テンプレートのシートにも、出力済みのシートにも書ける)。予防か治療かは、企画書の区分(FRQ は分類)で決める。"""
    treat = "治療" in (x.get("区分") or x.get("分類") or "")
    ws["A4"].value = "CIPNの治療(薬物療法および非薬物療法)" if treat else "CIPNの予防(薬物療法および非薬物療法)"
    ws["B11"].value = "指定なし"                                        # 男性・女性を含む
    ws["B12"].value = None; ws["D12"].value = "18歳以上(成人)"
    ws["B13"].value = "がん化学療法を受ける患者(" + ("CIPNを呈している" if treat else "CIPNを発症しうる") + ")"
    ws["B14"].value = "なし"
    ws["B15"].value = "男性・女性を含む。がん種によって、性別の構成に差がある。"
    ws["A17"].value = plain(x["名称"]); ws["E17"].value = SC4_C   # I(介入)は、介入の名称(項目の名称の「による予防」「による治療」の前の部分)
    ws["B22"].value = "CIPN(症状の有無で評価する)"; ws["F22"].value = "益"; ws["G22"].value = "評価しない"; ws["I22"].value = None; ws["J22"].value = "○"
    ws["A33"].value = ("CIPNを呈している患者に対して、CIPNの治療として、" if treat else "がん化学療法を受ける患者に対して、CIPNの予防として、") + plain(x["名称"]) + "は推奨されるか。"
    for a in ("A4", "B15", "A17", "E17", "A33"): ws[a].alignment = Alignment(wrap_text=True, vertical="top", horizontal="left")
    ws["B13"].alignment = Alignment(wrap_text=True, vertical="center", horizontal="left"); ws["B22"].alignment = Alignment(wrap_text=True, vertical="center", horizontal="left")
    ws.row_dimensions[22].height = 32; ws.row_dimensions[13].height = 32; ws.row_dimensions[15].height = 32
    fit(ws, "A2:J40")

# 統括委員長の決定(2026-12-17。適格基準と PICO の補足)。SC-3 の「カバーする範囲」(F25)と「適格基準」(F61)に加える文、SC-4 の対照(E17)
F25_1217 = "化学療法の期間中に発症する CIPN(Acute CIPN)は、対象に含める(急性の判定の発症時期は、抗がん薬の投与期間中とする)。CIPN を対象とし、糖尿病などの合併例を含む研究は、対象に含める(統括委員長の決定 2026年12月17日)。"
F61_1217 = ("統括委員長の決定(2026年12月17日): 介入の内容(用量、方法、期間)は、解説に記載する。対照は、無治療とし、偽薬と通常のケアを含む。アウトカムの評価尺度と評価時点は、解説に記載する。"
            "がん患者と、がん以外の患者の両方を含む研究は、解説に記載する。"
            "急性神経障害は、除外する。化学療法の期間中に発症する CIPN(Acute CIPN)は、対象に含める。急性の判定の発症時期は、抗がん薬の投与期間中とする。"
            "神経障害性疼痛の全般を対象とし、抄録に CIPN の患者を含むと記載がある研究は、対象に含める。CIPN を対象とし、糖尿病などの合併例を含む研究は、対象に含める。")
# 統括委員長の指示(2026-12-18「文献決定の手順に一部追記」。箇所は、Scope の「選択の手順」と手順書の「手順」。追記する文は、手順に関わる決定の 2文): 「選択の手順」の段に加える文
F61_PROC_1217 = "RCT が 1件以上ある項目は、観察研究を採用しない。重要な観察研究は、解説に記載する。「介入試験がある」の判定は、二次スクリーニングの時に、SR委員が行う。一次スクリーニングは、観察研究を除外しない(統括委員長の決定 2026年12月17日)。"
SC4_C = "無治療(偽薬、通常のケアを含む)"
# SC-3 の版の表示(バージョン、作成日)。統括委員長の選択(2026-12-19)「第2版に改める」: 第1版(2026年11月25日)に、統括委員長の決定(2026年12月17日)の文を加えた版を、第2版(2026年12月18日)とする
SC3_VERSION = "第2版"; SC3_DATE = "2026年12月18日"

def safe(s):
    return re.sub(r'[\\/:*?"<>|\n\r]', "_", s).strip()


def main(template):
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        if f.endswith(".xlsx"): os.remove(os.path.join(OUT, f))
    made = {"SC-1_疾患トピックの基本的特徴.xlsx": sc1(template), "SC-2_診療アルゴリズム.xlsx": sc2(template), "SC-3_スコープ.xlsx": sc3(template)}
    for x in ITEMS: made[f"SC-4_{safe(x['名称'])}.xlsx"] = sc4(template, x)
    for name, wb in made.items(): wb.save(os.path.join(OUT, name))
    print(f"{len(made)}件: {OUT}")


def update_existing():
    """テンプレートがないとき: 出力済みのファイルを土台にして、企画書で変わる箇所だけを書き直す。名称が変わった項目の SC-4 は、以前の名称のファイルを土台にする。"""
    p = lambda n: os.path.join(OUT, n)
    wb = openpyxl.load_workbook(p("SC-2_診療アルゴリズム.xlsx")); ws = wb.worksheets[0]; left, right = sc2_labels()
    for k, (t, g) in enumerate(left):
        if not ws.cell(row=7 + k, column=1).value: sys.exit("SC-2 の枠の数が変わりました。テンプレートから作り直してください")
        ws.cell(row=7 + k, column=1).value = t
    for k, (t, g) in enumerate(right):
        if not ws.cell(row=7 + k, column=6).value: sys.exit("SC-2 の枠の数が変わりました。テンプレートから作り直してください")
        ws.cell(row=7 + k, column=6).value = "↓" if g is None else t
    if ws.cell(row=7 + len(left), column=1).value or ws.cell(row=7 + len(right), column=6).value: sys.exit("SC-2 の枠の数が変わりました。テンプレートから作り直してください")
    wb.save(p("SC-2_診療アルゴリズム.xlsx"))
    wb = openpyxl.load_workbook(p("SC-3_スコープ.xlsx")); set_text(wb.worksheets[0], "G41", cq_list(), 41, 50, "G", "K")
    if str(wb.worksheets[0]["F68"].value or "").startswith(F68_HEAD[:30]): set_text(wb.worksheets[0], "F68", F68, 68, 70, "F", "K")   # 推奨の決定の方法(投票の方法を改めた。統括委員長の指示 2026-12-07)
    else: sys.exit("SC-3 の「推奨の決定の方法」の枠(F68)の内容が、出力済みのファイルと違います。テンプレートから作り直してください")
    for row in wb.worksheets[0].iter_rows():   # 検索期間の終わり(統括委員長の指示 2026-11-30: 2026年11月30日まで)
        for c_ in row:
            if isinstance(c_.value, str) and "検索期間: 前回の検索の終了日の翌日から" in c_.value: c_.value = re.sub(r"前回の検索の終了日の翌日から\d{4}年\d{1,2}月\d{1,2}日まで", "前回の検索の終了日の翌日から2026年11月30日まで", c_.value)
            if isinstance(c_.value, str) and "検索式: 前回(2023年版)の式を用いる。" in c_.value:   # 検索式は、共通＋介入成分名の規則で決まる(統括委員長の指示 2026-11-30)。以前の記載(前回の式を用いる。担当者が介入語を省いて検索してよい)を改める
                c_.value = re.sub(r"検索式: 前回\(2023年版\)の式を用いる。(担当者は、自分の担当部分で該当しない介入語を省いて検索してよい。)?", "検索式: 全ての CQ・FRQ に共通の式(前回Scope の式の、がん患者の語と、末梢神経障害の語)と、各 CQ・FRQ の介入成分名(MeSH の見出し語と、成分名の語。見出し語がない成分は、成分名の語)を、AND で結ぶ。各 CQ・FRQ の式は、ポータルの「検索の記録」に示す。", c_.value)
            for old_, new_ in UPD_1210:   # 統括委員長の決定(2026-12-10)で改めた文(出力済みのファイルの文を、置き換える)
                if isinstance(c_.value, str) and old_ in c_.value: c_.value = c_.value.replace(old_, new_)
            if isinstance(c_.value, str) and "一次スクリーニング(" + "題" + "名・抄録)" in c_.value: c_.value = c_.value.replace("一次スクリーニング(" + "題" + "名・抄録)", "一次スクリーニング(タイトル・抄録)")   # 論文の Title は「タイトル」と書く(統括委員長の指摘 2026-12-01)
    ws3 = wb.worksheets[0]   # 統括委員長の決定(2026-12-17): カバーする範囲(F25)と適格基準(F61)に、決定の文を加える(加えた後のファイルには、加えない)
    if str(ws3["A3"].value or "").startswith("バージョン") and str(ws3["A4"].value or "").startswith("作成日"): ws3["D3"].value = SC3_VERSION; ws3["C4"].value = SC3_DATE   # 版の表示(統括委員長の選択 2026-12-19)
    else: sys.exit("SC-3 の版の表示の枠(A3、A4)の内容が、出力済みのファイルと違います。テンプレートから作り直してください")
    v = str(ws3["F25"].value or "")
    if F25_1217 not in v:
        if v.count("地理的要件はない。") != 1: sys.exit("SC-3 の枠(F25)の内容が、出力済みのファイルと違います。テンプレートから作り直してください")
        set_text(ws3, "F25", v.replace("地理的要件はない。", "地理的要件はない。" + F25_1217), 25, 27, "F", "K")
    # F61: 決定の文のうち、手順に関わる 2文は、「選択の手順」の段に置く(統括委員長の指示 2026-12-18)。「適格基準」の段と「選択の手順」の段を、決定の文で組み直す
    v = str(ws3["F61"].value or ""); mark = "(予備調査で、評価に値する日本語論文がなかったため)。\n"; proc = "\n選択の手順: "
    if v.count(mark) != 1 or v.count(proc) != 1 or not v.startswith("適格基準: "): sys.exit("SC-3 の枠(F61)の内容が、出力済みのファイルと違います。テンプレートから作り直してください")
    head = v[:v.index(mark) + len(mark)]; tail = v[v.index(proc):]
    if not tail.endswith(F61_PROC_1217): tail += F61_PROC_1217
    set_text(ws3, "F61", head + F61_1217 + tail, 61, 63, "F", "K")
    wb.save(p("SC-3_スコープ.xlsx"))
    keep = {"SC-1_疾患トピックの基本的特徴.xlsx", "SC-2_診療アルゴリズム.xlsx", "SC-3_スコープ.xlsx"}; books = {}
    for x in ITEMS:
        name = f"SC-4_{safe(x['名称'])}.xlsx"; src = next((n for n in [name] + [f"SC-4_{safe(o)}.xlsx" for o in x.get("旧名称") or []] if os.path.exists(p(n))), None)
        if not src: sys.exit(f"土台にする SC-4 がありません: {name}")
        wb = openpyxl.load_workbook(p(src)); ws = wb.worksheets[0]; cells = ("A4", "B13", "A17", "E17", "A33"); was = [ws[a].value for a in cells]
        sc4_fill(ws, x); keep.add(name)
        if src != name or was != [ws[a].value for a in cells]: books[name] = wb   # 内容も名称も変わらない項目は、書き直さない
    for name, wb in books.items(): wb.save(p(name))
    for f in os.listdir(OUT):
        if f.endswith(".xlsx") and f not in keep: os.remove(p(f))
    print(f"{len(keep)}件(出力済みのファイルを土台に更新): {OUT}")


if __name__ == "__main__":
    t = (sys.argv[1] if len(sys.argv) > 1 else "") or os.environ.get("MINDS_TEMPLATE", "") or DEFAULT_TEMPLATE
    if os.path.exists(t): main(t)
    else: update_existing()
