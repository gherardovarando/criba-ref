"""Download open-access PDFs of references, check them, and extract their text (for a full-text screening).

The text comes from pypdf (plain text) or, if installed, liteparse (Markdown with headings and tables).

Sources are tried in order (`[pdfs] sources`), and within a source the published version comes before the
accepted manuscript and the preprint. Only open-access copies are taken: links that the list itself gives,
the PMC open-access subset (found through Europe PMC), OpenAlex and Unpaywall locations marked open access,
Semantic Scholar's open-access PDF, arXiv, preprints on bioRxiv, medRxiv, EarthArXiv and EcoEvoRxiv
(through Crossref), and the `citation_pdf_url` of the DOI landing page when OpenAlex
says the work is open access (so that a paywalled PDF that a university network happens to serve is never
taken).

Every download is checked before it is kept: it must be a PDF, not too large, and (with pypdf) its first
two pages must contain the reference's title. Every lookup is kept in a cache (JSONL, one line per
reference; the last line wins) with the source, the link, the version, the checks and a SHA-256 of the
file, so it is clear where each PDF came from. The PDFs and their text go to `[pdfs] dir`, which can be
outside the git repository.

Unpaywall needs a contact address in every request: it is used only when `[pdfs] mailto` is set.
"""
import csv
import dataclasses
import difflib
import hashlib
import html
import io
import logging
import os
import re
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path

from . import abstracts as A
from . import export, readers, screen

SOURCES = ("listed", "europepmc", "openalex", "unpaywall", "semanticscholar", "arxiv", "preprints", "landing")
VERSION_RANK = {"publishedVersion": 0, "acceptedVersion": 1, "submittedVersion": 2}
SOFT = (401, 402, 403, 404, 410, 451)  # the copy is not there or not free: try the next one
RECORD_SIMILARITY = 0.95  # a record found by title search, as in `abstracts`


# ---------- candidates: each source returns [{url, version, landing}] ----------

def cand(url, version="", landing="", title=""):
    """title: the title to look for in the PDF when it is not the reference's (a linked preprint's own title)."""
    return {"url": url, "version": version or "", "landing": landing or "", "title": title or ""}


def is_web(url):
    return urllib.parse.urlsplit(url or "").scheme in ("http", "https")


def matches(item, title, year, opts):
    """A record found by title search is the reference only when the titles are nearly the same."""
    return A.similarity(item.title, title) >= RECORD_SIMILARITY and A.year_ok(item.year, year)


def oa_work(item, http, opts, ctx):
    """The OpenAlex record of the reference (by DOI, else by a close title), asked once per reference."""
    if "openalex" in ctx:
        return ctx["openalex"]
    key = os.environ.get("OPENALEX_API_KEY", "")
    extra = f"&api_key={A.q(key)}" if key else ""
    sel = "select=id,doi,title,publication_year,open_access,primary_location,locations"
    work = None
    if item.doi:
        work = A.get_json(http, f"https://api.openalex.org/works/doi:{A.q(item.doi)}?{sel}{extra}")
        if work and item.title and A.similarity(item.title, work.get("title")) < A.DOI_MIN_SIMILARITY:
            work = None  # a wrong DOI
    elif item.title:
        data = A.get_json(http, f"https://api.openalex.org/works?search={A.q(A.query_title(item.title))}"
                                f"&per-page=5&{sel}{extra}") or {}
        work = next((w for w in data.get("results", [])
                     if matches(item, w.get("title"), str(w.get("publication_year") or ""), opts)), None)
    ctx["openalex"] = work
    if work:
        land = (work.get("primary_location") or {}).get("landing_page_url")
        ctx.setdefault("landing", land or "")
    return work


def listed(item, http, opts, ctx):
    if not is_web(item.pdf):
        ctx["why"] = "no pdf link in the list"
        return []
    return [cand(item.pdf)]


def openalex(item, http, opts, ctx):
    work = oa_work(item, http, opts, ctx) or {}
    out = [cand(loc["pdf_url"], loc.get("version"), loc.get("landing_page_url"))
           for loc in work.get("locations") or [] if loc.get("is_oa") and is_web(loc.get("pdf_url"))]
    return sorted(out, key=lambda c: VERSION_RANK.get(c["version"], 3))


