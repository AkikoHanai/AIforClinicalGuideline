"""ポータルに、委員が使う資料を全て登録し、登録された内容を確認する(統括委員長の Mac。何度実行しても同じ結果になる)。
  ./setup_portal.sh      (リポジトリ直下)
登録するもの:
  0. 企画書の項目(CQ・FRQ、総論)の名称・担当 → 登録済みの項目を、企画書に合わせる
  1. 手順書(Word)と用語の定義      → ポータルの「手順書」
  2. 2023年版の総論の本文・依頼書    → 「総論の執筆・査読」の各行(2023年版を参照する)
  3. 2023年版の CQ の記述           → 「EtD・推奨」の 2023年版の欄
  4. 検索の参考資料(前回の検索式・検索過程) → 「検索の記録」の参考の枠
  5. アウトカム CIPN(全 CQ・FRQ)
最後に、ポータルに登録された件数を表示する。[NG] の行が、登録されていないもの。
"""
import json, os, sys, traceback, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ETD_REV = __import__("re").search(r'^ETD_REV = "([^"]+)"', open(os.path.join(ROOT, "portal", "api", "draft45.py"), encoding="utf-8").read(), __import__("re").M).group(1)   # 推奨文案の下書きの、今の書き方の版
EXPECT_DOCS = ["操作マニュアル", "手順書_時期1", "手順書_時期2", "手順書_時期3", "手順書_時期4", "手順書_時期5", "手順書_時期6", "SR委員長の業務手順", "論文PDFの入手", "総論の執筆者の手順書", "用語の定義"]


