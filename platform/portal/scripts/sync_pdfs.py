"""論文 PDF の用意(統括委員長の指示 2026-12-10:「不足してる論文はDLしてきてUPするからタイトルスクリーニング後に残る論文で自動でPDFとってこれない論文はリストして教えてください」)。
fetch.sh が、文書の転送の後に呼ぶ。単独でも実行できる(python3 platform/portal/scripts/sync_pdfs.py)。
  1. 共有ドライブのフォルダ「論文PDF」に置かれた PDF を、ポータルの文献に付ける。ファイル名が PMID.pdf の PDF は、その PMID。そのほかの名前の PDF は、PDF の中の DOI・タイトルで、一覧の論文と照合する。付けた PDF は、「登録済み」のフォルダに移す
  2. PubMed Central のオープンアクセスの論文の PDF を、自動で取得して、ポータルの文献に付ける(1回に PDF_MAX 件まで。続きは、次の回)
  3. 「PDFを入手する論文の一覧.xlsx」を、同じフォルダに置く(自動で取得できない論文。統括委員長が、PDF をダウンロードして、このフォルダに置く)
対象: タイトルスクリーニングの後に残る文献(AI の除外でも、委員の結果の除外でもない文献)と、「論文」に登録した文献。同じ文献が 2つの項目にあるときは、1件。
PDF を付けても、「論文」への登録の状態は変わらない(スクリーニングの途中の文献は、時期③の対象に数えない)。
自動で取得するのは、オープンアクセスの論文だけ。順: (1) PMC の公開データの置き場所(pmc_cloud。PMC の記録が、オープンアクセスと示す論文の PDF)、(2) そこで PDF を得られなかった論文は、PMC のオープンアクセスの窓口、Europe PMC の記録が、オープンアクセスと示す論文(pmc_pdf)。
2026-12-22: (1) を加えた。本番の出力(2026-12-22)で、PMC に全文がある 47件を試して、取得 3件、失敗 33件「PMC の窓口の応答 HTTP 404。Europe PMC からの取得に失敗(HTTP 403)」。PMC の窓口(oa.fcgi)は、12月10日から、毎回 HTTP 404。
本番の出力(2026-12-11): PMC の窓口の応答は、毎回 HTTP 404。Europe PMC の記録の確認は、応答する(1回目は、6件の後に HTTP 503)。Europe PMC からの PDF の取得は、オープンアクセスの 2件とも HTTP 403。
PMC に全文がある 42件のうち、35件はオープンアクセスの対象外。自動で取得できた PDF は、12月10日〜11日の 3回の実行で 0件、12月21日〜22日の 4回の実行で 12件(Europe PMC から)。自動で取得できなかった論文の PDF は、統括委員長が入手する。
外部への問い合わせには、PMC の番号だけを送る(メールアドレス、氏名、項目の名称は、送らない)。"""
import hashlib, io, json, os, re, shutil, sys, tarfile, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

FOLDER = "論文PDF"; DONE = "登録済み"; LIST_NAME = "PDFを入手する論文の一覧.xlsx"
SAME = "登録済みと同じPDF"; UNMATCHED = "照合できなかったPDF"   # フォルダに残った PDF を移す先(フォルダ「論文PDF」の中。統括委員長の選択 2026-12-21「移す」)
PDF_MAX = 100   # 1回の実行で、自動で取得する PDF の数の上限(続きは、次の実行)
NET_STOP = 3    # ネットワークへの接続に、続けてこの回数、失敗したら、自動取得を止める(次の実行で続ける)
FAIL_STOP = 10  # 取得に、続けてこの件数、失敗したら、自動取得を止める(取得元の側の変更・停止。理由を出力する)
CLOUD = "https://pmc-oa-opendata.s3.amazonaws.com/"   # PMC の公開データの置き場所(PMC が、論文ごとのフォルダで公開している。記録 metadata/PMC番号.版.json に、オープンアクセスの印 is_pmc_openaccess と、PDF の場所 pdf_url がある)
NO_CLOUD = "PMC の公開データに、この論文の記録は 0件"
OA = "https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi?id={}"                       # PMC のオープンアクセスの窓口(論文ごとに、PDF の場所を返す)
EPMC_REC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=PMCID:{}&resultType=core&format=json&pageSize=1"   # Europe PMC の記録(その論文が、オープンアクセスかどうか)
EPMC = "https://europepmc.org/backend/ptpmcrender.fcgi?accid={}&blobtype=pdf"        # Europe PMC(PMC のオープンアクセスの論文を、同じ番号で公開している)
UA = {"User-Agent": "jascc-gl-portal/1.0"}
NOT_OA = "オープンアクセスの対象外(PubMed Central のページから、手作業で保存できる)"
OA_SKIP = 3     # PMC の窓口の応答を、続けてこの回数、読めなかったら、その回の残りは、窓口に問い合わせない(本番の出力 2026-12-11: 窓口の応答は、毎回 HTTP 404)
BUSY_WAITS = (20, 60)   # 取得元が、応答を一時的に止めたとき(HTTP 429・5xx)、もう一度試すまでの待ち時間(秒)。それでも続くときは、その回の自動取得を止める(論文の失敗には、数えない)
EPMC_PACE = 1.0   # Europe PMC への問い合わせの間隔(秒)
TRY_MAX = 3     # 同じ論文の自動取得を試す回数の上限(この回数、失敗した論文は、次の回から自動では試さない。一覧に、理由と一緒に載る)
CHECK_VER = 4   # 自動取得の判定の版。「対象外」と「失敗の回数」の記録は、この版で確かめた論文だけ、次の回に使う(以前の版の記録は、もう一度確かめる。版 1 は、窓口が HTML のページを返したときも「対象外」と記録した。版 2 は、Europe PMC の一時的な停止(HTTP 503)を、論文の失敗に数えた。版 3 は、PMC の公開データの置き場所を見ていない)