def unpaywall(item, http, opts, ctx):
    if not item.doi or not opts.get("mailto"):
        return []
    data = A.get_json(http, f"https://api.unpaywall.org/v2/{A.q(item.doi)}?email={A.q(opts['mailto'])}") or {}
    locs = [data.get("best_oa_location") or {}] + (data.get("oa_locations") or [])
    out = [cand(loc["url_for_pdf"], loc.get("version"), loc.get("url_for_landing_page"))
           for loc in locs if is_web(loc.get("url_for_pdf"))]
    return sorted(out, key=lambda c: VERSION_RANK.get(c["version"], 3))  # stable: the best location first


def semanticscholar(item, http, opts, ctx):
    key = os.environ.get("S2_API_KEY", "")
    head = {"x-api-key": key} if key else None
    f = "fields=title,year,openAccessPdf,externalIds"
    base = "https://api.semanticscholar.org/graph/v1/paper"
    if item.doi:
        w = A.get_json(http, f"{base}/DOI:{A.q(item.doi)}?{f}", head)
        if w and item.title and A.similarity(item.title, w.get("title")) < A.DOI_MIN_SIMILARITY:
            w = None
    elif item.title:
        data = A.get_json(http, f"{base}/search/match?query={A.q(A.query_title(item.title))}&{f}", head) or {}
        w = next((x for x in data.get("data", []) if matches(item, x.get("title"), str(x.get("year") or ""), opts)),
                 None)
    else:
        w = None
    url = ((w or {}).get("openAccessPdf") or {}).get("url")
    return [cand(url)] if is_web(url) else []


def arxiv(item, http, opts, ctx):
    """By an arXiv DOI, else by a close title among the arXiv search results. Always a preprint."""
    m = re.match(r"10\.48550/arxiv\.(.+)$", item.doi or "")
    if m:
        return [cand(f"https://arxiv.org/pdf/{m.group(1)}", "submittedVersion",
                     f"https://arxiv.org/abs/{m.group(1)}")]
    out = []
    for e in A.arxiv(readers.Item(id=item.id, title=item.title), http, opts):
        if matches(item, e["title"], e["year"], opts) and "/abs/" in e["url"]:
            out.append(cand(e["url"].replace("/abs/", "/pdf/", 1).replace("http://", "https://", 1),
                            "submittedVersion", e["url"]))
    return out[:1]


EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
PMC_S3 = "https://pmc-oa-opendata.s3.amazonaws.com"


def europepmc(item, http, opts, ctx):
    """Papers in the PMC open-access subset. Europe PMC's API finds the PMC id (by DOI, else by a close
    title); the PDF comes from NCBI's PMC open-data bucket (public, made for downloads by programs), since
    the PDF links of the europepmc.org and PMC web sites stop programs with a browser check.
    Some PMC records carry no DOI, so a DOI that finds nothing is followed by a title search, which
    accepts only records with the same DOI or none."""
    def search(query):
        data = A.get_json(http, f"{EPMC}?query={A.q(query)}&resultType=lite&format=json&pageSize=5") or {}
        return (data.get("resultList") or {}).get("result") or []

    pmcid = ""
    if item.doi:
        recs = [r for r in search(f'DOI:"{item.doi}"') if readers.norm_doi(r.get("doi")) == item.doi]
        pmcid = next((r["pmcid"] for r in recs if r.get("pmcid")), "")
    if not pmcid and item.title:
        recs = [r for r in search(f'TITLE:"{A.query_title(item.title)}"')
                if readers.norm_doi(r.get("doi")) in ("", item.doi)
                and matches(item, r.get("title"), str(r.get("pubYear") or ""), opts)]
        pmcid = next((r["pmcid"] for r in recs if r.get("pmcid")), "")
    if not item.doi and not item.title:
        return []
    if not pmcid:
        ctx["why"] = "not in PMC"
        return []
    ctx.setdefault("landing", f"https://europepmc.org/article/PMC/{pmcid}")
    status, body = http.get(f"{PMC_S3}/?list-type=2&prefix={A.q(pmcid + '.')}&max-keys=1000")
    versions = sorted({int(v) for v in re.findall(rf"<Key>{pmcid}\.(\d+)/", body)}) if status == 200 else []
    if not versions:
        ctx["why"] = f"{pmcid} not in the PMC open-access subset"
        return []
    folder = f"{pmcid}.{versions[-1]}"
    meta = A.get_json(http, f"{PMC_S3}/{folder}/{folder}.json") or {}
    if not meta.get("is_pmc_openaccess") or not meta.get("pdf_url"):
        ctx["why"] = f"{pmcid}: no open-access PDF"
        return []
    return [cand(f"{PMC_S3}/{folder}/{folder}.pdf", "acceptedVersion" if meta.get("is_manuscript") else "publishedVersion",
                 f"https://europepmc.org/article/PMC/{pmcid}")]


