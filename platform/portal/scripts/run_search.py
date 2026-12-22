"""検索計画(platform/data/search_plan.json)の検索を PubMed で実行し、結果(件数と、PMID・タイトル・著者の一覧)を保存する(Mac で実行。AWS は不要)。
  python3 platform/portal/scripts/run_search.py                      件数だけを調べる(全検索。未確認の式も、件数は調べる)
  python3 platform/portal/scripts/run_search.py --fetch              確認済みの検索の文献を取得して保存する
  python3 platform/portal/scripts/run_search.py --fetch --only P1-M1,T1-M1      指定した検索だけ(未確認の式は、--only で指定したときだけ取得する)
  python3 platform/portal/scripts/run_search.py --import <メールアドレス> --searcher <検索者の氏名> --dir <保存先>
                                                                      保存した結果を、ポータルの「検索の記録」と「スクリーニング」に登録する
  python3 platform/portal/scripts/run_search.py --run <メールアドレス>      ポータル(AWS)の側で、検索計画の検索を実行し、スクリーニングの対象を登録する(確認済みの式だけ)
検索の記録の「検索者」は、プログラムと記す。登録した文献に、AI の一次スクリーニング(タイトル・抄録の規則。portal/api/title_filter.json)の結果を、下書きとして付ける。--run は、setup_portal.sh が呼ぶ。
保存先(既定): リポジトリの search_results/<実行日>/(git には入らない)。--out <フォルダ> で変える。
保存するもの: 検索ごとの <id>_<フォルダ名>.json(検索式、検索日時、件数、PubMed が解釈した式、文献)と .csv(No・PMID・タイトル・著者・誌名・年・DOI)、検索の記録.csv(一覧)。
件数(PubMed の検索結果の件数)と、取得した文献の数が一致しない検索は、その旨を表示し、ポータルに登録しない。"""
import csv, datetime, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(HERE, "..", "api")); sys.path.insert(0, HERE)
import pubmed  # noqa: E402

PLAN = os.path.join(ROOT, "data", "search_plan.json")
MAX_IMPORT = 8000   # ポータルの 1つの CQ の対象の上限


def d2s(d): return d.strftime("%Y/%m/%d")
def s2d(s): return datetime.datetime.strptime(s, "%Y/%m/%d").date()
def term(q, a, b): return f'({q}) AND ("{d2s(a)}"[dp] : "{d2s(b)}"[dp])'


def all_pmids(q, a, b, limit=None):
    """期間 a〜b の検索結果の PMID を全て取る。件数が上限を超える期間は、2つに分けて取り、合わせる(PubMed は 1回の検索で約 1 万件までしか返さないため)。
    戻り値: (PMID の一覧, その期間の件数)"""
    limit = limit or pubmed.ESEARCH_MAX
    n = pubmed.esearch(term(q, a, b))["count"]
    if n == 0: return [], 0
    if n <= limit or a >= b: return pubmed.esearch(term(q, a, b), retmax=limit)["ids"], n
    mid = a + (b - a) // 2
    left, _ = all_pmids(q, a, mid, limit); right, _ = all_pmids(q, mid + datetime.timedelta(days=1), b, limit)
    return list(dict.fromkeys(left + right)), n


def count_all(plan):
    print("ID    | CQ | 件数 | 式の確認 | 検索期間 | 式の種類")
    rows = []
    for s in plan:
        r = pubmed.esearch(s["full_query"]); rows.append((s, r))
        print(f"{s['id']:5} | {s['cq']} {s['cq_name']} | {r['count']} | {'案' if s.get('proposal') else '確認済み' if s['confirmed'] else '確認前'} | {s['start']}〜{s['end']} | {s['formula_kind']}")
        for n in s["notes"]: print(f"        注意: {n}")
        if r["count"] > MAX_IMPORT: print(f"        注意: 件数が {MAX_IMPORT}件を超える。ポータルに登録できない。式を統括委員会で確認する")
    return rows