class Net(Exception):
    """ネットワークに接続できない(名前の解決、接続、時間切れ)。論文ごとの結果には、記録しない(次の実行で、もう一度試す)。"""


class Busy(Exception):
    """取得元のサーバーが、応答を一時的に止めている(HTTP 429・5xx)。論文ごとの結果には、記録しない(次の実行で、もう一度試す)。src: 取得元の名前(表示用)"""
    src = "Europe PMC"


def http_get(url, timeout=60):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()


def is_pdf(data):
    return isinstance(data, (bytes, bytearray)) and bytes(data[:5]) == b"%PDF-" and len(data) > 500


def pdf_in_tgz(data):
    """圧縮ファイル(tgz)の中の、最も大きい PDF。ファイルは、ディスクに展開しない(メモリの中で読む)。"""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        ms = [m for m in tf.getmembers() if m.isfile() and m.name.lower().endswith(".pdf")]
        return tf.extractfile(max(ms, key=lambda m: m.size)).read() if ms else None


def fetch_url(get, url, sleep=time.sleep, waits=BUSY_WAITS, **kw):
    """取得する。接続の失敗は Net。サーバーが返した誤り(HTTP 404 など)は、番号を付けた ValueError。
    一時的な停止(HTTP 429・5xx)は、waits の秒数を待って、もう一度試す。それでも続くときは、Busy。"""
    for w in tuple(waits) + (None,):
        try: return get(url, **kw)
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500: raise ValueError(f"HTTP {e.code}") from None
            if w is None: raise Busy(f"HTTP {e.code}") from None
            sleep(w)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:   # 理由の表示には、誤りの種類の名前を使う(例: URLError gaierror = 名前の解決に失敗、URLError SSLCertVerificationError = 証明書の確認に失敗)
            raise Net(type(e).__name__ + (" " + type(e.reason).__name__ if isinstance(getattr(e, "reason", None), Exception) else "")) from None


def head(body):
    """応答の先頭(理由の表示用。空白をまとめて、60字まで)"""
    return re.sub(r"\s+", " ", bytes(body[:300]).decode("utf-8", "replace")).strip()[:60]


def err_name(e):
    return str(e) if isinstance(e, (ValueError, Busy)) and str(e).startswith("HTTP ") else type(e).__name__


def pmc_cloud(pmcid, get=http_get, sleep=time.sleep):
    """PMC の公開データの置き場所から、オープンアクセスの論文の PDF を取得する。戻り値: (PDF のバイト列 または None, 取得元 または 取得に失敗した理由)。
    1. 置き場所の一覧で、この論文の記録(metadata/PMC番号.版.json)を探す。記録が 0件のときは NO_CLOUD(呼び出し側が、これまでの順で試す)
    2. 最も新しい版の記録を読む。記録が、オープンアクセス(is_pmc_openaccess)と示す論文だけを、取得する。そのほかは NOT_OA(著者原稿など)
    3. 記録の PDF の場所(pdf_url)から、PDF を取得する。記録に照合の値(md5)があるときは、取得した PDF と照合する
    確かめた内容(2026-12-22、この作業の環境から): 一覧、記録、PDF の取得ができ、照合の値は、4件とも PDF と一致した。"""
    try:
        try:
            sleep(0.2); body = fetch_url(get, CLOUD + "?list-type=2&max-keys=50&prefix=" + urllib.parse.quote(f"metadata/{pmcid}."), sleep).decode("utf-8", "replace")
            vers = sorted(int(v) for v in re.findall(rf"<Key>metadata/{re.escape(pmcid)}\.(\d+)\.json</Key>", body))
            if not vers: return (None, NO_CLOUD) if "<ListBucketResult" in body else (None, f"PMC の公開データの応答が、想定の形式(一覧)以外({head(body.encode())})")
            sleep(0.2); rec = json.loads(fetch_url(get, CLOUD + f"metadata/{pmcid}.{vers[-1]}.json", sleep))
        except (Net, Busy): raise
        except Exception as e: return None, f"PMC の公開データの記録の確認に失敗({err_name(e)})"
        if not isinstance(rec, dict) or rec.get("is_pmc_openaccess") is not True: return None, NOT_OA
        m = re.fullmatch(r"s3://pmc-oa-opendata/([^?]+\.pdf)(?:\?md5=([0-9a-fA-F]{32}))?", str(rec.get("pdf_url") or ""))
        if not m: return None, "PMC の公開データに、この論文の PDF は 0件"
        try: sleep(0.2); data = fetch_url(get, CLOUD + urllib.parse.quote(m.group(1)), sleep, timeout=180)
        except (Net, Busy): raise
        except Exception as e: return None, f"PMC の公開データからの取得に失敗({err_name(e)})"
        if not is_pdf(data): return None, f"PMC の公開データの応答は、PDF 以外の形式({head(data)})"
        if m.group(2) and hashlib.md5(data).hexdigest() != m.group(2).lower(): return None, "PMC の公開データの PDF が、記録の照合の値と違う(取得の途中で欠けた PDF)"
        return data, "PubMed Central(オープンアクセス)"
    except Busy as e: e.src = "PMC の公開データ"; raise


def oa_pdf(pmcid, get=http_get, sleep=time.sleep, st=None):
    """オープンアクセスの論文の PDF を取得する(fetch.sh の自動取得)。戻り値は、pmc_pdf と同じ。
    1. PMC の公開データの置き場所(pmc_cloud)。PMC の記録が、オープンアクセスの対象外と示す論文は、取得しない
    2. 置き場所から PDF を得られなかった論文(記録が 0件、PDF が 0件、取得に失敗)は、これまでの順(pmc_pdf: PMC の窓口、Europe PMC)で試す。理由には、両方を残す"""
    data, why = pmc_cloud(pmcid, get, sleep)
    if data or why == NOT_OA: return data, why
    data, why2 = pmc_pdf(pmcid, get, sleep, st)
    return (data, why2) if data or why2 == NOT_OA else (None, why + "。" + why2)