def verify(tok):
    """ポータルに登録された件数。戻り値: [(OKか, 内容)]"""
    out = []
    docs = tok.call("GET", "/docs?missing=1&kind=all")   # 手順書と Scope(SC-1〜SC-4の18件); docs = docs if isinstance(docs, list) else []
    have = [d["name"] for d in docs if d.get("available", True)]; miss = [d["name"] for d in docs if d.get("available") is False]
    out.append((not miss and bool(have), f"手順書・Scope: 登録 {len(have)}件" + (f"、登録前 {', '.join(miss)}" if miss else "")))
    sor = tok.call("GET", "/gl2023/soron"); sor = sor if isinstance(sor, list) else []
    plan = tok.call("GET", "/soron"); plan = plan if isinstance(plan, list) else []
    n23 = len(json.load(open(os.path.join(ROOT, "data", "gl2023", "units.json"), encoding="utf-8"))); n_text = sum(1 for x in sor if x.get("paragraphs"))   # 2023年版にある総論の数(2023年版にない項目の本文は、ない)
    out.append((n_text >= n23, f"2023年版の総論の本文: {n_text}件(2023年版にある総論 {n23}件。総論の項目 {len(plan)}件のうち、2023年版にない項目は、本文がない)"))
    out.append((bool(sor) and any(x.get("docx_key") for x in sor), f"総論の依頼書(Word): {sum(1 for x in sor if x.get('docx_key'))}件"))
    gl = tok.call("GET", "/gl2023"); gl = gl if isinstance(gl, list) else []
    cqs = tok.call("GET", "/cq"); cqs = cqs if isinstance(cqs, list) else []
    out.append((bool(gl) and all(g.get("rec") or g.get("paragraphs") for g in gl), f"2023年版の CQ の記述: {len(gl)}件(CQ・FRQ {len(cqs)}件。2023年版にない CQ は、登録がない)"))
    bad = [c["id"] for c in cqs if (c.get("outcomes") or []) != ["CIPN"]]
    out.append((not bad and bool(cqs), "アウトカム CIPN: " + ("全 CQ・FRQ に登録済み" if not bad else f"CIPN でない CQ: {', '.join(bad)}")))
    # 企画書の項目と担当: ポータルの CQ・FRQ(名称、担当、CQ か FRQ か)と総論(タイトル、担当)が、企画書と同じか
    P = json.load(open(os.path.join(ROOT, "governance", "approved_plan.json"), encoding="utf-8")); have = {c["id"]: c for c in cqs}
    want = [(it, "SR") for it in P["SR項目"]] + [(it, "FRQ") for it in P["FRQ項目"]]
    diff = [it["名称"] for it, kind in want if (have.get(it["id"], {}).get("title"), list(have.get(it["id"], {}).get("assignees") or []), have.get(it["id"], {}).get("kind")) != (it["名称"], it["担当"], kind)]
    diff += [f"総論{k}" for k, v in P["総論"].items() if (lambda s: (s.get("title"), s.get("author")))(next((x for x in plan if x.get("key") == k), {})) != (v.rpartition(":")[0], v.rpartition(":")[2])]
    out.append((not diff and len(have) == len(want), f"企画書の項目と担当: CQ {len(P['SR項目'])}件・FRQ {len(P['FRQ項目'])}件、総論 {len(P['総論'])}件" + ("。企画書と同じ" if not diff else f"。企画書と違う: {', '.join(diff)}")))
    # 書名の表記(本番の記録で確かめる。統括委員長の指示 2026-12-23「手引きでなくガイドライン。絶対に間違えてはいけない。」): 総論のタイトルと、2023年版の総論の記録(タイトル、依頼書のファイルの名前)に、「手引き」に 2023年版・2028年版が続く表記がないこと
    sys.path.insert(0, os.path.join(ROOT, "governance")); import edition_check
    wrong = [f"総論{s_.get('label') or s_.get('key')}のタイトル" for s_ in plan if edition_check.PAT.search(str(s_.get("title", "")))] + [f"2023年版の総論{g_.get('key')}の記録" for g_ in sor if edition_check.PAT.search(str(g_.get("title", "")) + " " + str(g_.get("docx_key", "")))]
    out.append((not wrong and bool(plan), "書名の表記(ポータルの総論のタイトル、依頼書の名前): 「手引き」に 2023年版・2028年版が続く表記 " + (f"{len(wrong)}件({'、'.join(wrong)})。./deploy_portal.sh の後に、もう一度 ./setup_portal.sh を実行してください" if wrong else "0件")))
    # 氏名の表記(本番の記録で確かめる。統括委員長の指摘 2026-12-09): 画面に出す担当・監修・総論の担当が、名簿の氏名(フルネーム)になるか。委員の記録の氏名が、名簿の氏名と同じか
    import re
    meta = tok.call("GET", "/meta"); names = (meta.get("names") if isinstance(meta, dict) else None) or {}
    roster = {re.sub(r"\(.*", "", m).strip() for lst in P["体制"].values() for m in lst}
    shown = [a for c in cqs for a in (c.get("assignees") or [])] + re.findall(r"監修:(.+?)\)", " ".join(str(c.get("category") or "") for c in cqs)) + [x for s_ in plan for x in str(s_.get("author") or "").split("・") if x and "委員会" not in x]
    short = sorted({a for a in shown if names.get(a, a) not in roster})
    users = tok.call("GET", "/users"); users = users if isinstance(users, list) else []
    odd = sorted({str(u.get("name", "")) for u in users if u.get("name") not in roster and not u.get("withdrawn")})
    gone = sorted({str(u.get("name", "")) for u in users if u.get("withdrawn")})   # 辞退した委員の記録のうち、アカウントの登録があるため、残した記録(役割は、止めてある)
    if gone: out.append(("確認", f"辞退した委員の記録(役割は、止めてあります。アカウントの登録があるため、記録を残しました。「利用者」の画面で確かめてください): {'、'.join(gone)}"))
    if not names: out.append((False, "氏名の表記: ポータルが、氏名の表示の対応を返さない(以前の版)。./deploy_portal.sh を実行してから、もう一度 ./setup_portal.sh を実行してください"))
    else: out.append((not short and not odd and bool(shown), f"氏名の表記: 担当・監修・総論の担当の表記 {len(set(shown))}件を、名簿の氏名(フルネーム)で表示。委員の記録 {len(users)}件の氏名は、名簿と同じ"
                      + (f"。【確認】名簿の氏名にならない表記: {'、'.join(short)}" if short else "") + (f"。【確認】名簿と違う、委員の記録の氏名: {'、'.join(odd)}" if odd else "")))
    # 設定を実行した利用者(統括委員長)のアカウントが、委員の記録に登録されているか(本番の設定の出力 2026-12-10:「アカウントの登録がある委員: 0名」)。
    # 登録がないと、画面に氏名が出ず、推奨の投票の投票者に入らない。登録は、統括委員長が「利用者」の画面で行う(プログラムは、登録しない)
    me = tok.call("GET", "/me"); me = me if isinstance(me, dict) else {}
    if me.get("name") and me.get("pid") and me.get("pid") != me.get("uid"): out.append((True, f"この設定を実行したアカウント: 委員の記録「{me['name']}」に登録済み"))
    else:   # アカウントは、ログインできて、役割がある(統括委員会)。委員の記録に、このアカウントの登録がない。2つは別の事実であり、分けて示す(統括委員長の指摘 2026-12-20:「私のメールアドレスは…登録済みだが」)
        out.append(("確認", f"この設定を実行したアカウント({me.get('email', '')}): ログインと操作は、できます(役割 {'・'.join(me.get('groups') or []) or 'なし'})。委員の記録への、このアカウントの登録は 0件です"
                            f"(推奨の投票の投票者と、作業の記録の氏名に、委員の記録を使います)。次を、1回実行してください: ./member.sh <ご自分の氏名> {me.get('email', '')}"))
    # 検索と文献の登録(記録された件数): 検索計画の全ての検索に記録があり、検索の件数 = 登録 + 重複 で、タイトルスクリーニングの残りがないこと
    sr = tok.call("GET", "/admin/sr-status"); sr = sr if isinstance(sr, dict) and "error" not in sr else {}
    for v in sr.values():
        print(f"  {v['title']}: 検索 {v['searched']}件(検索計画 {v['plan']}件。件数の合計 {v['hits']})→ 登録 {v['added']}件、重複 {v['duplicates']}件" + (f"、PMID でない行 {v['invalid']}件" if v.get("invalid") else "")
              + f"。スクリーニングの対象: データベース検索 {v['db']}件(うち、以前の検索から残した文献 {v['kept']}件、委員が記録した検索の文献 {v['db_other_search']}件)、委員が追加した文献 {v['non_db']}件"
              + f"。AI: 採用候補 {v['ai']['採用候補']}、判定なし {v['ai']['判定なし']}、除外 {v['ai']['除外']}"
              + (f"(うち、AI が抄録を読んだ結果: 採用候補 {v['ai_abs']['採用候補']}、除外 {v['ai_abs']['除外']}。" + (f"出版の種類の規則による除外 {v['ai_pubtype']}。" if "ai_pubtype" in v else "") + f"判定なしのうち、抄録がない文献 {v.get('no_abstract', 0)})" if "ai_abs" in v else "")
              + f"、タイトルスクリーニングの残り {v['title_left']}" + (f"、抄録の判定の残り {v['abs_left']}" if "abs_left" in v else "")
              + (f"。【確認】委員の判定も登録もないのに残っている文献: PMID {', '.join(v['kept_without_record'])}" if v.get("kept_without_record") else ""))
    ng = [v["title"] for v in sr.values() if not v.get("consistent")]; left = sum(v.get("title_left", 0) for v in sr.values())
    out.append((bool(sr) and not ng, f"検索と文献の登録: {len(sr)}項目。検索の件数の合計 {sum(v['hits'] for v in sr.values())} = 登録 {sum(v['added'] for v in sr.values())} + 重複 {sum(v['duplicates'] for v in sr.values())}"
                + (f"。件数が合わない項目: {', '.join(ng)}" if ng else "。全項目で一致")))
    # タイトルスクリーニング(AI): 残りがなければ OK。残りがあり、失敗の記録がなければ、途中(None)。続きは、次の実行で判定する
    failed = [f"{v['title']}(残り {v['title_left']}件)" for v in sr.values() if v.get("title_left") and v.get("title_status") == "失敗"]
    if failed: out.append((False, f"タイトルスクリーニング: 失敗した項目 {'、'.join(failed)}。もう一度 ./setup_portal.sh を実行すると、残りを続けます。上の「失敗」の行を、そのまま貼ってください"))
    elif left: out.append((None, f"タイトルスクリーニング: 残り {left}件(" + "、".join(f"{v['title']} {v['title_left']}件" for v in sr.values() if v.get("title_left")) + ")。文献の登録は済んでいます。もう一度 ./setup_portal.sh を実行すると、続きから判定します"))
    else: out.append((bool(sr), "タイトルスクリーニング: 残り 0件"))
    # AI の抄録の判定(統括委員長の選択 2026-12-21「下書きを付ける」): タイトルスクリーニングと同じ扱い(残りがなければ OK。残りがあり、失敗の記録がなければ、途中)
    if any("abs_left" in v for v in sr.values()):
        aleft = sum(v.get("abs_left", 0) for v in sr.values()); afail = [f"{v['title']}(残り {v['abs_left']}件)" for v in sr.values() if v.get("abs_left") and v.get("abs_status") == "失敗"]
        tot = {k: sum((v.get("ai_abs") or {}).get(k, 0) for v in sr.values()) for k in ("採用候補", "除外")}; none = sum(v["ai"]["判定なし"] for v in sr.values()); noab = sum(v.get("no_abstract", 0) for v in sr.values())
        if afail: out.append((False, f"AI の抄録の判定: 失敗した項目 {'、'.join(afail)}。もう一度 ./setup_portal.sh を実行すると、残りを続けます。上の「失敗」の行を、そのまま貼ってください"))
        elif aleft: out.append((None, f"AI の抄録の判定: 残り {aleft}件(" + "、".join(f"{v['title']} {v['abs_left']}件" for v in sr.values() if v.get("abs_left")) + ")。もう一度 ./setup_portal.sh を実行すると、続きから判定します"))
        else: out.append((True, f"AI の抄録の判定: 残り 0件。AI が抄録を読んで付けた下書き: 採用候補 {tot['採用候補']}件、除外 {tot['除外']}件。AI の結果が「判定なし」の文献 {none}件(うち、抄録がない文献 {noab}件)"))
    # 出版の種類の規則(統括委員長の選択 2026-12-22「Editorial・Comment・News」): 除外でない文献の、PubMed の出版の種類の記録が済んでいれば OK。残りがあれば、途中(None)
    if any("pubtype_left" in v for v in sr.values()):
        pleft = sum(v.get("pubtype_left", 0) for v in sr.values()); npt = sum(v.get("ai_pubtype", 0) for v in sr.values())
        if pleft: out.append((None, f"出版の種類の規則: PubMed の出版の種類の記録の前の文献 {pleft}件。もう一度 ./setup_portal.sh を実行すると、続きを行います"))
        else: out.append((True, f"出版の種類の規則(Editorial・Comment・News): 記録の前の文献 0件。この規則による除外の下書き {npt}件(項目ごとに数えた件数)"))
    # 採用候補の書類の用意(「論文」への登録と、抄録からの SR-5 の AI下書き): 残りがなければ OK。残りがあり、失敗の記録がなければ、途中(None)
    for v in sr.values():
        if v.get("prep_targets"): print(f"  {v['title']}: 書類を先に用意する文献 {v['prep_targets']}件(SR-5 の下書きあり {v.get('prep_ready', 0)}件、抄録がない文献 {v.get('prep_no_abstract', 0)}件、下書きを作れなかった文献 {v.get('prep_failed', 0)}件、残り {v.get('prep_left', 0)}件)。"
                                        f"「論文」の表 {v.get('paper_rows', 0)}行(研究特性の AI下書きがある行 {v.get('paper_rows_ai', 0)}、本文または抄録がある行 {v.get('paper_rows_text', 0)})")
    pl = sum(v.get("prep_left", 0) for v in sr.values()); pf = [f"{v['title']}(残り {v['prep_left']}件。{v.get('prep_error', '')})" for v in sr.values() if v.get("prep_left") and v.get("prep_status") == "失敗"]
    tot = lambda k: sum(v.get(k, 0) for v in sr.values())
    if pf: out.append((False, f"採用候補の書類の用意: 失敗した項目 {'、'.join(pf)}。もう一度 ./setup_portal.sh を実行すると、残りを続けます。上の「失敗」の行を、そのまま貼ってください"))
    elif pl: out.append((None, f"採用候補の書類の用意: 残り {pl}件(" + "、".join(f"{v['title']} {v['prep_left']}件" for v in sr.values() if v.get("prep_left")) + ")。もう一度 ./setup_portal.sh を実行すると、続きから用意します"))
    else:
        # 下書きを作れなかった文献があるときは、NG(文献と理由を出す)。全ての書類を先に用意する、という決定のため
        ng = [f"{v['title']} PMID {x['pmid']}({x['outcome']}。{x['error']})" for v in sr.values() for x in v.get("prep_failed_list") or []]
        out.append((bool(sr) and not tot("prep_failed"), f"採用候補の書類の用意: 対象 {tot('prep_targets')}件。SR-5 の下書きあり {tot('prep_ready')}件、抄録がない文献 {tot('prep_no_abstract')}件、下書きを作れなかった文献 {tot('prep_failed')}件、残り 0件"
                    + ("。下書きを作れなかった文献: " + "、".join(ng) + "。この行を、そのまま貼ってください" if tot("prep_failed") else "")))
        # 「論文」の表の、研究特性の欄(研究デザイン、対象者数、介入、対照、評価時点)は、論文の段落から AI が読み取った内容(論文情報)を表示する。読み取れていない行があるときは、NG(文献と理由を出す)
        # 統括委員長が PDF を付けただけの文献(スクリーニングの途中で、書類を先に用意する対象の外)は、採用になった後に、本文から読み取る。この行は、NG にしない(2026-12-12: 本番で、この 210行を「読み取りに失敗」と表示した誤りを直した)
        # PubMed に抄録がない文献(レター、コメントなど)は、読み取る本文がない。統括委員長が PDF を付けた後に、本文から読み取る(fetch.sh の「PDFを入手する論文の一覧」に載る)。この行は、NG にしない
        NOTEXT = "本文と抄録の登録 0件"; rows = [(v["title"], x) for v in sr.values() for x in v.get("paper_rows_no_info") or []]; n_scr = tot("paper_rows_pdf_only"); n_none = tot("paper_rows") - tot("paper_rows_ai") - n_scr
        wait = [f"{t} PMID {x['pmid']}" for t, x in rows if x["why"] == NOTEXT]; none = [f"{t} PMID {x['pmid']}({x['why']})" for t, x in rows if x["why"] != NOTEXT]; n_bad = n_none - len(wait)
        out.append((n_bad <= 0, f"「論文」の表の研究特性(AI が読み取った論文情報): {tot('paper_rows')}行のうち {tot('paper_rows_ai')}行にあり"
                    + (f"。スクリーニングの途中の文献 {n_scr}行(統括委員長が PDF を付けた文献)は、スクリーニングで採用になった後に、本文から読み取ります" if n_scr else "")
                    + (f"。PubMed に抄録がない文献 {len(wait)}行は、PDF を付けた後に、本文から読み取ります(./fetch.sh の「PDFを入手する論文の一覧」に載ります): " + "、".join(wait[:30]) if wait else "")
                    + (f"。読み取りに失敗した行 {n_bad}行: " + "、".join(none[:30]) + "。この行を、そのまま貼ってください" if n_bad > 0 else "")))
    # SR-8 と推奨文案の AI下書き(SR-5 の確定を待たずに作る)。下書きがない項目は、名前を出す(根拠にする記録がない項目、または、作成に失敗した項目)
    no8 = [v["title"] for v in sr.values() if v.get("sr8_drafts", 0) < v.get("outcomes", 0)]; noe = [f"{v['title']}({v.get('etd_draft') or 'なし'})" for v in sr.values() if v.get("etd_draft") != "下書き"]
    msg = (f"SR-8 と推奨文案の AI下書き: SR-8 {sum(1 for v in sr.values() if v.get('outcomes') and v.get('sr8_drafts', 0) >= v.get('outcomes', 0))}/{len(sr)}項目、推奨文案 {sum(1 for v in sr.values() if v.get('etd_draft') == '下書き')}/{len(sr)}項目"
           + (f"。SR-8 の下書きがない項目(根拠にする SR-5 がない、または失敗): {'、'.join(no8)}" if no8 else "") + (f"。推奨文案の下書きがない項目: {'、'.join(noe)}" if noe else ""))
    olde = [v["title"] for v in sr.values() if v.get("etd_draft") == "下書き" and v.get("etd_rev") != ETD_REV]   # 以前の書き方(内部の ID を含む文)の推奨文案の下書きが、残っていないか
    if olde: msg += f"。以前の書き方の下書きが残っている項目: {'、'.join(olde)}"
    out.append((None if (pl and not pf) else not any(v.get("etd_draft") == "失敗" for v in sr.values()) and bool(sr), msg))
    return out