META_TITLE = re.compile(r"""<meta\s[^>]*?name\s*=\s*["']citation_title["'][^>]*>""", re.I)
META_PDF = re.compile(r"""<meta\s[^>]*?(?:name|property)\s*=\s*["']citation_pdf_url["'][^>]*>""", re.I)
CONTENT = re.compile(r"""content\s*=\s*["']([^"']+)["']""", re.I)


def landing(item, http, opts, ctx):
    """The citation_pdf_url of the DOI landing page, only for works that OpenAlex says are open access."""
    if not item.doi:
        ctx["why"] = "no DOI"
        return []
    work = oa_work(item, http, opts, ctx)
    if not work or not (work.get("open_access") or {}).get("is_oa"):
        ctx["why"] = "not open access in OpenAlex" if work else "no OpenAlex record to tell if open access"
        return []
    status, body, final, _ = http.request(f"https://doi.org/{A.q(item.doi)}", soft=SOFT, max_bytes=5_000_000)
    if status != 200:
        ctx["why"] = f"landing page HTTP {status}"
        return []
    ctx["landing"] = final
    m = META_PDF.search(body.decode("utf-8", errors="replace"))
    c = CONTENT.search(m.group(0)) if m else None
    if not c:
        ctx["why"] = "no citation_pdf_url on the landing page"
        return []
    return [cand(urllib.parse.urljoin(final, c.group(1).replace("&amp;", "&")), "publishedVersion", final)]


CROSSREF = "https://api.crossref.org/works"
PREPRINT_SERVERS = {"10.1101": "bioRxiv/medRxiv", "10.31223": "EarthArXiv", "10.32942": "EcoEvoRxiv"}  # DOI prefixes


def years_close(a, b, gap=3):
    """A preprint may come out a few years before the paper. Unknown years don't exclude."""
    a, b = str(a or "")[:4], str(b or "")[:4]
    return not (a.isdigit() and b.isdigit()) or abs(int(a) - int(b)) <= gap


def preprint_pdf(doi, http):
    """The PDF link of a preprint on one of PREPRINT_SERVERS, or "" (with the landing page)."""
    if doi.startswith("10.1101/"):
        for server in ("biorxiv", "medrxiv"):  # bioRxiv's API: the latest version of the preprint
            data = A.get_json(http, f"https://api.biorxiv.org/details/{server}/{doi}") or {}
            versions = [c for c in data.get("collection") or [] if c.get("version")]
            if versions:
                v = max(int(c["version"]) for c in versions)
                site = f"https://www.{server}.org/content/{doi}v{v}"
                title = next((c.get("title") or "" for c in versions if int(c["version"]) == v), "")
                return f"{site}.full.pdf", site, title
        return "", "", ""
    status, body, final, _ = http.request(f"https://doi.org/{doi}", soft=SOFT, max_bytes=5_000_000)  # Janeway
    page = body.decode("utf-8", errors="replace") if status == 200 else ""
    m, t = META_PDF.search(page), META_TITLE.search(page)
    c, ct = (CONTENT.search(m.group(0)) if m else None), (CONTENT.search(t.group(0)) if t else None)
    title = html.unescape(ct.group(1)) if ct else ""
    return (urllib.parse.urljoin(final, c.group(1).replace("&amp;", "&")), final, title) if c else ("", final, "")