def pmc_pdf(pmcid, get=http_get, sleep=time.sleep, st=None):
    """オープンアクセスの論文の PDF を取得する。戻り値: (PDF のバイト列 または None, 取得元 または 取得に失敗した理由)。ネットワークに接続できないときは Net、取得元(Europe PMC)が応答を一時的に止めているときは Busy。
    st: 1回の実行の中で引き継ぐ記録({"oa_bad": PMC の窓口の応答を、続けて読めなかった回数})。
    1. PMC のオープンアクセスの窓口に問い合わせる(続けて OA_SKIP 回、読めなかったときは、その回の残りは、問い合わせない)。窓口が「対象外」と答えた論文は、取得しない
    2. 窓口が返した場所から、PDF(または PDF を含む圧縮ファイル)を取得する
    3. 2 で PDF を得られなかったとき、または、窓口の応答を読めなかったときは、Europe PMC の記録で、オープンアクセスの論文と確かめてから、Europe PMC から取得する(記録にある PDF の場所、次に、PMC の番号で決まる場所)"""
    st = st if st is not None else {}; oa = False; why = ""; root = None
    if st.get("oa_bad", 0) < OA_SKIP:
        try: sleep(0.4); body = fetch_url(get, OA.format(pmcid), sleep, waits=()); root = ET.fromstring(body)
        except ET.ParseError: why = f"PMC の窓口の応答が、想定の形式(XML の OA)以外({head(body)})"
        except (ValueError, Busy) as e: why = f"PMC の窓口の応答 {e}"
        if root is not None and root.tag != "OA": why = f"PMC の窓口の応答が、想定の形式(XML の OA)以外({head(body)})"; root = None   # HTML のページ(案内、移転の知らせ)を、「対象外」と数えない
        st["oa_bad"] = 0 if root is not None else st.get("oa_bad", 0) + 1; st["oa_why"] = why
    else: why = st.get("oa_why", "")   # 窓口への問い合わせを止めた後も、理由には、窓口の最後の応答を残す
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
                    sleep(0.4); data = fetch_url(get, links[fmt].replace("ftp://ftp.ncbi.nlm.nih.gov/", "https://ftp.ncbi.nlm.nih.gov/"), sleep, waits=(), timeout=180)
                    if fmt == "tgz": data = pdf_in_tgz(data)
                    if is_pdf(data): return data, "PubMed Central(オープンアクセス)"
                    why = "PMC の配布ファイルは、PDF 以外の形式だけ"
                except Net: raise
                except Exception as e: why = f"PMC の配布ファイルの取得に失敗({err_name(e)})"
    # Europe PMC: 記録で、オープンアクセスの論文と確かめる(PMC の窓口が、オープンアクセスと答えた論文も、PDF の場所を得るために、記録を読む)
    add = lambda x: (why + "。" if why else "") + x
    try: sleep(EPMC_PACE); rec = ((json.loads(fetch_url(get, EPMC_REC.format(pmcid), sleep)).get("resultList") or {}).get("result") or [{}])[0]
    except (Net, Busy): raise
    except Exception as e:
        if not oa: return None, add(f"Europe PMC の記録の確認に失敗({err_name(e)})")
        rec = {"pmcid": pmcid}   # PMC の窓口が、オープンアクセスと答えた論文: 記録を読めなくても、PMC の番号で決まる場所から取得する
    if str(rec.get("pmcid", "")).upper() != pmcid.upper():
        if not oa: return None, add("Europe PMC に、この論文の記録は 0件")
        rec = {}
    elif not oa and rec.get("isOpenAccess") != "Y": return None, NOT_OA
    urls = [u.get("url", "") for u in ((rec.get("fullTextUrlList") or {}).get("fullTextUrl") or []) if u.get("documentStyle") == "pdf" and u.get("availabilityCode") == "OA" and u.get("site") == "Europe_PMC" and str(u.get("url", "")).startswith("https://europepmc.org/")]
    last = ""
    for url in list(dict.fromkeys(urls + [EPMC.format(pmcid)])):
        try:
            sleep(EPMC_PACE); data = fetch_url(get, url, sleep, timeout=180)
            if is_pdf(data): return data, "Europe PMC(オープンアクセス)"
            last = f"Europe PMC の応答は、PDF 以外の形式({head(data)})"
        except (Net, Busy): raise
        except Exception as e: last = f"Europe PMC からの取得に失敗({err_name(e)})"
    return None, add(last or "PDF の取得に失敗")


# ---------- ファイル名によらない照合(統括委員長の選択 2026-12-11:「保存の補助を作る」) ----------
# 統括委員長が、ブラウザで保存した PDF を、保存したときの名前のまま、フォルダ「論文PDF」に置く。PDF の先頭 2ページの本文にある DOI・タイトルを、「PDFを入手する論文の一覧」の論文と照合して、その論文に付ける。
TITLE_KEY = 60    # 照合に使う、タイトルの先頭の長さ(英数字だけにした文字数)
TITLE_MIN = 30    # これより短いタイトルは、タイトルでは照合しない(DOI で照合する)
TITLE_TOP = 1500  # タイトルは、ページの先頭から、この文字数(英数字だけにした文字数)の内にあるものを、その PDF の論文のタイトルとする(引用文献の一覧にあるタイトルを、除く)
norm = lambda t: re.sub(r"[^0-9a-z]+", "", str(t).lower())


class NoReader(Exception):
    """PDF を読む部品(pypdf)が、この Mac にない。"""


