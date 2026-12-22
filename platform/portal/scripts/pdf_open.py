"""「PDFを入手する論文の一覧」の論文のページを、ブラウザに開く(統括委員長の Mac。統括委員長の選択 2026-12-11:「保存の補助を作る」)。
保存のクリックと、大学・出版社へのログインは、統括委員長が行う(このコマンドは、ページを開くだけで、PDF を取得しない)。
  ./pdf_open.sh           次の 10件のページを開く
  ./pdf_open.sh 20        次の 20件(1回に 30件まで)
  ./pdf_open.sh --again   ページを開いた後、PDF の保存がまだの論文を、もう一度開く
  ./pdf_open.sh --list    開く順番と、開くページのアドレスを表示する(ブラウザは開かない)
  ./pdf_open.sh --pmc     PubMed Central のページがある論文のページだけを開く(統括委員長の選択 2026-12-22「コマンドを作る」)。1回に 30件まで。
                          ページを開いた記録がある論文も開く(ページを開く前の論文が先。次に、開いた日時が古い順)。--list と一緒に使える
開くページ: PubMed Central に全文がある論文は、PubMed Central のページ。そのほかは、DOI のページ(出版社)。DOI がない論文は、PubMed のページ。
保存した PDF は、保存したときの名前のまま、共有ドライブのフォルダ「論文PDF」に置く。./fetch.sh が、PDF の中の DOI・タイトルで一覧と照合して、ポータルに付ける。
次に開く論文は、一覧の順。フォルダに保存済みの PDF の論文と、ページを開いた論文(記録: ~/.jascc_gl_pdf_opened.json)は、飛ばす。"""
import json, os, sys, time, webbrowser
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sync_pdfs

BATCH = 10; BATCH_MAX = 30   # 1回に開くページの数(既定と上限)


def page_url(r):
    """この論文の、開くページのアドレス"""
    if r.get("pmcid"): return f"https://pmc.ncbi.nlm.nih.gov/articles/{r['pmcid']}/"
    if r.get("doi"): return f"https://doi.org/{r['doi']}"
    return f"https://pubmed.ncbi.nlm.nih.gov/{r['pmid']}/"


def saved_in(folder, need):
    """フォルダに保存済みの PDF の論文(PMID の集合)。ファイル名が PMID の PDF と、PDF の中の DOI・タイトルで照合できる PDF。"""
    out = set()
    for f in (sorted(os.listdir(folder)) if os.path.isdir(folder) else []):
        path = os.path.join(folder, f)
        if not f.lower().endswith(".pdf") or not os.path.isfile(path): continue
        pm = sync_pdfs.file_pmid(f)
        if not pm:
            data = open(path, "rb").read(); pm = sync_pdfs.match_pdf(data, need)[0] if sync_pdfs.is_pdf(data) else ""
        if pm in need: out.add(pm)
    return out