def preprints(item, http, opts, ctx):
    """A preprint on bioRxiv, medRxiv, EarthArXiv or EcoEvoRxiv: the one that Crossref links to the paper
    (`has-preprint`), else one found by a close title among the preprints of these servers."""
    servers = tuple(opts.get("preprint_servers") or PREPRINT_SERVERS)
    on_server = lambda d: d.split("/", 1)[0] in servers
    dois, linked_dois = [], set()
    if item.doi and on_server(item.doi):
        dois = [item.doi]  # the reference is itself a preprint
    elif item.doi:
        work = (A.get_json(http, f"{CROSSREF}/{A.q(item.doi)}") or {}).get("message") or {}
        dois = [readers.norm_doi(r.get("id")) for r in (work.get("relation") or {}).get("has-preprint") or []
                if r.get("id-type") == "doi"]
        dois = [d for d in dois if d and on_server(d)]
        linked_dois = set(dois)  # linked by the publisher: check the PDF for the preprint's own title
    if not dois and item.title:
        flt = ",".join(["type:posted-content"] + [f"prefix:{p}" for p in servers])
        data = A.get_json(http, f"{CROSSREF}?query.bibliographic={A.q(A.query_title(item.title))}"
                                f"&filter={flt}&rows=5&select=DOI,title,issued,relation") or {}
        for w in (data.get("message") or {}).get("items") or []:
            year = str(((w.get("issued") or {}).get("date-parts") or [[""]])[0][0] or "")
            title = re.sub(r"<[^>]+>", "", " ".join(w.get("title") or []))
            linked = [readers.norm_doi(r.get("id")) for r in (w.get("relation") or {}).get("is-preprint-of") or []]
            if item.doi and linked and item.doi not in linked:
                continue  # the preprint of another paper
            if A.similarity(item.title, title) >= RECORD_SIMILARITY and years_close(item.year, year):
                dois.append(readers.norm_doi(w.get("DOI")))
    out = []
    for doi in dict.fromkeys(d for d in dois if d):
        url, land, title = preprint_pdf(doi, http)
        if url:
            out.append(cand(url, "submittedVersion", land, title if doi in linked_dois else ""))
    if not out:
        ctx["why"] = "no preprint found" if not dois else f"no PDF link for {', '.join(dois)}"
    return out[:2]


FIND = {"listed": listed, "europepmc": europepmc, "openalex": openalex, "unpaywall": unpaywall, "semanticscholar": semanticscholar,
        "arxiv": arxiv, "preprints": preprints, "landing": landing}


# ---------- checks ----------

def title_score(title, text):
    """How well the title appears in the text, 0..1. Spaces are dropped before comparing, so line breaks
    and hyphenation inside the title don't matter."""
    t = A.norm_title(title).split()
    words = A.norm_title(text).split()
    if not t or not words:
        return 0.0
    tj = "".join(t)
    if tj in "".join(words):
        return 1.0
    best, n = 0.0, len(t)
    for k in (n - 1, n, n + 1, n + 2):  # a hyphen or a line break can split or join words
        if k < 1:
            continue
        for i in range(max(1, len(words) - k + 1)):
            w = "".join(words[i:i + k])
            sm = difflib.SequenceMatcher(None, tj, w, autojunk=False)
            if sm.real_quick_ratio() > best and sm.quick_ratio() > best:
                best = max(best, sm.ratio())
    return best


def read_pdf(data):
    """-> (pypdf reader, None) or (None, why); (None, None) when pypdf is not installed."""
    try:
        import pypdf
    except ImportError:
        return None, None
    logging.getLogger("pypdf").setLevel(logging.ERROR)  # its warnings on damaged files are only noise here
    try:
        r = pypdf.PdfReader(io.BytesIO(data))
        if r.is_encrypted:
            r.decrypt("")
        len(r.pages)
        return r, None
    except Exception as e:  # pypdf raises many kinds of errors on damaged files
        return None, f"unreadable PDF ({type(e).__name__})"


def page_text(reader, pages):
    out = []
    for i in pages:
        try:
            out.append(reader.pages[i].extract_text() or "")
        except Exception:
            out.append("")
    return out