def pdf_head(data, pages=2):
    """PDF の先頭の本文(ページごと。先頭 pages ページ)。読めないときは、空の一覧。pypdf は、ポータルの関数に同梱する部品(platform/portal/api/pypdf。deploy_portal.sh が入れる)も使える。"""
    try: from pypdf import PdfReader
    except ImportError:
        api = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api")
        if api not in sys.path: sys.path.append(api)
        try: from pypdf import PdfReader
        except ImportError: raise NoReader() from None
    try:
        import logging; logging.getLogger("pypdf").setLevel(logging.ERROR)
        rd = PdfReader(io.BytesIO(data)); return [(rd.pages[i].extract_text() or "") for i in range(min(pages, len(rd.pages)))]
    except Exception: return []


def doi_in(doi, text):
    """本文に、この DOI があるか。DOI の途中の改行・空白を許す。DOI の直後が英数字のとき(より長い、別の DOI)は、合わない。"""
    doi = str(doi or "").strip().lower()
    return bool(doi) and re.search(r"\s*".join(re.escape(ch) for ch in doi) + r"(?![0-9a-z])", text.lower()) is not None


def match_pdf(data, need):
    """ファイル名が PMID でない PDF を、一覧の論文(need: PMID → {title, doi, …})と照合する。戻り値: (PMID, 照合の方法) または ("", 照合できない理由)。
    1. タイトル: 先頭 2ページの、ページの先頭に近い位置(TITLE_TOP)に、一覧の論文のタイトルの先頭(TITLE_KEY)がある。2件以上あるときは、最も前にあるタイトル(レターが引用した元の論文より、その PDF の論文のタイトルが前にある)
    2. タイトルで決まらないとき: 先頭 2ページに、一覧の論文の DOI が 1件だけある"""
    rename = RENAME
    try: pages = pdf_head(data)
    except NoReader: return "", f"PDF を読む部品(pypdf)の用意が要ります。./deploy_portal.sh を 1回実行してから、もう一度 ./fetch.sh を実行してください(または、{rename})"
    if not any(p.strip() for p in pages): return "", f"PDF の先頭 2ページの文字を、読み取れない形式です(画像の PDF)。{rename}"
    text = "\n".join(pages); heads = [norm(p)[:TITLE_TOP + TITLE_KEY] for p in pages]
    doi_hit = {pm for pm, r in need.items() if doi_in(r.get("doi", ""), text)}; pos = {}
    for pm, r in need.items():
        key = norm(r.get("title", ""))[:TITLE_KEY]
        if len(key) < TITLE_MIN: continue
        at = [i for i in (h.find(key) for h in heads) if 0 <= i <= TITLE_TOP]
        if at: pos[pm] = min(at)
    if pos:
        first = min(pos.values()); cand = [pm for pm, i in pos.items() if i == first]
        if len(cand) > 1: cand = [pm for pm in cand if pm in doi_hit] or cand   # 先頭が同じタイトルの論文は、DOI で決める
        if len(cand) == 1: return cand[0], "DOI とタイトル" if cand[0] in doi_hit else "タイトル"
        return "", f"タイトルの先頭が同じ論文が、一覧に {len(cand)}件あります(PMID {'、'.join(sorted(cand))})。{rename}"
    if len(doi_hit) == 1: return next(iter(doi_hit)), "DOI"
    if doi_hit: return "", f"PDF の先頭 2ページに、一覧の論文の DOI が {len(doi_hit)}件あります(PMID {'、'.join(sorted(doi_hit))})。{rename}"
    return "", f"{NO_MATCH}(一覧の外の論文、または PDF の登録済みの論文)。一覧の論文のときは、{rename}"


DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>]+", re.I)
RENAME = "ファイル名を「PMID.pdf」にしてください"
NO_MATCH = "PDF の先頭 2ページにある DOI・タイトルは、一覧の論文と別のものです"
desc = lambda r: f"PMID {r.get('pmid', '')}({' '.join(x for x in (str(r.get('authors', ''))[:24].strip(), str(r.get('year', '')), str(r.get('journal', ''))) if x)})"   # 論文を見分けるための表示(著者、発行年、雑誌)


def pdf_doi(data):
    """PDF の先頭 2ページにある、最初の DOI(表示用)。DOI がない PDF、読めない PDF は、空。"""
    try: m = DOI_RE.search("\n".join(pdf_head(data)))
    except NoReader: return ""
    return m.group(0).rstrip(".,;)") if m else ""


BOTH = "タイトルの先頭が同じ論文が、2件あります: "   # PDF の登録の前の論文と、登録済みの論文の、どちらの PDF かを決められないときの説明の先頭


def leftover(data, done, reason, num=""):
    """一覧の論文(PDF を入手する論文)と照合できなかった PDF の、種類と説明。done: PDF がある文献(PMID → 書誌)。reason: 一覧との照合で返った理由。num: ファイル名が数字だけのときの、その番号。
    戻り値: (種類, 説明)。種類は、"同じ"(PDF の登録済みの論文と同じ論文の PDF。フォルダ SAME に移す)、"外"(対象の文献にない論文の PDF、どの論文の PDF かを決められない PDF。フォルダ UNMATCHED に移す)、
    "残す"(統括委員長の操作が要る PDF: 画像の PDF、PDF を読む部品の用意、一覧の 2件以上の論文が合う PDF。フォルダに残して、[確認] として表示する)。"""
    pre = f"ファイル名の番号 {num} は、一覧の PMID の外です。" if num else ""
    if not done: return "残す", pre + reason   # 以前の版のポータル(PDF がある文献の書誌を返さない)
    if num and num in done: return "同じ", f"{desc(done[num])} の PDF は、登録済みです"
    if reason.startswith(BOTH): return "外", reason
    if not reason.startswith(NO_MATCH): return "残す", pre + reason   # 画像の PDF、読む部品の用意、2件以上の論文が合う(どの PMID の名前にするかを、理由に示してある)
    dm, _ = match_pdf(data, done)
    if not dm:   # 同じ語句で始まる論文が、登録済みに 2件以上あるとき: タイトルの全体が一致する論文
        heads = page_heads(data); n, d_ = max(((title_span(heads, r.get("title", "")), d_) for d_, r in done.items()), default=(0, ""))
        if d_ and n >= TITLE_MIN and n >= 0.9 * len(norm(done[d_].get("title", ""))): dm = d_
    if dm: return "同じ", pre + f"PDF の登録済みの論文 {desc(done[dm])} と同じ論文の PDF です"
    doi = pdf_doi(data)
    return "外", pre + (f"対象の文献にない論文の PDF です(PDF の中の DOI: {doi})" if doi else "PDF の先頭 2ページにある DOI・タイトルは、対象の文献と別のものです")


