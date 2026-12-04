"""PDF lookup, with canned answers instead of the network."""
import csv
import json

import pytest

from criba_ref import abstracts as A
from criba_ref import cli, pdfs, readers

pypdf = pytest.importorskip("pypdf")

TITLE = "A Made-up Paper on Causal Estimation of Effects"


def make_pdf(lines):
    """A one-page PDF with these lines of text (Helvetica)."""
    esc = lambda s: s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content = "BT /F1 12 Tf 72 720 Td 14 TL " + " ".join(f"({esc(l)}) Tj T*" for l in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


GOOD = make_pdf(["A Made-up Paper on Causal Esti-", "mation of Effects", "Ann Author, Bob Author", "Abstract. We study."])
WRONG = make_pdf(["Another Paper Altogether", "Some text."])


class FakeHttp:
    """Answers by the first URL fragment that matches (bytes, str or JSON-able); records the URLs asked."""

    def __init__(self, routes):
        self.routes, self.asked = routes, []

    def request(self, url, headers=None, max_bytes=None, soft=(404,)):
        self.asked.append(url)
        for frag, answer in self.routes.items():
            if frag in url:
                if isinstance(answer, Exception):
                    raise answer
                if isinstance(answer, int):
                    if answer in soft:
                        return answer, b"", url, ""
                    raise A.FetchError(f"HTTP {answer}")
                body = answer if isinstance(answer, bytes) else (
                    answer if isinstance(answer, str) else json.dumps(answer)).encode()
                return 200, body, url, ""
        if 404 in soft:
            return 404, b"", url, ""
        raise A.FetchError("HTTP 404")

    def get(self, url, headers=None):
        status, body, _, _ = self.request(url, headers)
        return status, body.decode()


def opts(tmp_path, sources=("listed", "openalex", "arxiv", "landing"), **kw):
    return {"dir": str(tmp_path / "pdfs"), "cache": str(tmp_path / "pdfs.jsonl"), "sources": list(sources),
            "min_similarity": 0.9, "delay": 0, "timeout": 5, "mailto": "", "max_mb": 50, "text": True, **kw}


def oa(locations=(), is_oa=True, title=TITLE, doi="10.1/x"):
    return {"id": "https://openalex.org/W1", "doi": f"https://doi.org/{doi}", "title": title,
            "publication_year": 2025, "open_access": {"is_oa": is_oa},
            "primary_location": {"landing_page_url": "https://pub.example/x"}, "locations": list(locations)}


def item(**kw):
    return readers.Item(**{"id": "p1", "title": TITLE, "year": "2025", **kw})


def test_title_score():
    assert pdfs.title_score(TITLE, "A Made-up Paper on Causal Esti-\nmation of Effects\nbody") == 1.0
    assert pdfs.title_score(TITLE, "A Made up Paper on Causal Estimation of Effect\nbody") > 0.9
    assert pdfs.title_score(TITLE, "Another Paper Altogether") < 0.6
    assert pdfs.title_score(TITLE, "") == 0.0


def test_check_pdf(tmp_path):
    o = opts(tmp_path)
    ok, info, why = pdfs.check_pdf(GOOD, TITLE, o)
    assert ok and why is None and info["pages"] == 1 and info["title_check"] == 1.0 and len(info["sha256"]) == 64
    assert pdfs.check_pdf(b"<html>paywall</html>", TITLE, o)[2] == "not a PDF"
    ok, _, why = pdfs.check_pdf(WRONG, TITLE, o)
    assert not ok and why.startswith("title not on the first pages")
    assert pdfs.check_pdf(GOOD, TITLE, opts(tmp_path, max_mb=0.0001))[2].startswith("larger than")
    assert pdfs.check_pdf(b"%PDF-1.4 broken", TITLE, o)[2].startswith("unreadable PDF")


def test_listed_comes_first_and_text_is_kept(tmp_path):
    o = opts(tmp_path)
    http = FakeHttp({"proceedings.example/p1.pdf": GOOD})
    rec = pdfs.look_up(item(pdf="https://proceedings.example/p1.pdf"), http, o)
    assert rec["found"] and rec["source"] == "listed" and rec["file"] == "p1.pdf"
    assert http.asked == ["https://proceedings.example/p1.pdf"]  # nothing else asked
    assert (tmp_path / "pdfs" / "p1.pdf").read_bytes() == GOOD
    assert "Causal" in (tmp_path / "pdfs" / "p1.txt").read_text() and rec["text_chars"] > 20


def test_openalex_published_before_preprint_and_wrong_files_skipped(tmp_path):
    o = opts(tmp_path, sources=("listed", "openalex"))
    locs = [{"is_oa": True, "pdf_url": "https://repo.example/pre.pdf", "version": "submittedVersion"},
            {"is_oa": False, "pdf_url": "https://pub.example/closed.pdf", "version": "publishedVersion"},
            {"is_oa": True, "pdf_url": "https://pub.example/wrong.pdf", "version": "publishedVersion"},
            {"is_oa": True, "pdf_url": "https://repo.example/aam.pdf", "version": "acceptedVersion"}]
    http = FakeHttp({"api.openalex.org/works/doi:": oa(locs), "wrong.pdf": WRONG, "aam.pdf": GOOD, "pre.pdf": GOOD})
    rec = pdfs.look_up(item(id="10.1/x", doi="10.1/x"), http, o)
    assert rec["found"] and rec["version"] == "acceptedVersion" and rec["url"].endswith("aam.pdf")
    assert not any("closed.pdf" in u for u in http.asked)  # not open access: never asked
    assert any("wrong.pdf" in t and "title not on the first pages" in t for t in rec["tried"])
    assert rec["file"].startswith("10.1_x-") and rec["file"].endswith(".pdf")


def test_openalex_rejects_a_wrong_doi(tmp_path):
    o = opts(tmp_path, sources=("openalex",))
    locs = [{"is_oa": True, "pdf_url": "https://pub.example/a.pdf", "version": "publishedVersion"}]
    http = FakeHttp({"api.openalex.org": oa(locs, title="A completely different title about birds"),
                     "a.pdf": GOOD})
    rec = pdfs.look_up(item(doi="10.1/x"), http, o)
    assert not rec["found"] and rec["tried"] == ["openalex: no open-access PDF"]


def test_landing_only_when_open_access(tmp_path):
    o = opts(tmp_path, sources=("landing",))
    page = '<html><meta name="citation_pdf_url" content="/doi/pdf/10.1/x?a=1&amp;b=2"></html>'
    closed = FakeHttp({"api.openalex.org": oa(is_oa=False), "doi.org/": page, "/doi/pdf/": GOOD})
    rec = pdfs.look_up(item(doi="10.1/x"), closed, o)
    assert not rec["found"] and rec["tried"] == ["landing: not open access in OpenAlex"]
    assert not any("doi.org/" in u and "openalex" not in u for u in closed.asked)
    free = FakeHttp({"api.openalex.org": oa(is_oa=True), "/doi/pdf/": GOOD, "doi.org/": page})
    rec = pdfs.look_up(item(doi="10.1/x"), free, o)
    assert rec["found"] and rec["source"] == "landing"
    assert rec["url"] == "https://doi.org/doi/pdf/10.1/x?a=1&b=2"  # relative link made absolute


def test_arxiv_by_title(tmp_path):
    o = opts(tmp_path, sources=("arxiv",))
    feed = f"""<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom">
      <entry><id>http://arxiv.org/abs/2401.00002v1</id><published>2024-01-02T00:00:00Z</published>
      <title>Something Else</title><summary>x</summary></entry>
      <entry><id>http://arxiv.org/abs/2401.00001v2</id><published>2024-06-02T00:00:00Z</published>
      <title>{TITLE}</title><summary>x</summary></entry></feed>"""
    http = FakeHttp({"export.arxiv.org": feed, "arxiv.org/pdf/2401.00001v2": GOOD})
    rec = pdfs.look_up(item(), http, o)
    assert rec["found"] and rec["url"] == "https://arxiv.org/pdf/2401.00001v2"
    assert rec["version"] == "submittedVersion" and rec["landing"] == "http://arxiv.org/abs/2401.00001v2"


def test_unpaywall_only_with_mailto(tmp_path):
    up = {"best_oa_location": {"url_for_pdf": "https://repo.example/u.pdf", "version": "publishedVersion"},
          "oa_locations": []}
    http = FakeHttp({"api.unpaywall.org": up, "u.pdf": GOOD})
    assert pdfs.unpaywall(item(doi="10.1/x"), http, opts(tmp_path), {}) == []
    assert http.asked == []
    got = pdfs.unpaywall(item(doi="10.1/x"), http, opts(tmp_path, mailto="me@example.org"), {})
    assert got[0]["url"] == "https://repo.example/u.pdf" and "email=me%40example.org" in http.asked[0]


def test_run_resumes_and_retries(tmp_path):
    o = opts(tmp_path, sources=("listed",))
    items = [item(id="a", pdf="https://x.example/a.pdf"), item(id="b", pdf="https://x.example/b.pdf"),
             item(id="c", pdf="https://x.example/c.pdf")]
    http = FakeHttp({"a.pdf": GOOD, "b.pdf": 403, "c.pdf": 503})
    assert pdfs.run(items, o, http=http, log=open("/dev/null", "w")) == (3, 1)
    cache = A.read_cache(o["cache"])
    assert cache["b"]["tried"] == ["listed: https://x.example/b.pdf: HTTP 403"] and not cache["b"]["errors"]
    assert cache["c"]["errors"]  # a server error: asked again next time
    http.asked.clear()
    assert pdfs.run(items, o, http=http, log=open("/dev/null", "w")) == (1, 0)
    assert http.asked == ["https://x.example/c.pdf"]
    assert pdfs.run(items, o, http=http, retry=True, dry_run=True, log=open("/dev/null", "w"))[0] == 2
    (tmp_path / "pdfs" / "a.pdf").unlink()  # a file gone from the folder is fetched again
    assert pdfs.run(items, o, http=http, dry_run=True, log=open("/dev/null", "w"))[0] == 2


def test_add_missing_and_text_again(tmp_path):
    o = opts(tmp_path, sources=("listed",))
    items = [item(id="a"), item(id="b", title="Another Paper Altogether", doi="10.2/b")]
    good, wrong = tmp_path / "good.pdf", tmp_path / "wrong.pdf"
    good.write_bytes(GOOD)
    wrong.write_bytes(WRONG)
    rec, why = pdfs.add_manual(items[0], good, o, url="https://somewhere.example/a.pdf", note="by hand",
                               version="acceptedVersion")
    assert rec["source"] == "manual" and rec["url"].endswith("a.pdf") and why is None
    assert rec["version"] == "acceptedVersion"
    assert rec["version"] == "acceptedVersion"
    assert pdfs.add_manual(items[0], wrong, o)[0] is None
    out = tmp_path / "missing.csv"
    assert pdfs.write_missing(items, o, out) == 1
    rows = list(csv.DictReader(out.open()))
    assert rows[0]["id"] == "b" and rows[0]["doi_url"] == "https://doi.org/10.2/b"
    (tmp_path / "pdfs" / "a.txt").unlink()
    assert pdfs.text_again(items, o) == 1 and (tmp_path / "pdfs" / "a.txt").exists()


def test_cli_selects_by_decision(tmp_path, monkeypatch):
    (tmp_path / "refs.csv").write_text(
        "id,title,year,abstract,pdf\n"
        f"a,{TITLE},2025,x,https://x.example/a.pdf\n"
        "b,Another Paper Altogether,2025,y,https://x.example/b.pdf\n"
        "c,A Third Paper,2025,z,https://x.example/c.pdf\n")
    (tmp_path / "criba-ref.toml").write_text(
        '[input]\nfile = "refs.csv"\n[pdfs]\ndir = "out-pdfs"\n'
        '[[question]]\nid = "decision"\nask = "?"\nlabels = ["include", "exclude", "maybe"]\n')
    res = tmp_path / "results"
    res.mkdir()
    for i, lab in (("a", "include"), ("b", "exclude"), ("c", "maybe")):
        (res / f"{i}.json").write_text(json.dumps({"id": i, "answers": {"decision": {"label": lab}}}))
    asked = []
    monkeypatch.setattr(pdfs, "run", lambda items, o, **kw: (asked.extend(it.id for it in items), (0, 0))[1])
    cli.main(["pdfs", "-c", str(tmp_path), "--decision", "include,maybe"])
    assert asked == ["a", "c"]
    items, _ = readers.read_items(tmp_path / "refs.csv")
    assert items[0].pdf == "https://x.example/a.pdf"


def test_text_engine_setting(tmp_path):
    assert pdfs.engine_of({"text": True}) == "pypdf" and pdfs.engine_of({"text": False}) == ""
    assert pdfs.engine_of({"text": "liteparse"}) == "liteparse" and pdfs.engine_of({}) == "pypdf"
    o = opts(tmp_path, sources=("listed",), text="")
    rec = pdfs.look_up(item(pdf="https://x.example/p1.pdf"), FakeHttp({"p1.pdf": GOOD}), o)
    assert rec["found"] and "text_file" not in rec and not (tmp_path / "pdfs" / "p1.txt").exists()


def test_config_text_engine(tmp_path):
    from criba_ref import config
    (tmp_path / "refs.csv").write_text("id,title\na,x\n")
    base = '[input]\nfile = "refs.csv"\n[[question]]\nid = "decision"\nask = "?"\nlabels = ["include", "exclude"]\n'
    (tmp_path / "criba-ref.toml").write_text(base + '[pdfs]\ntext = "liteparse"\nocr = true\n')
    assert config.load(tmp_path)["pdfs"]["text"] == "liteparse"
    (tmp_path / "criba-ref.toml").write_text(base + '[pdfs]\ntext = "pdftotext"\n')
    with pytest.raises(config.ConfigError):
        config.load(tmp_path)


def test_liteparse_engine_and_switch(tmp_path):
    pytest.importorskip("liteparse")
    o = opts(tmp_path, sources=("listed",))
    items = [item(pdf="https://x.example/p1.pdf")]
    rec = pdfs.look_up(items[0], FakeHttp({"p1.pdf": GOOD}), o)
    A.append_cache(o["cache"], rec)
    assert rec["text_file"] == "p1.txt" and rec["text_engine"].startswith("pypdf ")
    lp = {**o, "text": "liteparse"}
    assert pdfs.text_again(items, lp) == 1
    new = A.read_cache(o["cache"])["p1"]
    assert new["text_file"] == "p1.md" and new["text_engine"].startswith("liteparse ")
    assert "Causal" in (tmp_path / "pdfs" / "p1.md").read_text()
    assert not (tmp_path / "pdfs" / "p1.txt").exists()  # the old engine's file is gone
    bad = tmp_path / "pdfs" / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 broken")
    assert pdfs.write_text("bad", bad, lp)["text_error"].startswith("liteparse: ")


def test_europepmc(tmp_path):
    o = opts(tmp_path, sources=("listed", "europepmc", "openalex"))
    search = {"resultList": {"result": [{"doi": "10.9/other", "pmcid": "PMC1"},
                                        {"doi": "10.1/x", "pmcid": "PMC42", "title": TITLE, "pubYear": "2025"}]}}
    listing = ("<ListBucketResult><Contents><Key>PMC42.1/PMC42.1.pdf</Key></Contents>"
               "<Contents><Key>PMC42.2/PMC42.2.json</Key></Contents><Contents><Key>PMC42.2/PMC42.2.pdf</Key>"
               "</Contents></ListBucketResult>")
    meta = {"pmcid": "PMC42", "is_pmc_openaccess": True, "is_manuscript": True,
            "pdf_url": "s3://pmc-oa-opendata/PMC42.2/PMC42.2.pdf?md5=x"}
    http = FakeHttp({"europepmc/webservices": search, "list-type=2": listing, "PMC42.2/PMC42.2.json": meta,
                     "PMC42.2/PMC42.2.pdf": GOOD})
    rec = pdfs.look_up(item(doi="10.1/x"), http, o)
    assert rec["found"] and rec["source"] == "europepmc" and rec["version"] == "acceptedVersion"
    assert rec["url"] == "https://pmc-oa-opendata.s3.amazonaws.com/PMC42.2/PMC42.2.pdf"  # the latest version
    assert "prefix=PMC42." in http.asked[1] and not any("openalex" in u for u in http.asked)
    closed = FakeHttp({"europepmc/webservices": search, "list-type=2": "<ListBucketResult/>"})
    rec = pdfs.look_up(item(doi="10.1/x"), closed, opts(tmp_path, sources=("europepmc",)))
    assert not rec["found"] and rec["tried"] == ["europepmc: PMC42 not in the PMC open-access subset"]
    none = FakeHttp({"europepmc/webservices": {"resultList": {"result": []}}})
    rec = pdfs.look_up(item(doi="10.1/x"), none, opts(tmp_path, sources=("europepmc",)))
    assert rec["tried"] == ["europepmc: not in PMC"]


def test_europepmc_title_when_the_record_has_no_doi(tmp_path):
    o = opts(tmp_path, sources=("europepmc",))
    by_doi = {"resultList": {"result": []}}
    by_title = {"resultList": {"result": [{"pmcid": "PMC7", "title": "Another Paper", "pubYear": "2025"},
                                          {"doi": "10.9/other", "pmcid": "PMC8", "title": TITLE, "pubYear": "2025"},
                                          {"pmcid": "PMC9", "title": TITLE, "pubYear": "2025"}]}}
    listing = "<ListBucketResult><Contents><Key>PMC9.1/PMC9.1.pdf</Key></Contents></ListBucketResult>"
    meta = {"is_pmc_openaccess": True, "is_manuscript": False, "pdf_url": "s3://x"}
    http = FakeHttp({"DOI%3A": by_doi, "TITLE%3A": by_title, "list-type=2": listing, "PMC9.1/PMC9.1.json": meta,
                     "PMC9.1/PMC9.1.pdf": GOOD})
    rec = pdfs.look_up(item(doi="10.1/x"), http, o)
    assert rec["found"] and rec["url"].endswith("PMC9.1/PMC9.1.pdf") and rec["version"] == "publishedVersion"


def test_links_already_tried_are_said_so(tmp_path):
    o = opts(tmp_path, sources=("openalex", "unpaywall"), mailto="me@example.org")
    locs = [{"is_oa": True, "pdf_url": "https://repo.example/a.pdf", "version": "publishedVersion"}]
    up = {"best_oa_location": {"url_for_pdf": "https://repo.example/a.pdf", "version": "publishedVersion"}}
    http = FakeHttp({"api.openalex.org": oa(locs), "api.unpaywall.org": up, "a.pdf": 403})
    rec = pdfs.look_up(item(doi="10.1/x"), http, o)
    assert rec["tried"][-1] == "unpaywall: only links already tried"


def test_cli_no_lookup_only_writes_the_list(tmp_path, monkeypatch):
    (tmp_path / "refs.csv").write_text(f"id,title,year,doi\na,{TITLE},2025,10.1/a\n")
    (tmp_path / "criba-ref.toml").write_text(
        '[input]\nfile = "refs.csv"\n[pdfs]\ntext = ""\n'
        '[[question]]\nid = "decision"\nask = "?"\nlabels = ["include", "exclude"]\n')
    monkeypatch.setattr(pdfs, "run", lambda *a, **k: pytest.fail("no lookup was asked for"))
    out = tmp_path / "missing.csv"
    cli.main(["pdfs", "-c", str(tmp_path), "--no-lookup", "--missing", str(out)])
    assert list(csv.DictReader(out.open()))[0]["id"] == "10.1/a"


def test_preprints_linked_in_crossref(tmp_path):
    o = opts(tmp_path, sources=("preprints",))
    work = {"message": {"relation": {"has-preprint": [{"id-type": "doi", "id": "10.1101/123"},
                                                      {"id-type": "doi", "id": "10.5555/elsewhere"}]}}}
    details = {"collection": [{"doi": "10.1101/123", "version": "1"}, {"doi": "10.1101/123", "version": "2"}]}
    http = FakeHttp({"api.crossref.org/works/10.1": work, "api.biorxiv.org/details/biorxiv/10.1101/123": details,
                     "biorxiv.org/content/10.1101/123v2.full.pdf": GOOD})
    rec = pdfs.look_up(item(doi="10.1/x"), http, o)
    assert rec["found"] and rec["source"] == "preprints" and rec["version"] == "submittedVersion"
    assert rec["url"] == "https://www.biorxiv.org/content/10.1101/123v2.full.pdf"
    assert not any("elsewhere" in u for u in http.asked)


def test_preprints_by_title_on_janeway(tmp_path):
    o = opts(tmp_path, sources=("preprints",), preprint_servers=["10.31223", "10.32942"])
    found = {"message": {"items": [
        {"DOI": "10.32942/X1", "title": [TITLE], "issued": {"date-parts": [[2024]]},
         "relation": {"is-preprint-of": [{"id-type": "doi", "id": "10.9/another"}]}},  # another paper's preprint
        {"DOI": "10.32942/X2", "title": ["A <i>Made-up</i> Paper on Causal Estimation of Effects"],
         "issued": {"date-parts": [[2024]]}},
        {"DOI": "10.32942/X3", "title": [TITLE], "issued": {"date-parts": [[2015]]}}]}}  # too old
    page = '<html><meta name="citation_pdf_url" content="/repository/object/7/download/9/"></html>'
    http = FakeHttp({"api.crossref.org/works/10.1": {"message": {}}, "query.bibliographic": found,
                     "doi.org/10.32942/x2": page, "/download/9/": GOOD})
    rec = pdfs.look_up(item(doi="10.1/x"), http, o)
    assert rec["found"] and rec["url"] == "https://doi.org/repository/object/7/download/9/"
    assert "prefix:10.31223,prefix:10.32942" in next(u for u in http.asked if "query.bibliographic" in u)
    assert not any("x1" in u.lower() or "x3" in u.lower() for u in http.asked if "doi.org/" in u)
    nothing = FakeHttp({"api.crossref.org/works/10.1": {"message": {}}, "query.bibliographic": {"message": {"items": []}}})
    rec = pdfs.look_up(item(doi="10.1/x"), nothing, o)
    assert rec["tried"] == ["preprints: no preprint found"]


def test_linked_preprint_checked_against_its_own_title(tmp_path):
    o = opts(tmp_path, sources=("preprints",))
    work = {"message": {"relation": {"has-preprint": [{"id-type": "doi", "id": "10.1101/123"}]}}}
    details = {"collection": [{"doi": "10.1101/123", "version": "1", "title": TITLE}]}
    http = FakeHttp({"api.crossref.org/works/10.1": work, "api.biorxiv.org/details/biorxiv/10.1101/123": details,
                     "123v1.full.pdf": GOOD})
    rec = pdfs.look_up(item(doi="10.1/x", title="The Published Paper Got a Much Longer and Different Title"), http, o)
    assert rec["found"] and rec["checked_title"] == TITLE


def test_doi_only_reference_gets_its_title(tmp_path):
    o = opts(tmp_path, sources=("openalex",))
    loc = {"is_oa": True, "pdf_url": "https://repo.example/x.pdf", "version": "publishedVersion"}
    http = FakeHttp({"api.openalex.org/works/doi:": oa([loc]), "repo.example/x.pdf": GOOD})
    rec = pdfs.look_up(readers.Item(id="p1", doi="10.1/x"), http, o)
    assert rec["found"] and rec["title"] == TITLE and rec["title_from"] == "openalex"
    nothing = FakeHttp({"api.openalex.org": 404, "api.crossref.org": 404})
    rec = pdfs.look_up(readers.Item(id="p2", doi="10.1/y"), nothing, o)
    assert not rec["found"] and rec["tried"] == ["no title: the PDF can't be checked"]


def test_read_items_keeps_doi_only_rows_for_pdfs(tmp_path):
    f = tmp_path / "l.csv"
    f.write_text("id,title,doi\na,,10.1/x\nb,,\n")
    assert [i.id for i in readers.read_items(f)[0]] == []
    assert [i.id for i in readers.read_items(f, keep_doi_only=True)[0]] == ["10.1/x"]


def test_check_pdf_accepts_the_doi_on_the_first_page(tmp_path):
    o = opts(tmp_path)
    other_language = make_pdf(["Titulo en otro idioma", "DOI: https://doi.org/10.1/X-y.12"])
    assert not pdfs.check_pdf(other_language, TITLE, o)[0]
    ok, info, _ = pdfs.check_pdf(other_language, TITLE, o, doi="10.1/x-y.12")
    assert ok and info["doi_check"] and info["title_check"] < 0.9
    assert not pdfs.check_pdf(other_language, TITLE, o, doi="10.1/x-y.1")[0]  # a prefix of another DOI
    assert pdfs.doi_on("DOI: 10.36495/2312-\n0614.2024.2.21-28. Next", "10.36495/2312-0614.2024.2.21-28")