def doi_on(text, doi):
    """Whether the DOI is printed in the text (any case; it may be broken across lines), and not as the
    start of a longer DOI."""
    if not doi:
        return False
    pattern = r"\s*".join(map(re.escape, doi)) + r"(?![\w/-])(?!\.\w)"
    return re.search(pattern, text, re.I) is not None


def check_pdf(data, title, opts, doi=""):
    """-> (ok, info, why). info has bytes, sha256, pages, title_check, and the reader to extract text.
    A PDF whose first pages carry the reference's DOI passes even when the title is not found there
    (a paper in another language than its listed title, a changed title)."""
    head = data[:1024].lstrip()
    if not head.startswith(b"%PDF"):
        return False, {}, "not a PDF"
    if len(data) > opts["max_mb"] * 1_000_000:
        return False, {}, f"larger than {opts['max_mb']} MB"
    info = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    reader, why = read_pdf(data)
    if why:
        return False, info, why
    if reader is None:
        info["title_check"] = "unchecked (pypdf not installed)"
        return True, info, None
    info["pages"] = len(reader.pages)
    first = " ".join(page_text(reader, range(min(2, info["pages"]))))
    if not first.strip():
        info["title_check"] = "unchecked (no text on the first pages)"
    elif title:
        score = title_score(title, first)
        info["title_check"] = round(score, 3)
        if score < opts["min_similarity"]:
            if not doi_on(first, doi):
                return False, info, f"title not on the first pages ({score:.2f})"
            info["doi_check"] = True  # the title is not there, but the DOI is
    else:
        info["title_check"] = "unchecked (no title)"
    info["_reader"] = reader
    return True, info, None


# ---------- text ----------

ENGINES = {"pypdf": ".txt", "liteparse": ".md"}  # the text engine and the extension of the file it writes


class TextError(Exception):
    pass


def engine_of(opts):
    """[pdfs] text: "pypdf", "liteparse", or "" / false for no text (true means "pypdf")."""
    v = opts.get("text", "pypdf")
    return "pypdf" if v is True else (v or "")


def engine_ready(engine):
    """-> None when the engine can be used, else why not."""
    try:
        if engine == "pypdf":
            import pypdf  # noqa: F401
        elif engine == "liteparse":
            import liteparse  # noqa: F401
    except ImportError:
        return f"{engine} is not installed (.venv/bin/pip install {engine})"
    return None


_LITEPARSE = {}  # one parser per OCR setting


def extract(engine, pdf_path, opts, reader=None):
    """-> (text, what made it). pypdf: plain text, pages separated by a form feed. liteparse: Markdown
    (headings, paragraphs, tables), with OCR of pages without text only if [pdfs] ocr = true."""
    why = engine_ready(engine)
    if why:
        raise TextError(why)
    if engine == "pypdf":
        import pypdf
        if reader is None:
            reader, why = read_pdf(Path(pdf_path).read_bytes())
            if reader is None:
                raise TextError(why or "pypdf is not installed")
        return "\f".join(page_text(reader, range(len(reader.pages)))), f"pypdf {pypdf.__version__}"
    import liteparse
    ocr = bool(opts.get("ocr"))
    if ocr not in _LITEPARSE:
        _LITEPARSE[ocr] = liteparse.LiteParse(output_format="markdown", image_mode="off", ocr_enabled=ocr,
                                              quiet=True)
    try:
        text = _LITEPARSE[ocr].parse(str(pdf_path)).text
    except Exception as e:  # liteparse.ParseError and the like: keep the PDF, note the error
        raise TextError(f"liteparse: {type(e).__name__}: {str(e)[:200]}") from None
    return text, f"liteparse {liteparse.__version__}" + (" with OCR" if ocr else "")


def write_text(item_id, pdf_path, opts, reader=None):
    """Write the text of the PDF next to it. -> the fields for the cache record (none without an engine)."""
    engine = engine_of(opts)
    if not engine:
        return {}
    try:
        text, made_by = extract(engine, pdf_path, opts, reader)
    except TextError as e:
        return {"text_error": str(e)}
    name = stem(item_id) + ENGINES[engine]
    path = Path(opts["dir"]) / name
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return {"text_file": name, "text_chars": len(text), "text_engine": made_by}