def page_heads(data):
    """PDF の先頭 2ページの、ページの先頭に近い部分(英数字だけにした文字)。タイトルの照合に使う。読めない PDF は、空。"""
    try: return [norm(p)[:TITLE_TOP + 400] for p in pdf_head(data)]
    except NoReader: return []


def title_span(heads, title):
    """ページの先頭に近い位置にある、このタイトルの、先頭からの一致の長さ(英数字だけにした文字数)。同じ語句で始まる 2件の論文の、どちらの PDF かを決めるのに使う。heads: page_heads(data)"""
    t = norm(title); best = 0
    for h in heads:
        i = h.find(t[:TITLE_MIN])
        if len(t) < TITLE_MIN or i < 0 or i > TITLE_TOP: continue
        n = 0
        while n < len(t) and i + n < len(h) and h[i + n] == t[n]: n += 1
        best = max(best, n)
    return best


SPAN_MORE = 15   # 2件の論文のタイトルの一致の長さに、この文字数以上の差があるときに、長く一致した論文の PDF とする


def move_aside(path, folder, sub, name):
    """フォルダに残った PDF を、フォルダの中の別のフォルダ(sub)に移す。同じ名前のファイルがあるときは、名前に日時を付ける。戻り値: 移した先のファイル名"""
    dest_dir = os.path.join(folder, sub); os.makedirs(dest_dir, exist_ok=True); dest = os.path.join(dest_dir, name)
    if os.path.exists(dest): base, ext = os.path.splitext(name); dest = os.path.join(dest_dir, f"{base}_{time.strftime('%Y%m%d%H%M%S')}{ext}")
    shutil.move(path, dest); return os.path.basename(dest)


def file_pmid(name):
    """ファイル名が PMID の PDF(12345678.pdf、PMID_12345678.pdf)の PMID。そのほかの名前は、空。"""
    m = re.fullmatch(r"(?:PMID[_ -]?)?(\d{5,9})\.pdf", name, re.I)
    return m.group(1) if m else ""


def attach(tok, pmid, cqs, data, source, put):
    """PDF を、この文献がある全ての項目に付け、本文を抽出する。戻り値: (付けた項目の数, 誤りの一覧)"""
    n, bad = 0, []
    for cq in cqs:
        r = tok.call("POST", f"/papers/{cq}/{pmid}/upload-url", {"attach": True, "source": source})
        if not (r or {}).get("url"): bad.append(f"{cq} PMID {pmid}: {(r or {}).get('error', '')}"); continue
        put(r["url"], data, "application/pdf"); x = tok.call("POST", f"/papers/{cq}/{pmid}/extract", {}); n += 1
        if (x or {}).get("error"): bad.append(f"{cq} PMID {pmid}: 本文の抽出 {x['error']}")
    return n, bad


EX_SHOW = 40   # 「PDF を付けた後に、AI が除外とした文献」のうち、画面に並べる行の上限(全件は、一覧のシート)


def excluded_report(rows, out=print, today=None):
    """統括委員長が PDF を付けた後に、AI の一次スクリーニング(下書き)が「除外」になった文献(統括委員長の選択 2026-12-18「一覧を作る」)。件数と、判定の方法ごとの件数を表示する。
    規則の版を改めると、AI が全てのタイトルを判定し直し、以前は残した文献を除外にすることがある。AI が抄録を読んで除外とした文献(以前は「判定なし」で、対象に入っていた文献)も、ここに出る。
    1件ずつ並べるのは、今日、AI が判定した文献だけ(EX_SHOW 行まで)。それより前に判定した文献は、一覧のシートにある
    (本番の出力 2026-12-21: 同じ 40行を、実行のたびに [確認] として並べていた。確かめる対象は、その日に結果が変わった文献である)。
    rows: ポータルが返す一覧(項目ごと)。以前の版のポータル(一覧を返さない)では None で、何も表示しない。同じ文献・同じ理由の行は、項目をまとめて 1行にする。today: 今日の日付(YYYY-MM-DD。指定がなければ、日本時間の今日。ポータルの記録の日時が、日本時間であるため、この Mac の時刻帯によらず、日本時間で比べる)"""
    if rows is None: return
    out(f"PDF を付けた後に、AI の一次スクリーニング(下書き)が「除外」になった文献: {len({x['pmid'] for x in rows})}件(項目ごとに数えると {len(rows)}件)" + (f"。一覧: 「{LIST_NAME}」のシート「PDFがありAIが除外とした文献」" if rows else ""))
    if not rows: return
    today = today or time.strftime("%Y-%m-%d", time.gmtime(time.time() + 9 * 3600)); how = {}
    for x in rows: how[x.get("by", "")] = how.get(x.get("by", ""), 0) + 1
    groups = {}
    for x in rows: groups.setdefault((x["pmid"], x.get("reason", ""), x.get("basis", ""), x.get("by", "")), []).append(x)
    new = [(k, xs) for k, xs in groups.items() if any(str(y.get("at", ""))[:10] == today for y in xs)]
    out("  判定の方法ごと(項目ごとに数えた件数): " + "、".join(f"{k or '記録なし'} {v}件" for k, v in how.items()) + "。担当の委員は、「スクリーニング・流れ図」の「AI 除外」で、採用または保留を選べます。"
        + (f"今日({today})、AI が判定した文献は 0件です。" if not new else f"下は、今日({today})、AI が判定した文献 {len(new)}行" + (f"のうち、{EX_SHOW}行" if len(new) > EX_SHOW else "") + "です。") + "全件は、一覧のシートにあります。")
    for (pm, reason, basis, by), xs in new[:EX_SHOW]:
        x = xs[0]; who = " ".join(t for t in (", ".join(str(x.get("authors", "")).split(", ")[:2]), str(x.get("year", "")), str(x.get("journal", ""))) if t)
        out(f"  [確認] PMID {pm}({who})「{x.get('title', '')}」 項目: {'、'.join(y['cq_title'] for y in xs)}。除外理由: {reason or '記録なし'}。根拠の語句: {basis or '記録なし'}({by}{'、規則の版 ' + x['rule'] if x.get('rule') else ''})")