def search_step(email):
    """確認済みの検索式の文献を、ポータルに保存し、AI の一次スクリーニング(下書き)を付ける。統括委員長は、検索も登録もしない(このコマンドの中で、プログラムが行う)。"""
    import admin_user, run_search
    bad = run_search.run_in_portal(admin_user.token(email))
    if bad: raise SystemExit("; ".join(bad))


def prepare_step(email):
    """書類(採用候補の「論文」への登録、抄録からの研究特性と SR-5 の AI下書き、SR-8 の AI下書き、推奨文案の AI下書き)を、先に用意する。委員は、用意された書類を確認・修正する。"""
    import admin_user, run_search
    bad = run_search.prepare_in_portal(admin_user.token(email))
    if bad: raise SystemExit("; ".join(bad))


def main(email=None):
    import admin_user, upload_docs, import_soron2023, import_search_reference, ai_model, mail_setup
    mail = {}   # お知らせの送信の確認の行(最後の確認に加える)
    steps = [("企画書の項目と担当", lambda: admin_user.seed(email)), ("委員の記録(企画書の名簿から作成)と、アカウントの登録", lambda: admin_user.migrate_users(email)), ("手順書", lambda: upload_docs.main(email)), ("2023年版の総論", lambda: import_soron2023.main(email)),
             ("2023年版の CQ の記述", lambda: admin_user.gl2023(os.path.join(ROOT, "data", "gl2023", "etd_2023.json"), email)),
             ("検索の参考資料", lambda: import_search_reference.main(email)), ("アウトカム CIPN", lambda: admin_user.outcomes(email)),
             ("AI のモデルの確認(AWS の一覧にあるモデルを、実際に呼んで確かめ、ポータルに記録する)", lambda: ai_model.main(email)),
             ("文献の検索と、AI の一次スクリーニング(タイトル・抄録の規則)", lambda: search_step(email)),
             ("書類の用意(採用候補の「論文」への登録、抄録からの研究特性と SR-5 の AI下書き、SR-8 の AI下書き、推奨文案の AI下書き)", lambda: prepare_step(email)),
             ("お知らせの送信(ポータルは、メールを送らない。以前の版の送信元の登録を除き、統括委員長が送る相手と文面の一覧を作る)", lambda: mail.update(res=mail_setup.main(email, show=False)))]
    failed = []
    offline = lambda e: isinstance(e, (admin_user.Offline,) + admin_user.NET_ERRORS) or (isinstance(e, urllib.error.URLError) and not isinstance(e, urllib.error.HTTPError))   # AWS に接続できない(ネットワーク)
    stop = lambda name: (print(f"\n「{name}」で止めました。{admin_user.OFFLINE}\nもう一度 ./setup_portal.sh を実行すると、残りを行います。"), 1)[1]
    for name, fn in steps:
        print(f"\n===== {name} =====")
        try: fn()
        except SystemExit as e: failed.append((name, str(e)[:400])); print("[NG]", name, e)
        except Exception as e:
            if offline(e): return stop(name)   # 接続できないときは、後の手順も同じ理由で失敗するため、ここで止める(パスワードを求めない)
            failed.append((name, f"{type(e).__name__}: {e}")); traceback.print_exc(); print("[NG]", name, e)
    print("\n===== ポータルに登録された内容 =====")
    try: tok = admin_user.token(email); res = verify(tok) + list(mail.get("res") or [])
    except Exception as e:
        if offline(e): return stop("ポータルに登録された内容")
        raise
    for ok, msg in res: print(("[途中] " if ok is None else "[確認] " if ok == "確認" else "[OK] " if ok else "[NG] ") + msg)   # [確認]: 統括委員長の操作が要る(その行に、操作を示す。もう一度実行しても、変わらない)
    bad = [m for ok, m in res if ok is False] + [f"{n}: {m}" for n, m in failed]; rest = [m for ok, m in res if ok is None]; ask = [m for ok, m in res if ok == "確認"]
    print("\n" + ("登録されていないものがあります。上の [NG] の行を確認してください。" if bad else
                  "登録は、全て済んでいます。AI の下書き(上の [途中] の行)に、残りがあります。もう一度 ./setup_portal.sh を実行してください(続きから行います)。" if rest else "全て登録されています。")
          + ("\n上の [確認] の行に示した操作を、お願いします。" if ask else ""))
    return 1 if bad or rest else 0


if __name__ == "__main__":
    from admin_user import email_arg
    if {"-h", "--help"} & set(sys.argv[1:]): sys.exit(__doc__)
    sys.exit(main(email_arg(sys.argv[1:])))