# ---------- files ----------

def stem(item_id):
    return readers.file_name(item_id)[:-len(".json")]


def keep(data, info, item_id, opts):
    """Write the PDF (and its text) into the folder. -> the fields for the cache record."""
    d = Path(opts["dir"])
    d.mkdir(parents=True, exist_ok=True)
    pdf = d / (stem(item_id) + ".pdf")
    tmp = Path(str(pdf) + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, pdf)
    rec = {k: v for k, v in info.items() if not k.startswith("_")}
    rec["file"] = pdf.name
    rec.update(write_text(item_id, pdf, opts, info.get("_reader")))
    return rec


# ---------- lookup ----------

def title_by_doi(item, http, opts, ctx):
    """The title of a reference that has only a DOI, from OpenAlex, else Crossref."""
    work = oa_work(item, http, opts, ctx) or {}
    title, source = work.get("title") or "", "openalex"
    if not title:
        msg = (A.get_json(http, f"{CROSSREF}/{A.q(item.doi)}") or {}).get("message") or {}
        title, source = re.sub(r"<[^>]+>", "", " ".join(msg.get("title") or [])).strip(), "crossref"
    if title:
        ctx["title_from"] = source
        item = dataclasses.replace(item, title=title)
    return item


def look_up(item, http, opts, log=None):
    """Try the sources in order until a copy passes the checks. -> a cache record."""
    ctx = {}
    if not item.title and item.doi:  # a reference with only a DOI: take its title from OpenAlex or Crossref
        item = title_by_doi(item, http, opts, ctx)
    rec = {"id": item.id, "title": item.title, "doi": item.doi, "found": False, "tried": [], "errors": [],
           "date": datetime.now().isoformat(timespec="seconds")}
    if not item.title:
        rec["tried"].append("no title: the PDF can't be checked")
        return rec
    if ctx.get("title_from"):
        rec["title_from"] = ctx["title_from"]
    seen = set()
    max_bytes = int(opts["max_mb"] * 1_000_000)
    for name in opts["sources"]:
        try:
            cands = FIND[name](item, http, opts, ctx)
        except A.FetchError as e:
            rec["errors"].append(f"{name}: {e}")
            continue
        offered = len(cands)
        cands = [c for c in cands if c["url"] not in seen]
        if not cands:
            why = ctx.pop("why", None) or ("only links already tried" if offered else "no open-access PDF")
            rec["tried"].append(f"{name}: {why}")
            continue
        for c in cands:
            seen.add(c["url"])
            try:
                status, data, final, _ = http.request(c["url"], soft=SOFT, max_bytes=max_bytes)
            except A.FetchError as e:
                rec["errors"].append(f"{name}: {c['url']}: {e}")
                continue
            if status != 200:
                rec["tried"].append(f"{name}: {c['url']}: HTTP {status}")
                continue
            ok, info, why = check_pdf(data, c.get("title") or item.title, opts,
                                      "" if c.get("title") else item.doi)
            if not ok:
                rec["tried"].append(f"{name}: {c['url']}: {why}")
                continue
            if c.get("title"):
                rec["checked_title"] = c["title"]
            rec.update(found=True, source=name, version=c["version"], url=c["url"],
                       landing=c["landing"] or ctx.get("landing", ""), **keep(data, info, item.id, opts))
            if final != c["url"]:
                rec["final_url"] = final
            return rec
    if ctx.get("landing"):
        rec["landing"] = ctx["landing"]
    return rec


def needs_lookup(rec, retry, folder):
    """Not asked yet; asked with errors; found but the file is gone; with retry also the not found."""
    if rec is None:
        return True
    if rec["found"]:
        return not (Path(folder) / rec.get("file", "")).is_file()
    return bool(rec["errors"]) or retry