RULE_LIST = "CIPNの語がありタイトルに介入語がない文献.csv"; RULE_LIST_OLD = "CIPNの語があり介入語の規則で除外になった文献.csv"; RULE_SHOW = 100


def title_rule_report(tok, folder, out=print, dry=False):
    """タイトルに CIPN の語があり、タイトルに介入語がない文献(介入が、検索式の語と別の語で書かれた可能性がある文献。例: 運動の項目の resistance training)と、
    AI の一次スクリーニングの結果(下書き)を、項目ごとにポータルから受け取り、件数と、確かめる順の早い行を表示し、全件を一覧(CSV)に置く。
    この文献は、AI が、タイトルスクリーニングで判定する(統括委員長の指摘 2026-12-20「人が決定するプロセスのすべてをAIが下書きしておくように指示したはず」)。表示だけで、AI の結果も、委員の判定も、変えない。
    表示する行: 抄録に、その項目の介入語があり、タイトルに試験の語(random、trial、controlled、pilot、phase)があり、タイトルに動物実験などの語がない文献のうち、AI の結果が、採用候補と別の項目がある文献(RULE_SHOW 件まで)。
    以前の版のポータル(この一覧を返さない)では、何も表示しない。以前の名前の一覧のファイル(このスクリプトが作ったもの)は、除く。"""
    import csv
    cqs = tok.call("GET", "/cq"); got = []
    for c in cqs if isinstance(cqs, list) else []:
        r = tok.call("GET", f"/admin/title-rule-check/{c['id']}")
        if not isinstance(r, dict) or "rows" not in r: return
        got.append(r)
    bare = lambda ws: [str(w).rstrip("*") for w in ws]   # 規則の語の末尾の「*」(前方一致の印)は、表示しない
    rows = [{**x, "cq_title": r["title"], "d": r.get("d", ""), **{k: bare(x.get(k) or []) for k in ("title_words", "abstract_words", "trial_words", "animal_words")}} for r in got for x in r["rows"]]
    n_pm = len({x["pmid"] for x in rows}); ai = lambda xs, v: sum(1 for x in xs if x.get("ai", "") == v); AI = ("採用候補", "判定なし", "除外")
    before = sum(1 for x in rows if str(x.get("by", "")).startswith("タイトルの介入語の規則"))
    out(f"タイトルに CIPN の語があり、タイトルに介入語がない文献: {n_pm}件(項目ごとに数えると {len(rows)}件)。AI の一次スクリーニング(下書き。項目ごと): " + "、".join(f"{v} {ai(rows, v)}件" for v in AI)
        + (f"。一覧: {os.path.join(folder, RULE_LIST)}" if rows and not dry else ""))
    if before: out(f"  [確認] AI の判定の前の文献(以前の、タイトルの介入語の規則による除外のまま): {before}件。./setup_portal.sh を実行すると、AI が判定します。")
    if not rows: return
    out("  項目ごと(件数。かっこ内は、採用候補・判定なし・除外): " + "、".join(f"{r['title']} {len(r['rows'])}({'・'.join(str(ai(r['rows'], v)) for v in AI)})" for r in got if r["rows"]))
    if not dry:
        with open(os.path.join(folder, RULE_LIST), "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh); w.writerow(["CQ・FRQ", "PMID", "著者", "発行年", "雑誌", "タイトル", "AI の一次スクリーニング", "AI の除外理由", "根拠の語句", "判定の方法", "タイトルの CIPN の語", "抄録にある介入語", "抄録の有無", "タイトルの試験の語", "タイトルの動物実験などの語", "PubMed"])
            for x in rows: w.writerow([x["cq_title"], x["pmid"], x["authors"], x["year"], x["journal"], x["title"], x.get("ai", ""), x.get("reason", ""), x.get("basis", ""), x.get("by", ""), "、".join(x["title_words"]), "、".join(x["abstract_words"]),
                                       "あり" if x["has_abstract"] else "なし", "、".join(x["trial_words"]), "、".join(x["animal_words"]), f"https://pubmed.ncbi.nlm.nih.gov/{x['pmid']}/"])
        if os.path.exists(os.path.join(folder, RULE_LIST_OLD)): os.remove(os.path.join(folder, RULE_LIST_OLD))
    groups = {}
    for x in rows:
        if x["abstract_words"] and x["trial_words"] and not x["animal_words"]: groups.setdefault(x["pmid"], []).append(x)
    show = {pm: xs for pm, xs in groups.items() if any(y.get("ai", "") != "採用候補" for y in xs)}   # 確かめる文献: 抄録に介入語があり、タイトルに試験の語があり、AI の結果が採用候補と別の項目がある
    out(f"  抄録に介入語があり、タイトルに試験の語(random、trial、controlled、pilot、phase)がある文献 {len(groups)}件のうち、AI の結果が、採用候補と別の項目がある文献: {len(show)}件"
        + ("。" if not show else f"(下は、そのうち {RULE_SHOW}件。残りは、一覧のファイル)。" if len(show) > RULE_SHOW else "(下に、項目ごとの AI の結果)。") + "採否は、担当の委員が、「スクリーニング・流れ図」で判定します。")
    for pm, xs in list(show.items())[:RULE_SHOW]:
        x = xs[0]; who = " ".join(t for t in (", ".join(str(x.get("authors", "")).split(", ")[:2]), str(x.get("year", "")), str(x.get("journal", ""))) if t)
        res = "、".join(f"{y['cq_title']}: {y.get('ai', '') or '記録なし'}" + (f"({y.get('by', '')}。{y.get('reason', '')}。根拠の語句: {y.get('basis', '') or '記録なし'})" if y.get("ai") == "除外" else "") for y in xs)
        out(f"  [確認] PMID {pm}({who})「{x.get('title', '')}」 AI の結果: {res}")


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
    done = {r["pmid"]: r for r in d.get("done") or []}   # PDF がある文献の書誌(フォルダに残った PDF が、登録済みの論文と同じ論文かを、見分ける)
    done_dir = os.path.join(folder, DONE)
    if not dry: os.makedirs(done_dir, exist_ok=True)
    # 1. 統括委員長が、フォルダに置いた PDF。ファイル名が、一覧の PMID の PDF は、その PMID。そのほかの名前の PDF は、PDF の中の DOI・タイトルで、一覧の論文と照合する
    #    1回目: 1件に決まる PDF を付ける。2回目: 1回目に決まらなかった PDF を、残った一覧と照合し直す(同じタイトルで始まる 2件の論文の、片方が先に付いた場合)。それでも決まらない PDF は、種類(leftover)に従って、フォルダの中の別のフォルダに移すか、理由を表示してフォルダに残す
    matched = []; open_ = dict(need); later = []   # open_: まだ PDF が付いていない、一覧の論文(表示だけの実行でも、付けた論文を除く)
    def place(f, path, data, pm, how):
        nonlocal placed, bad
        r = need[pm]
        if dry: placed += 1; open_.pop(pm, None); done[pm] = r; matched.extend([f"{f} → PMID {pm}({how}): {str(r.get('title', ''))[:60]}"] if how else []); return
        n, b = attach(tok, r["pmid"], r["cqs"], data, "統括委員長が用意", put); bad += b
        if not n: return
        placed += 1; need.pop(pm); open_.pop(pm, None); done[pm] = r; dest = os.path.join(done_dir, f"{pm}.pdf" if how else f)   # 照合した PDF は、「登録済み」のフォルダに、PMID の名前で移す
        if os.path.exists(dest): dest = os.path.join(done_dir, f"{pm}_{time.strftime('%Y%m%d%H%M%S')}.pdf")
        shutil.move(path, dest)
        if how: matched.append(f"{f} → PMID {pm}({how}): {str(r.get('title', ''))[:60]}")
    def by_content(data):
        """PDF の中の DOI・タイトルで、まだ PDF が付いていない一覧の論文と照合する。戻り値: (PMID, 方法) または ("", 理由)。
        タイトルだけで合った論文と、同じ語句で始まる論文が、PDF の登録済みにもあるときは、タイトルの全体の一致の長さで決める(title_span)。差が小さいときは、付けない
        (登録済みの論文の PDF を、別の論文に付けないため。2件の書誌を示して、ファイル名の変更を求める)。"""
        pm, how = match_pdf(data, open_)
        if pm and how == "タイトル" and done:
            key = norm(open_[pm].get("title", ""))[:TITLE_KEY]; rivals = {d_: r for d_, r in done.items() if norm(r.get("title", ""))[:TITLE_KEY] == key}   # 同じ語句で始まる、PDF の登録済みの論文
            if rivals:
                try: text = "\n".join(pdf_head(data))
                except NoReader: text = ""
                if any(doi_in(r.get("doi", ""), text) for r in rivals.values()): return "", NO_MATCH   # PDF の中に、登録済みの論文の DOI がある: 登録済みの論文と同じ論文の PDF(leftover が、その論文を示す)
                # タイトルの全体が、どこまで PDF のタイトルと一致するかで決める(一致の長さの差が SPAN_MORE 文字以上のとき)
                heads = page_heads(data); so = title_span(heads, open_[pm].get("title", "")); sd, dm = max((title_span(heads, r.get("title", "")), d_) for d_, r in rivals.items())
                if so >= sd + SPAN_MORE and so >= 0.9 * len(norm(open_[pm].get("title", ""))): return pm, "タイトルの全体"
                if sd >= so + SPAN_MORE: return "", NO_MATCH
                return "", BOTH + f"{desc(open_[pm])}(PDF の登録の前)と、{desc(done[dm])}(PDF の登録済み)。この PDF が、PMID {pm} の論文のときは、ファイル名を「{pm}.pdf」にして、フォルダ「{FOLDER}」に戻してください"
        return pm, how
    for f in (sorted(os.listdir(folder)) if os.path.isdir(folder) else []):
        path = os.path.join(folder, f)
        if not f.lower().endswith(".pdf") or not os.path.isfile(path): continue
        data = open(path, "rb").read(); pm = file_pmid(f); num = ""
        if not is_pdf(data): odd.append(f"{f}: PDF として読めるファイルを置いてください"); continue
        if pm and pm in open_: place(f, path, data, pm, ""); continue
        if pm: num = pm   # 数字だけのファイル名で、一覧の PMID の外(出版社が付けた名前、または PDF の登録済みの PMID): PDF の中の DOI・タイトルで照合する
        pm, how = by_content(data)
        if pm: place(f, path, data, pm, how)
        else: later.append((f, path, data, num))
    moved = []   # フォルダの中の別のフォルダに移した PDF: (種類, 表示)
    for f, path, data, num in later:
        pm, how = by_content(data)
        if pm: place(f, path, data, pm, how); continue
        kind, text = leftover(data, done, how, num)
        if kind == "残す": odd.append(f"{f}: " + text); continue
        sub = SAME if kind == "同じ" else UNMATCHED   # 登録済みと同じ PDF、一覧の論文と照合できなかった PDF は、別のフォルダに移す(統括委員長の選択 2026-12-21「移す」。ファイルは、除かない)
        moved.append((kind, f"{f} →「{sub}」: {text}" if dry else f"{move_aside(path, folder, sub, f)} →「{sub}」: {text}"))
    # 2. PubMed Central のオープンアクセスの論文の、自動取得
    tried = 0; net = fail = net_skip = 0; stopped = ""; st = {}; cur = lambda a: int((a or {}).get("ver") or 1) >= CHECK_VER   # この版の判定で記録した結果
    not_oa = lambda a: (a or {}).get("status") == "自動取得の対象外" and cur(a); tries = lambda a: int((a or {}).get("tries") or 0) if cur(a) and (a or {}).get("status") == "取得に失敗" else 0
    wait = [r for r in need.values() if r.get("pmcid") and not not_oa(r.get("auto")) and tries(r.get("auto")) < TRY_MAX]
    for r in ([] if dry else wait):
        if got >= limit or tried >= limit * 2: break
        try: data, why = oa_pdf(r["pmcid"], get, sleep, st)
        except Busy as e:   # 取得元が、応答を一時的に止めている: この論文の結果は記録しない(失敗の回数に数えない)。この回の自動取得を止める
            stopped = f"取得元({e.src})が、応答を一時的に止めています({e}。{BUSY_WAITS[0]}秒と {BUSY_WAITS[1]}秒を待って、もう一度試した後)。自動取得を、ここで止めました。次の ./fetch.sh で、続きを行います。"; break
        except Net as e:   # ネットワークに接続できない: この論文の結果は記録しない。続けて失敗したら、止める
            net += 1; net_skip += 1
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
    if matched: out(f"  フォルダの PDF のうち、PDF の中の DOI・タイトルで、一覧の論文と照合した PDF: {len(matched)}件")
    for x in matched: out("    照合: " + x)
    if tried: out(f"自動取得(今回): 試した {tried}件 → 取得 {got}件、オープンアクセスの対象外 {sum(1 for x in results if x['status'] == '自動取得の対象外')}件、失敗 {sum(1 for x in results if x['status'] == '取得に失敗')}件")
    if net_skip and not stopped: out(f"  通信の失敗(接続、時間切れ)で、この回に試せなかった論文: {net_skip}件(次の ./fetch.sh で試します)")
    if stopped: out("  [確認] " + stopped)
    out(f"PDF を入手する論文: {n_need}件" + (f" → 一覧: {lst}" if (r or {}).get("url") else "(表示だけ。一覧は、--dry-run を外した実行で作る)" if dry else ""))
    out(f"  内訳: PubMed Central に全文の登録がない論文 {n_nopmc}件、オープンアクセスの対象外 {n_notoa}件、自動取得に失敗 {sum(fails.values())}件、自動取得を試す前の論文 {later}件")
    for why_, k in sorted(fails.items(), key=lambda x: -x[1])[:6]: out(f"    自動取得に失敗の理由 {k}件: {why_}")
    if later or again: out(f"  もう一度 ./fetch.sh を実行すると、自動取得の続きを行います(試す前の論文 {later}件、失敗が {TRY_MAX}回より少ない論文 {again}件)。")
    out(f"  一覧の論文の PDF を、フォルダ「{folder}」に保存してください(ファイル名は、保存したときの名前のままでよい)。次の ./fetch.sh が、PDF の中の DOI・タイトルで一覧と照合して、ポータルに付けます。")
    out("  一覧の論文のページを、10件ずつブラウザに開くには: ./pdf_open.sh")
    if len(need) - n_nopmc: out(f"  PubMed Central のページがある論文({len(need) - n_nopmc}件)のページだけを開くには: ./pdf_open.sh --pmc")
    excluded_report(d.get("ai_excluded_with_pdf"), out)
    title_rule_report(tok, folder, out, dry)
    if moved:
        n_same = sum(1 for k, _ in moved if k == "同じ")
        out(f"フォルダに残っていた PDF {len(moved)}件を、フォルダ「{FOLDER}」の中の別のフォルダに" + ("移します(表示だけ。--dry-run を外した実行で移す)" if dry else "移しました")
            + f": PDF の登録済みの論文と同じ PDF {n_same}件 →「{SAME}」、一覧の論文と照合できなかった PDF {len(moved) - n_same}件 →「{UNMATCHED}」。一覧の論文の PDF が含まれるときは、ファイル名を「PMID.pdf」にして、フォルダ「{FOLDER}」に戻してください。")
        for _, x in moved: out("    移した: " + x if not dry else "    移す: " + x)
    for x in odd: out("  [確認] " + x)
    for x in bad[:20]: out("  [NG] " + x)
    return {"moved": [x for _, x in moved], "remain": remain, "with_pdf": with_pdf, "need": n_need, "placed": placed, "auto": got, "shared": shared, "later": later, "odd": odd, "bad": bad, "list": lst if (r or {}).get("url") else "",
            "tried": tried, "no_pmc": n_nopmc, "not_oa": n_notoa, "fails": fails, "stopped": stopped, "net_skip": net_skip, "matched": matched}


if __name__ == "__main__":
    if {"-h", "--help"} & set(sys.argv[1:]): sys.exit(__doc__)
    import sync_drive
    from admin_user import Session
    email, drive, opts = sync_drive.settings([a for a in sys.argv[1:]])
    run(Session(email), sync_drive.Layout(drive).top(FOLDER), dry=opts["dry"])
