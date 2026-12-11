"""論文 PDF の用意(統括委員長の指示 2026-12-10:「不足してる論文はDLしてきてUPするからタイトルスクリーニング後に残る論文で自動でPDFとってこれない論文はリストして教えてください」)。
fetch.sh が、文書の転送の後に呼ぶ。単独でも実行できる(python3 platform/portal/scripts/sync_pdfs.py)。
  1. 共有ドライブのフォルダ「論文PDF」に置かれた PDF(ファイル名 PMID.pdf)を、ポータルの文献に付ける。付けた PDF は、「登録済み」のフォルダに移す
  2. PubMed Central のオープンアクセスの論文の PDF を、自動で取得して、ポータルの文献に付ける(1回に PDF_MAX 件まで。続きは、次の回)
  3. 「PDFを入手する論文の一覧.xlsx」を、同じフォルダに置く(自動で取得できない論文。統括委員長が、PDF をダウンロードして、このフォルダに置く)
対象: タイトルスクリーニングの後に残る文献(AI の除外でも、委員の結果の除外でもない文献)と、「論文」に登録した文献。同じ文献が 2つの項目にあるときは、1件。
PDF を付けても、「論文」への登録の状態は変わらない(スクリーニングの途中の文献は、時期③の対象に数えない)。
自動で取得するのは、オープンアクセスの論文だけ(PMC のオープンアクセスの窓口が、PDF の場所を返す論文。窓口の応答を読めないときは、Europe PMC の記録が、オープンアクセスと示す論文)。
外部への問い合わせには、PMC の番号だけを送る(メールアドレス、氏名、項目の名称は、送らない)。"""
import io, json, os, re, shutil, sys, tarfile, time, urllib.error, urllib.request
import xml.etree.ElementTree as ET
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

FOLDER = "論文PDF"; DONE = "登録済み"; LIST_NAME = "PDFを入手する論文の一覧.xlsx"
PDF_MAX = 100   # 1回の実行で、自動で取得する PDF の数の上限(続きは、次の実行)
NET_STOP = 3    # ネットワークへの接続に、続けてこの回数、失敗したら、自動取得を止める(次の実行で続ける)
FAIL_STOP = 10  # 取得に、続けてこの件数、失敗したら、自動取得を止める(取得元の側の変更・停止。理由を出力する)
OA = "https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi?id={}"                       # PMC のオープンアクセスの窓口(論文ごとに、PDF の場所を返す)
EPMC_REC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=PMCID:{}&resultType=core&format=json&pageSize=1"   # Europe PMC の記録(その論文が、オープンアクセスかどうか)
EPMC = "https://europepmc.org/backend/ptpmcrender.fcgi?accid={}&blobtype=pdf"        # Europe PMC(PMC のオープンアクセスの論文を、同じ番号で公開している)
UA = {"User-Agent": "jascc-gl-portal/1.0"}
NOT_OA = "オープンアクセスの対象外(PubMed Central のページから、手作業で保存できる)"
TRY_MAX = 3     # 同じ論文の自動取得を試す回数の上限(この回数、失敗した論文は、次の回から自動では試さない。一覧に、理由と一緒に載る)
CHECK_VER = 2   # 自動取得の判定の版。「対象外」の記録は、この版で確かめた論文だけ、次の回から除く(以前の版の記録は、もう一度確かめる。以前の版は、窓口が HTML のページを返したときも「対象外」と記録した)


class Net(Exception):
    """ネットワークに接続できない(名前の解決、接続、時間切れ)。論文ごとの結果には、記録しない(次の実行で、もう一度試す)。"""


def http_get(url, timeout=60):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()


def is_pdf(data):
    return isinstance(data, (bytes, bytearray)) and bytes(data[:5]) == b"%PDF-" and len(data) > 500


def pdf_in_tgz(data):
    """圧縮ファイル(tgz)の中の、最も大きい PDF。ファイルは、ディスクに展開しない(メモリの中で読む)。"""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        ms = [m for m in tf.getmembers() if m.isfile() and m.name.lower().endswith(".pdf")]
        return tf.extractfile(max(ms, key=lambda m: m.size)).read() if ms else None