def run(items, opts, http=None, limit=None, retry=False, dry_run=False, log=sys.stderr):
    """Fetch the PDFs that the cache doesn't have yet. -> (asked, found)."""
    http = http or A.Http(opts["delay"], opts["timeout"])
    cache = A.read_cache(opts["cache"])
    todo = [it for it in items if needs_lookup(cache.get(it.id), retry, opts["dir"])]
    if limit is not None:
        todo = todo[:limit]
    found = 0
    for n, it in enumerate(todo, 1):
        if dry_run:
            print(f"would fetch {it.id}: {it.title[:70]}", file=log)
            continue
        rec = look_up(it, http, opts)
        A.append_cache(opts["cache"], rec)
        found += rec["found"]
        what = (rec["source"] + (f" ({rec['version']})" if rec["version"] else "") if rec["found"] else
                "not found: " + "; ".join(rec["tried"] + rec["errors"]))
        print(f"[{n}/{len(todo)}] {it.id}: {what}", file=log)
    return len(todo), found


# ---------- selection, manual additions, the missing list, text again ----------

def select_by_label(cfg, items, qid, labels):
    """The items whose result (in output.dir) answers question `qid` with one of `labels`."""
    q = next((x for x in cfg["question"] if x["id"] == qid), None)
    if q is None:
        raise readers.InputError(f"no question {qid!r} in the config")
    want, out = set(labels), []
    for it in items:
        r = screen.load_result(screen.result_path(cfg, it))
        a = ((r or {}).get("answers") or {}).get(qid)
        if want & set(export.value(a, q).split("; ")):
            out.append(it)
    return out


def add_manual(item, path, opts, url="", note="", force=False, version=""):
    """Record a PDF found by hand (or by an agent) for this item. -> (record, None) or (None, why)."""
    data = Path(path).read_bytes()
    if not item.title:  # a reference with only a DOI: the title looked up before
        item = dataclasses.replace(item, title=(A.read_cache(opts["cache"]).get(item.id) or {}).get("title") or "")
    ok, info, why = check_pdf(data, item.title, opts, item.doi)
    if not ok and not (force and info):
        return None, why
    rec = {"id": item.id, "title": item.title, "doi": item.doi, "found": True, "source": "manual", "version": version,
           "url": url, "landing": "", "tried": [], "errors": [], "date": datetime.now().isoformat(timespec="seconds"),
           "note": note or "", **keep(data, info, item.id, opts)}
    if not ok:
        rec["note"] = (rec["note"] + "; " if rec["note"] else "") + f"kept with --force: {why}"
    A.append_cache(opts["cache"], rec)
    return rec, None


def write_missing(items, opts, out_path):
    """A CSV of the items without a PDF, for a person or an agent to look for. -> rows written."""
    cache = A.read_cache(opts["cache"])
    rows = 0
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["id", "title", "year", "authors", "doi", "doi_url", "landing", "tried"])
        for it in items:
            rec = cache.get(it.id)
            if rec and rec["found"] and (Path(opts["dir"]) / rec.get("file", "")).is_file():
                continue
            rec = rec or {}
            w.writerow([it.id, it.title or rec.get("title", ""), it.year, "; ".join(it.authors[:3]), it.doi,
                        f"https://doi.org/{it.doi}" if it.doi else "", rec.get("landing") or it.url,
                        " | ".join(rec.get("tried", []) + rec.get("errors", [])) or "not looked up yet"])
            rows += 1
    return rows


def text_again(items, opts, log=sys.stderr):
    """Extract the text again from the PDFs already kept, with the current engine. -> files done."""
    cache = A.read_cache(opts["cache"])
    done = 0
    for it in items:
        rec = cache.get(it.id)
        pdf = Path(opts["dir"]) / (rec or {}).get("file", "")
        if not rec or not rec["found"] or not pdf.is_file():
            continue
        new = {k: v for k, v in rec.items() if k not in ("text_file", "text_chars", "text_engine", "text_error")}
        new.update(write_text(it.id, pdf, opts), date=datetime.now().isoformat(timespec="seconds"))
        if new.get("text_error"):
            print(f"{it.id}: {new['text_error']}", file=log)
        else:
            done += 1
        old = rec.get("text_file")
        if old and old != new.get("text_file") and new.get("text_file"):
            (Path(opts["dir"]) / old).unlink(missing_ok=True)  # made by the other engine
        A.append_cache(opts["cache"], new)
    return done