def fetch_all(plan, out, only=None, limit=None):
    os.makedirs(out, exist_ok=True); summary = []
    for s in plan:
        if only is not None and s["id"] not in only: continue
        if only is None and (not s["confirmed"] or s.get("proposal")):
            print(f"{s['id']} {s['cq_name']}: 式が確認前のため、取得しない({'; '.join(s['notes'])})"); continue
        at = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        first = pubmed.esearch(s["full_query"]); ids, n = all_pmids(s["query"], s2d(s["start"]), s2d(s["end"]), limit)
        meta = pubmed.fetch(ids) if ids else {}
        recs = [{"pmid": pm, **(meta.get(pm) or {"title": "", "authors": "", "authors_all": "", "journal": "", "year": "", "doi": "", "abstract": ""})} for pm in sorted(ids, key=int)]
        missing = [pm for pm in ids if pm not in meta]; ok = len(ids) == first["count"] == n
        base = os.path.join(out, f"{s['id']}_{s['dir']}")
        json.dump({"plan": s, "searched_at": at, "count": first["count"], "translation": first["translation"], "fetched": len(ids), "match": ok, "no_metadata": missing, "records": recs},
                  open(base + ".json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        with open(base + ".csv", "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh); w.writerow(["No", "PMID", "タイトル", "著者", "誌名", "年", "DOI"])
            for i, r in enumerate(recs, 1): w.writerow([i, r["pmid"], r["title"], r["authors_all"] or r["authors"], r["journal"], r["year"], r["doi"]])
        summary.append([s["id"], s["cq"], s["cq_name"], at, "PubMed", f"{s['start']}〜{s['end']}", s["full_query"], first["count"], len(ids), "一致" if ok else "不一致", len(missing), "確認済み" if s["confirmed"] else "確認前", first["translation"]])
        print(f"{s['id']} {s['cq_name']}: 件数 {first['count']}、取得した文献 {len(ids)}({'一致' if ok else '不一致。登録しない'})" + (f"、書誌を取得できなかった PMID {len(missing)}件" if missing else ""))
    with open(os.path.join(out, "検索の記録.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh); w.writerow(["ID", "CQ", "名称", "検索日時", "データベース", "検索期間", "検索式", "件数", "取得した文献", "件数と文献の数", "書誌を取得できなかった PMID", "式の確認", "PubMed が解釈した式"]); w.writerows(summary)
    print("保存先:", out); return summary


def import_all(tok, folder, searcher, batch=200):
    """保存した結果(<id>_*.json)を、ポータルに登録する。検索を実行し直さない(保存した件数と文献を、そのまま登録する)。"""
    done = []
    for f in sorted(x for x in os.listdir(folder) if x.endswith(".json")):
        d = json.load(open(os.path.join(folder, f), encoding="utf-8")); s = d["plan"]; cq = s["cq"]
        if not d["match"]: print(f"{s['id']}: 件数と文献の数が一致しないため、登録しない"); continue
        if d["count"] > MAX_IMPORT: print(f"{s['id']}: {d['count']}件。上限 {MAX_IMPORT}件を超えるため、登録しない"); continue
        if any(x.get("query") == s["full_query"] and x.get("date") == d["searched_at"][:10] for x in tok.call("GET", f"/search/{cq}")):
            print(f"{s['id']}: 同じ検索日・検索式の記録が登録済みのため、飛ばす"); continue
        note = f"{s['id']}。{s['formula_kind']}。式の出典: {s['formula_source']}。開始日の根拠: {s['start_basis']}。検索日時 {d['searched_at']}" + ("" if s["confirmed"] else "。式は確認前")
        r = tok.call("POST", f"/search/{cq}", {"database": "PubMed", "date": d["searched_at"][:10], "searcher": searcher, "period": f"{s['start']}〜{s['end']}", "query": s["full_query"], "hits": d["count"], "note": note})
        if "error" in r: print(f"{s['id']}: {r['error']}"); continue
        added = dup = 0
        for i in range(0, len(d["records"]), batch):
            x = tok.call("POST", f"/screening/{cq}/candidates", {"source": "検索(PubMed)", "search_id": r["id"], "items": d["records"][i:i + batch]})
            if "error" in x: print(f"{s['id']}: {x['error']}"); break
            added += x["added"]; dup += x["duplicates"]
        print(f"{s['id']} {s['cq_name']}: 検索の記録 {d['count']}件。新たに登録 {added}件、登録済みのため除いた重複 {dup}件、差 {d['count'] - added - dup}")
        done.append((s["id"], d["count"], added, dup))
    return done


def run_in_portal(tok, wait=1200, sleep=None, ai_wait=None, workers=4):
    """ポータル(AWS)の側で、検索計画の検索(確認済みの式で、記録のないもの)を実行し、文献を登録する。続けて、AI の一次スクリーニング(タイトル・抄録の規則)を、現在の規則で付け直す。
    setup_portal.sh から呼ぶ(人は、検索も登録もしない)。戻り値: 失敗の一覧"""
    import time
    sleep = sleep or time.sleep; started = []; bad = []
    plan = json.load(open(PLAN, encoding="utf-8")); ver = plan.get("sr_version", "")
    if ver:   # SR の版が変わったときだけ、プログラムが登録した検索の記録(検索計画の現在の式・以前の式の記録)と、データベース検索の文献を除く(委員の判定がある文献は残す)
        r = tok.call("POST", "/admin/redo-sr", {"version": ver, "old_queries": [x["query"] for x in plan.get("searches", []) + plan.get("replaced", [])]})
        if not isinstance(r, dict) or "error" in r: return [f"SR のやり直し: {r}"]
        print(f"  SR の版 {ver}: " + (f"プログラムが登録した検索の記録 {r['searches']}件と、データベース検索の文献 {r['removed']}件を除きました(委員の判定または登録がある文献 {r['kept']}件と、委員が記録した検索 {r.get('member_searches', 0)}件は残しました)" if r.get("reset") else "やり直し済み(除くものはありません)"))
    for c in tok.call("GET", "/cq"):
        r = tok.call("POST", f"/search/{c['id']}/run", {})
        if isinstance(r, dict) and r.get("status"): started.append(c)
    t = 0
    while started and t < wait:   # 検索は、ポータルの側で順に進む。終わるまで待つ
        left = [c for c in started if (tok.call("GET", f"/search/{c['id']}/run") or {}).get("status") == "実行中"]
        if not left: break
        print(f"  検索を実行中: 残り {len(left)}件の CQ・FRQ"); sleep(10); t += 10
    for c in started:
        r = tok.call("GET", f"/search/{c['id']}/run") or {}
        if r.get("status") != "完了": bad.append(f"{c['title']}: {r.get('status', '')} {r.get('error', '')}".strip())
        for x in r.get("results") or []: print(f"  {c['title']}: 検索 {x.get('hits')}件 → 登録 {x.get('added')}件、重複 {x.get('duplicates')}件" + (f"。{x['error']}" if x.get("error") else ""))
    ai = tok.call("POST", "/admin/ai-screen", {})   # 論理式の印を付け直す。タイトルスクリーニング(AI)がまだの文献の数(title_pending)が返る
    if not isinstance(ai, dict) or "error" in ai: bad.append(f"AI の一次スクリーニング: {ai}"); return bad
    pend = [(cq, v["title"], int(v.get("title_pending") or 0)) for cq, v in ai.items() if v.get("title_pending")]
    if pend:   # タイトルスクリーニング(AI)は、このスクリプトが、項目ごとに、1回分ずつ、残りがなくなるまで呼ぶ(ポータルの関数が自分自身を呼んで続ける作りは、AWS Lambda の再帰の検出で止められる)
        print(f"  AI のタイトルスクリーニング: {len(pend)}項目、{sum(p[2] for p in pend)}件を判定します(同時に {min(workers, len(pend))}項目ずつ)")
        def work(item):
            cq, title, n0 = item
            for _ in range(n0 // 40 + 10):   # 回数の上限(1回で 40件以上進む。混雑のときの繰り返しの分を足す)
                try: r = tok.call("POST", "/admin/title-screen", {"cq": cq})
                except Exception as ex:
                    if type(ex).__name__ == "Offline": raise   # AWS に接続できない(ネットワーク): 項目の失敗として数えず、全体を止める(admin_user.Offline)
                    return f"AI のタイトルスクリーニング {title}: 失敗 {type(ex).__name__}: {ex}"[:400]
                if not isinstance(r, dict) or not r.get("status"): return f"AI のタイトルスクリーニング {title}: 失敗 {r}"[:400]
                print(f"  タイトルスクリーニング {title}: 残り {r.get('left', 0)}件(この回 {r.get('sec', 0)}秒、同時 {r.get('parallel', 1)}回)" + (f"。混雑のため、間を置いて続けます({r.get('error')})" if r["status"] == "途中" and r.get("error") else ""))
                if r["status"] == "完了": return None
                if r["status"] == "失敗": return f"AI のタイトルスクリーニング {title}: 失敗 {r.get('error', '')}(残り {r.get('left', 0)}件)"
                if r.get("error"): sleep(20)
            return f"AI のタイトルスクリーニング {title}: 回数の上限まで繰り返しましたが、残りがあります"
        import concurrent.futures as cf
        with cf.ThreadPoolExecutor(max(1, min(workers, len(pend)))) as pool: bad += [x for x in pool.map(work, pend) if x]
    bad += pubtype_step(tok, sleep)
    bad += abstract_step(tok, sleep, workers)
    st = tok.call("GET", "/admin/ai-screen") or {}
    for cq, n in ai.items():
        v = st.get(cq) or n
        print(f"  AI の一次スクリーニング {n['title']}: 採用候補 {v['採用候補']}件、判定なし {v['判定なし']}件、除外 {v['除外']}件" + (f"(タイトルスクリーニングの残り {v.get('left')}件)" if v.get("left") else "") + (f"(抄録の判定の残り {v.get('abs_left')}件)" if v.get("abs_left") else ""))
    if not ai: print("  AI の一次スクリーニング: 対象の文献がありません")
    return bad


def pubtype_step(tok, sleep, out=print):
    """出版の種類の規則(統括委員長の選択 2026-12-22「Editorial・Comment・News」): AI の結果が除外でない文献の、PubMed の出版の種類を取得して記録する。
    出版の種類が Editorial・Comment・News の文献は、除外の下書きになる(ポータルの照合。AI のモデルを呼ばない)。このスクリプトが、残りがなくなるまで呼ぶ。
    この回に除外の下書きになった文献を、1件ずつ表示する(次の回からは、記録済みのため、表示しない)。戻り値: 失敗の一覧。"""
    total = 0; rows = []; fails = 0; none = 0
    for _ in range(80):
        try: r = tok.call("POST", "/admin/pubtypes", {})
        except Exception as ex:
            if type(ex).__name__ == "Offline": raise   # AWS に接続できない(ネットワーク): 全体を止める(admin_user.Offline)
            return [f"出版の種類の取得: 失敗 {type(ex).__name__}: {ex}"[:400]]
        if not isinstance(r, dict) or "fetched" not in r:
            fails += 1
            if fails >= 3 or not str((r or {}).get("error", "") if isinstance(r, dict) else "").startswith("502"): return [f"出版の種類の取得: 失敗 {r}"[:400]]   # 502: PubMed から取得できなかった(間を置いて、もう一度)
            sleep(10); continue
        total += int(r["fetched"]); rows += r.get("excluded") or []; none += int(r.get("no_type") or 0)
        if r["fetched"]: out(f"  出版の種類(PubMed): {total}件を記録(残り {r.get('left', 0)}件)")
        if not r.get("left"): break
    else: return ["出版の種類の取得: 回数の上限まで繰り返しましたが、残りがあります"]
    if none: out(f"  [確認] PubMed の書誌に、出版の種類の記録が 0件の文献: {none}件(この回に記録した {total}件のうち。この文献は、出版の種類の規則の対象の外です)")
    if total:
        by = {}
        for x in rows: by.setdefault(x["pmid"], []).append(x)
        out(f"  出版の種類の規則(Editorial・Comment・News): この回に出版の種類を記録した文献 {total}件のうち、除外の下書きになった文献 {len(by)}件(項目ごとに数えると {len(rows)}件)。担当の委員は、「スクリーニング・流れ図」の「AI 除外」で、採用または保留を選べます。")
        for pm, xs in sorted(by.items(), key=lambda kv: int(kv[0])):
            x = xs[0]; au = "、".join(str(x.get("authors", "")).replace(", et al", "").split(", ")[:2])
            out(f"    PMID {pm}({au} {x.get('year', '')} {x.get('journal', '')})「{x.get('title', '')}」 項目: {'、'.join(y.get('cq_title', '') for y in xs)}。{x.get('basis', '')}(全ての種類: {'、'.join(x.get('types') or [])})。抄録: {'あり' if x.get('has_abstract') else 'なし'}。これまでの AI の結果: {'、'.join(dict.fromkeys(y.get('before', '') or '記録の前' for y in xs))}")
    return []


def abstract_step(tok, sleep, workers=4):
    """AI の抄録の判定(統括委員長の選択 2026-12-21「下書きを付ける」): タイトルスクリーニングを通り、論理式に当たらない文献(これまで「判定なし」)に、AI が抄録を読んで、採用候補・除外の下書きを付ける。
    このスクリプトが、項目ごとに、1回分ずつ、残りがなくなるまで呼ぶ(タイトルスクリーニングと同じ作り)。以前の版のポータル(抄録の判定の残りを返さない)では、何もしない。戻り値: 失敗の一覧。"""
    st = tok.call("GET", "/admin/ai-screen") or {}
    pend = [(cq, v.get("title", cq), int(v.get("abs_left") or 0)) for cq, v in (st.items() if isinstance(st, dict) else []) if isinstance(v, dict) and v.get("abs_left")]
    if not pend: return []
    print(f"  AI の抄録の判定: {len(pend)}項目、{sum(p[2] for p in pend)}件を判定します(同時に {min(workers, len(pend))}項目ずつ)")
    def work(item):
        cq, title, n0 = item
        for _ in range(n0 // 8 * 2 + 10):   # 回数の上限(1回で 8件以上進む。検めを通らない結果の判定し直しと、混雑のときの繰り返しの分を足す)
            try: r = tok.call("POST", "/admin/abstract-screen", {"cq": cq})
            except Exception as ex:
                if type(ex).__name__ == "Offline": raise   # AWS に接続できない(ネットワーク): 項目の失敗として数えず、全体を止める(admin_user.Offline)
                return f"AI の抄録の判定 {title}: 失敗 {type(ex).__name__}: {ex}"[:400]
            if not isinstance(r, dict) or not r.get("status"): return f"AI の抄録の判定 {title}: 失敗 {r}"[:400]
            print(f"  抄録の判定 {title}: 残り {r.get('left', 0)}件(この回 {r.get('sec', 0)}秒、同時 {r.get('parallel', 1)}回)" + (f"。混雑のため、間を置いて続けます({r.get('error')})" if r["status"] == "途中" and r.get("error") else ""))
            if r["status"] == "完了": return None
            if r["status"] == "失敗": return f"AI の抄録の判定 {title}: 失敗 {r.get('error', '')}(残り {r.get('left', 0)}件)"
            if r.get("error"): sleep(20)
        return f"AI の抄録の判定 {title}: 回数の上限まで繰り返しましたが、残りがあります"
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(max(1, min(workers, len(pend)))) as pool: return [x for x in pool.map(work, pend) if x]


def prepare_in_portal(tok, sleep=None, workers=4):
    """書類を、先に用意する(統括委員長の指示 2026-12-02: 採用候補を含め、Minds の書類を先に用意し、委員が確認・修正する。2026-12-03: SR-5 の確定を待たずに、推奨文案まで下書きする)。
    項目ごとに、採用候補の文献を「論文」に入れ、抄録から、研究特性と SR-5 の AI下書きを作る。続けて、SR-8 の AI下書き、推奨文案の AI下書きを作る。
    このスクリプトが、項目ごとに、1回分ずつ、残りがなくなるまで呼ぶ(SR-5 の下書きは、1回で 4件まで)。
    途中で止めても、次の実行で、残りを続ける。戻り値: 失敗の一覧"""
    import time
    sleep = sleep or time.sleep
    sr = tok.call("GET", "/admin/sr-status")
    if not isinstance(sr, dict) or "error" in sr: return [f"採用候補の書類の用意: {sr}"]
    pend = [(cq, v["title"], int(v.get("prep_left") or 0)) for cq, v in sr.items() if v.get("prep_left")]
    if not pend: print("  書類の用意(SR-5・SR-8・推奨文案の AI下書き): 残りはありません"); return []
    print(f"  書類の用意(SR-5・SR-8・推奨文案の AI下書き): {len(pend)}項目、残り {sum(p[2] for p in pend)}件(同時に {min(workers, len(pend))}項目ずつ。SR-5 の下書きの後に、SR-8、推奨文案の順に作ります。途中で止めても、次の実行で続けます)")
    why = lambda e: ("AI の応答が、決められた形式でない。" if "JSONDecodeError" in str(e) else "") + str(e)
    def work(item):
        cq, title, n0 = item; waits = 0; left = n0 + 20   # 回数の上限(1回で 1件以上進む。SR-8・推奨文案の分と、混雑のときの繰り返しの分を足す)
        while left > 0:
            try: r = tok.call("POST", "/admin/prepare", {"cq": cq})
            except Exception as ex:
                if type(ex).__name__ == "Offline": raise   # AWS に接続できない(ネットワーク): 項目の失敗として数えず、全体を止める(admin_user.Offline)
                return f"採用候補の書類の用意 {title}: 失敗 {type(ex).__name__}: {ex}"[:400]
            if not isinstance(r, dict) or not r.get("status"): return f"採用候補の書類の用意 {title}: 失敗 {r}"[:400]
            if r.get("wait"):   # 委員の操作の後の、自動の用意が、この項目で進行中。終わるのを待つ(回数に数えない。最大 30分)
                waits += 1
                if waits == 1: print(f"  書類の用意 {title}: ポータルが、委員の操作の後の用意を進めています。終わった後に、続けます")
                if waits > 120: return f"採用候補の書類の用意 {title}: ポータルの側の用意が 30分たっても終わりません。もう一度 ./setup_portal.sh を実行してください"
                sleep(15); continue
            left -= 1
            print(f"  書類の用意 {title}: {(r['phase'] + ' の下書き') if r.get('phase') else '残りがないことを確認'}。残り {r.get('left', 0)}件(この回 {r.get('sec', 0)}秒)" + ((f"。混雑のため、間を置いて続けます({r.get('error')})" if r.get("transient", True) else f"。下書きを作れなかった文献があります({why(r.get('error'))})") if r["status"] == "途中" and r.get("error") else ""))
            if r["status"] == "完了": return None
            if r["status"] == "失敗": return f"採用候補の書類の用意 {title}: 失敗 {r.get('error', '')}(残り {r.get('left', 0)}件)"
            if r.get("error") and r.get("transient", True): sleep(20)
        return f"採用候補の書類の用意 {title}: 回数の上限まで繰り返しましたが、残りがあります"
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(max(1, min(workers, len(pend)))) as pool: return [x for x in pool.map(work, pend) if x]


def main(argv):
    plan = json.load(open(PLAN, encoding="utf-8"))["searches"]
    arg = lambda k: argv[argv.index(k) + 1] if k in argv else None
    if "--import" in argv:
        from admin_user import token
        if not arg("--searcher") or not arg("--dir"): sys.exit("--searcher <検索者の氏名> と --dir <保存先> が必要です")
        from admin_user import email_arg
        return import_all(token(email_arg([arg("--import") or ""])), arg("--dir"), arg("--searcher"))
    if "--run" in argv:   # ポータル(AWS)の側で、検索計画の検索(確認済みの式で、記録のないもの)を実行し、スクリーニングの対象を登録する。画面からは実行しない
        from admin_user import token, email_arg
        return run_in_portal(token(email_arg([arg("--run") or ""])))
    if "--fetch" in argv:
        out = arg("--out") or os.path.join(os.path.dirname(ROOT), "search_results", datetime.date.today().isoformat())
        return fetch_all(plan, out, set(arg("--only").split(",")) if arg("--only") else None)
    return count_all(plan)


if __name__ == "__main__":
    main(sys.argv[1:])