def run(tok, folder, n=None, again=False, only_list=False, opener=webbrowser.open_new_tab, state=None, out=print, sleep=time.sleep, pmc=False):
    """一覧の論文のページを、n件、ブラウザに開く(n の既定: 10件。pmc のときは 30件)。pmc: PubMed Central のページがある論文だけ。
    戻り値: {"opened": 開いた PMID の一覧, "saved": フォルダに保存済みの件数, "left": 残りの件数}"""
    state = state or os.path.join(os.path.expanduser("~"), ".jascc_gl_pdf_opened.json")
    d = tok.call("GET", "/admin/pdf-targets")
    if not isinstance(d, dict) or "targets" not in d:
        out(f"一覧の取得に失敗しました: {(d or {}).get('error', '') if isinstance(d, dict) else d}。もう一度 ./pdf_open.sh を実行してください。"); return None
    need = {r["pmid"]: r for r in d["targets"]}; saved = saved_in(folder, need)
    seen = json.load(open(state, encoding="utf-8")) if os.path.exists(state) else {}
    seen = {pm: at for pm, at in seen.items() if pm in need}   # PDF の登録済みの論文は、記録から除く
    rest = [r for pm, r in need.items() if pm not in saved]; todo = [r for r in rest if (r["pmid"] in seen) == again]
    if pmc:   # PubMed Central のページがある論文だけ。ページを開く前の論文が先。次に、開いた日時が古い順(同じ日時は、記録の順)
        order = {pm: k for k, pm in enumerate(seen)}; pool = [r for r in rest if r.get("pmcid")]
        todo = [r for r in pool if r["pmid"] not in seen] + sorted((r for r in pool if r["pmid"] in seen), key=lambda r: (seen[r["pmid"]], order[r["pmid"]]))
    n = max(1, min(int(n if n is not None else (BATCH_MAX if pmc else BATCH)), BATCH_MAX)); pick = todo[:n]
    out(f"PDF を入手する論文: {len(need)}件。フォルダに保存済み(./fetch.sh の前): {len(saved)}件。ページを開いた後、保存がまだの論文: {sum(1 for r in rest if r['pmid'] in seen)}件。ページを開く前の論文: {sum(1 for r in rest if r['pmid'] not in seen)}件")
    auto = lambda r: (r.get("auto") or {}).get("status", "")   # 自動取得の結果(fetch.sh の記録)
    if pmc:
        n_not = sum(1 for r in pool if auto(r) == "自動取得の対象外"); n_fail = sum(1 for r in pool if auto(r) == "取得に失敗")
        out(f"PubMed Central のページがある論文(保存がまだ): {len(pool)}件(オープンアクセスの対象外 {n_not}件、自動取得に失敗 {n_fail}件、自動取得を試す前 {len(pool) - n_not - n_fail}件)")
    if not pick:
        out("PubMed Central のページがある論文のうち、保存がまだの論文は 0件です。" if pmc else "保存がまだの論文は 0件です。" if again else "ページを開く前の論文は 0件です。保存がまだの論文を、もう一度開くには: ./pdf_open.sh --again")
        return {"opened": [], "saved": len(saved), "left": len(rest)}
    out(("開く論文(PubMed Central のページ)" if pmc else "もう一度開く論文" if again else "開く論文") + f": {len(pick)}件" + ("(表示だけ)" if only_list else ""))
    for k, r in enumerate(pick, 1):
        url = page_url(r); out(f"  {k}. PMID {r['pmid']} {str(r.get('authors', ''))[:30]} {r.get('year', '')} {str(r.get('journal', ''))[:30]} — {str(r.get('title', ''))[:70]}" + ("(自動取得に失敗の論文)" if pmc and auto(r) == "取得に失敗" else "") + f"\n     {url}")
        if only_list: continue
        opener(url); seen.pop(r["pmid"], None); seen[r["pmid"]] = time.strftime("%Y-%m-%dT%H:%M:%S"); sleep(0.7)   # 開いた論文を、記録の最後に置く
    if not only_list:
        with open(state, "w", encoding="utf-8") as fh: json.dump(seen, fh, ensure_ascii=False)
        out(f"各ページで PDF を保存し、フォルダ「{folder}」に置いてください(ファイル名は、保存したときの名前のままでよい)。")
        if pmc: out((f"残りの {len(todo) - len(pick)}件を開く: ./pdf_open.sh --pmc    " if len(todo) > len(pick) else "") + "保存した PDF をポータルに付ける: ./fetch.sh")
        else: out("次の 10件を開く: ./pdf_open.sh    保存した PDF をポータルに付ける: ./fetch.sh")
    return {"opened": [r["pmid"] for r in pick], "saved": len(saved), "left": len(rest)}


def main(argv, session=None, opener=webbrowser.open_new_tab, home=None):
    import sync_drive
    again = "--again" in argv; only_list = "--list" in argv; pmc = "--pmc" in argv; rest = [a for a in argv if a not in ("--again", "--list", "--pmc")]
    nums = [a for a in rest if a.isdigit()]; rest = [a for a in rest if not a.isdigit()]
    email, drive, _ = sync_drive.settings(rest, home)
    if session is None:
        from admin_user import Session
        session = Session
    try: return run(session(email), sync_drive.Layout(drive).top(sync_pdfs.FOLDER), n=int(nums[0]) if nums else None, again=again, only_list=only_list, pmc=pmc, opener=opener,
                    state=os.path.join(home or os.path.expanduser("~"), ".jascc_gl_pdf_opened.json"))
    except Exception as e:
        if type(e).__name__ == "Offline": raise SystemExit(f"\n途中で止めました。{e}") from None   # ネットワークに接続できない。長いエラーの表示を出さない
        raise


if __name__ == "__main__":
    if {"-h", "--help"} & set(sys.argv[1:]): sys.exit(__doc__)
    main(sys.argv[1:])