def fetch_url(get, url, **kw):
    """取得する。接続の失敗は Net。サーバーが返した誤り(HTTP 404 など)は、番号を付けた ValueError。"""
    try: return get(url, **kw)
    except urllib.error.HTTPError as e: raise ValueError(f"HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:   # 理由の表示には、誤りの種類の名前を使う(例: URLError gaierror = 名前の解決に失敗、URLError SSLCertVerificationError = 証明書の確認に失敗)
        raise Net(type(e).__name__ + (" " + type(e.reason).__name__ if isinstance(getattr(e, "reason", None), Exception) else "")) from None


def head(body):
    """応答の先頭(理由の表示用。空白をまとめて、60字まで)"""
    return re.sub(r"\s+", " ", bytes(body[:300]).decode("utf-8", "replace")).strip()[:60]


def err_name(e):
    return str(e) if isinstance(e, ValueError) and str(e).startswith("HTTP ") else type(e).__name__


def pmc_pdf(pmcid, get=http_get, sleep=time.sleep):
    """PubMed Central のオープンアクセスの論文の PDF を取得する。戻り値: (PDF のバイト列 または None, 取得元 または 取得に失敗した理由)。ネットワークに接続できないときは、Net。
    1. PMC のオープンアクセスの窓口に問い合わせる。窓口が「対象外」と答えた論文は、取得しない
    2. 窓口が返した場所から、PDF(または PDF を含む圧縮ファイル)を取得する
    3. 2 で PDF を得られなかったときは、Europe PMC から取得する
    4. 窓口の応答を読めなかったとき(窓口の側の変更・停止)は、Europe PMC の記録で、オープンアクセスの論文と確かめてから、Europe PMC から取得する"""
    oa = False; why = ""; root = None
    try: sleep(0.4); body = fetch_url(get, OA.format(pmcid)); root = ET.fromstring(body)
    except ET.ParseError: why = f"PMC の窓口の応答が、想定の形式(XML の OA)以外({head(body)})"
    except ValueError as e: why = f"PMC の窓口の応答 {e}"
    if root is not None and root.tag != "OA": why = f"PMC の窓口の応答が、想定の形式(XML の OA)以外({head(body)})"; root = None   # HTML のページ(案内、移転の知らせ)を、「対象外」と数えない
    if root is not None:
        err = root.find(".//error"); links = {x.get("format"): x.get("href", "") for x in root.findall(".//record/link")}
        if err is not None and err.get("code") in ("idIsNotOpenAccess", "idDoesNotExist"): return None, NOT_OA
        if err is not None: why = f"PMC の窓口の応答: {err.get('code') or (err.text or '').strip()[:60]}"
        elif not links: return None, NOT_OA
        else:
            oa = True
            for fmt in ("pdf", "tgz"):
                if not links.get(fmt): continue
                try:
                    sleep(0.4); data = fetch_url(get, links[fmt].replace("ftp://ftp.ncbi.nlm.nih.gov/", "https://ftp.ncbi.nlm.nih.gov/"), timeout=180)
                    if fmt == "tgz": data = pdf_in_tgz(data)
                    if is_pdf(data): return data, "PubMed Central(オープンアクセス)"
                    why = "PMC の配布ファイルは、PDF 以外の形式だけ"
                except Net: raise
                except Exception as e: why = f"PMC の配布ファイルの取得に失敗({err_name(e)})"
    if not oa:
        try: sleep(0.4); rec = ((json.loads(fetch_url(get, EPMC_REC.format(pmcid))).get("resultList") or {}).get("result") or [{}])[0]
        except Net: raise
        except Exception as e: return None, f"{why}。Europe PMC の記録の確認に失敗({err_name(e)})"
        if str(rec.get("pmcid", "")).upper() != pmcid.upper(): return None, f"{why}。Europe PMC に、この論文の記録は 0件"
        if rec.get("isOpenAccess") != "Y": return None, NOT_OA
    try:
        sleep(0.4); data = fetch_url(get, EPMC.format(pmcid), timeout=180)
        if is_pdf(data): return data, "Europe PMC(オープンアクセス)"
        why = (why + "。" if why else "") + f"Europe PMC の応答は、PDF 以外の形式({head(data)})"
    except Net: raise
    except Exception as e: why = (why + "。" if why else "") + f"Europe PMC からの取得に失敗({err_name(e)})"
    return None, why or "PDF の取得に失敗"


def attach(tok, pmid, cqs, data, source, put):
    """PDF を、この文献がある全ての項目に付け、本文を抽出する。戻り値: (付けた項目の数, 誤りの一覧)"""
    n, bad = 0, []
    for cq in cqs:
        r = tok.call("POST", f"/papers/{cq}/{pmid}/upload-url", {"attach": True, "source": source})
        if not (r or {}).get("url"): bad.append(f"{cq} PMID {pmid}: {(r or {}).get('error', '')}"); continue
        put(r["url"], data, "application/pdf"); x = tok.call("POST", f"/papers/{cq}/{pmid}/extract", {}); n += 1
        if (x or {}).get("error"): bad.append(f"{cq} PMID {pmid}: 本文の抽出 {x['error']}")
    return n, bad


def run(tok, folder, dry=False, limit=PDF_MAX, get=http_get, put=None, fetch=None, sleep=time.sleep, out=print):
    """論文 PDF の用意を、1回分行う。folder: 共有ドライブのフォルダ「論文PDF」。戻り値: 件数の記録(対象の一覧を取得できないときは None)。"""
    import sync_drive
    put = put or sync_drive.put_bytes; fetch = fetch or sync_drive.get_bytes
    out("\n===== 論文 PDF(タイトルスクリーニングの後に残る文献と、「論文」に登録した文献) =====")
    d = tok.call("GET", "/admin/pdf-targets") if dry else tok.call("POST", "/admin/pdf-targets", {"fill": 200})
    shared = d.get("shared", 0) if isinstance(d, dict) else 0
    for _ in range(80):   # PMC の番号を確かめる前の文献を、200件ずつ、PubMed に問い合わせる。同じ文献の PDF を、ほかの項目から、100件ずつ写す
        if dry or not isinstance(d, dict) or not (d.get("pmcid_left") or d.get("share_left")): break
        left = d.get("pmcid_left", 0) + d.get("share_left", 0); d = tok.call("POST", "/admin/pdf-targets", {"fill": 200})
        if isinstance(d, dict): shared += d.get("shared", 0)
        if isinstance(d, dict) and d.get("pmcid_left", 0) + d.get("share_left", 0) >= left: break   # PubMed への接続に失敗した回は、次の実行で続ける
    if not isinstance(d, dict) or "targets" not in d:
        out(f"対象の一覧の取得に失敗しました: {(d or {}).get('error', '') or (d or {}).get('message', '') if isinstance(d, dict) else d}。もう一度 ./fetch.sh を実行してください。"); return None
    need = {r["pmid"]: r for r in d["targets"]}; placed = got = 0; odd = []; results = []; bad = []
    done_dir = os.path.join(folder, DONE)
    if not dry: os.makedirs(done_dir, exist_ok=True)
    # 1. 統括委員長が、フォルダに置いた PDF
    for f in (sorted(os.listdir(folder)) if os.path.isdir(folder) else []):
        path = os.path.join(folder, f)
        if not f.lower().endswith(".pdf") or not os.path.isfile(path): continue
        m = re.fullmatch(r"(?:PMID[_ -]?)?(\d{5,9})\.pdf", f, re.I)
        if not m: odd.append(f"{f}: ファイル名を「PMID.pdf」(例 12345678.pdf)にしてください"); continue
        r = need.get(m.group(1))
        if not r: odd.append(f"{f}: 一覧の外の PMID です(PDF の登録済み、または対象の外)"); continue
        data = open(path, "rb").read()
        if not is_pdf(data): odd.append(f"{f}: PDF として読めるファイルを置いてください"); continue
        if dry: placed += 1; continue
        n, b = attach(tok, r["pmid"], r["cqs"], data, "統括委員長が用意", put); bad += b
        if n: placed += 1; need.pop(r["pmid"]); shutil.move(path, os.path.join(done_dir, f))
    # 2. PubMed Central のオープンアクセスの論文の、自動取得
    tried = 0; net = fail = 0; stopped = ""; cur = lambda a: int((a or {}).get("ver") or 1) >= CHECK_VER   # この版の判定で記録した結果
    not_oa = lambda a: (a or {}).get("status") == "自動取得の対象外" and cur(a); tries = lambda a: int((a or {}).get("tries") or 0) if cur(a) and (a or {}).get("status") == "取得に失敗" else 0
    wait = [r for r in need.values() if r.get("pmcid") and not not_oa(r.get("auto")) and tries(r.get("auto")) < TRY_MAX]
    for r in ([] if dry else wait):
        if got >= limit or tried >= limit * 2: break
        try: data, why = pmc_pdf(r["pmcid"], get, sleep)
        except Net as e:   # ネットワークに接続できない: この論文の結果は記録しない。続けて失敗したら、止める
            net += 1
            if net >= NET_STOP: stopped = f"ネットワークへの接続に、続けて {NET_STOP}回、失敗しました({e})。自動取得を、ここで止めました。Wi-Fi・VPN を確かめて、もう一度 ./fetch.sh を実行してください。"; break
            continue
        net = 0; tried += 1
        if tried % 20 == 0: out(f"  自動取得: {tried}件を試しました(取得 {got}件)")
        if data:
            n, b = attach(tok, r["pmid"], r["cqs"], data, why, put); bad += b
            if n: got += 1; fail = 0; need.pop(r["pmid"]); results.append({"pmid": r["pmid"], "status": "取得済み", "reason": why, "pmcid": r["pmcid"], "ver": CHECK_VER}); continue
            why = "ポータルへの登録に失敗"
        results.append({"pmid": r["pmid"], "status": "自動取得の対象外" if why == NOT_OA else "取得に失敗", "reason": why, "pmcid": r["pmcid"], "ver": CHECK_VER, "tries": tries(r.get("auto")) + 1})
        fail = 0 if why == NOT_OA else fail + 1
        if fail >= FAIL_STOP: stopped = f"自動取得に、続けて {FAIL_STOP}件、失敗しました。自動取得を、ここで止めました(下の「自動取得に失敗の理由」の行を、そのまま貼ってください)。"; break
    if results: tok.call("POST", "/admin/pdf-results", {"items": results})
    # この回の後の、PDF を入手する論文の内訳(以前の回の記録に、この回の結果を重ねる)
    auto = {p: dict(r.get("auto") or {}) for p, r in need.items()}; auto.update({x["pmid"]: x for x in results if x["pmid"] in need})
    n_nopmc = sum(1 for r in need.values() if not r.get("pmcid")); n_notoa = sum(1 for p, r in need.items() if r.get("pmcid") and not_oa(auto[p])); fails = {}
    for p, r in need.items():
        if r.get("pmcid") and auto[p].get("status") == "取得に失敗" and cur(auto[p]): fails[auto[p].get("reason", "")] = fails.get(auto[p].get("reason", ""), 0) + 1
    later = len(need) - n_nopmc - n_notoa - sum(fails.values()); again = sum(1 for p, r in need.items() if r.get("pmcid") and 0 < tries(auto[p]) < TRY_MAX)
    # 3. 一覧(Excel)
    lst = os.path.join(folder, LIST_NAME); r = {} if dry else tok.call("POST", "/admin/pdf-list", {})
    if (r or {}).get("url"):
        with open(lst, "wb") as fh: fh.write(fetch(r["url"]))
    remain = (r or {}).get("remain", d["remain"]); with_pdf = (r or {}).get("with_pdf", d["with_pdf"]); n_need = (r or {}).get("need", len(need))
    out(f"対象の文献(PMID の重複を除く): {remain}件")
    out(f"PDF がある文献: {with_pdf}件(今回: フォルダの PDF {placed}件、自動取得 {got}件、ほかの項目の PDF を写した {shared}件)")
    if tried: out(f"自動取得(今回): 試した {tried}件 → 取得 {got}件、オープンアクセスの対象外 {sum(1 for x in results if x['status'] == '自動取得の対象外')}件、失敗 {sum(1 for x in results if x['status'] == '取得に失敗')}件")
    if stopped: out("  [確認] " + stopped)
    out(f"PDF を入手する論文: {n_need}件" + (f" → 一覧: {lst}" if (r or {}).get("url") else "(表示だけ。一覧は、--dry-run を外した実行で作る)" if dry else ""))
    out(f"  内訳: PubMed Central に全文の登録がない論文 {n_nopmc}件、オープンアクセスの対象外 {n_notoa}件、自動取得に失敗 {sum(fails.values())}件、自動取得を試す前の論文 {later}件")
    for why_, k in sorted(fails.items(), key=lambda x: -x[1])[:6]: out(f"    自動取得に失敗の理由 {k}件: {why_}")
    if later or again: out(f"  もう一度 ./fetch.sh を実行すると、自動取得の続きを行います(試す前の論文 {later}件、失敗が {TRY_MAX}回より少ない論文 {again}件)。")
    out(f"  一覧の論文の PDF を、ファイル名「PMID.pdf」で、フォルダ「{folder}」に置いてください。次の ./fetch.sh が、ポータルに付けます。")
    for x in odd: out("  [確認] " + x)
    for x in bad[:20]: out("  [NG] " + x)
    return {"remain": remain, "with_pdf": with_pdf, "need": n_need, "placed": placed, "auto": got, "shared": shared, "later": later, "odd": odd, "bad": bad, "list": lst if (r or {}).get("url") else "",
            "tried": tried, "no_pmc": n_nopmc, "not_oa": n_notoa, "fails": fails, "stopped": stopped}


if __name__ == "__main__":
    if {"-h", "--help"} & set(sys.argv[1:]): sys.exit(__doc__)
    import sync_drive
    from admin_user import Session
    email, drive, opts = sync_drive.settings([a for a in sys.argv[1:]])
    run(Session(email), sync_drive.Layout(drive).top(FOLDER), dry=opts["dry"])
