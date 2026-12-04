---
name: find-pdfs
description: Find legal open-access PDFs, on the web, of the references that `criba-ref pdfs` could not get automatically, and record each one in criba-ref's cache with `criba-ref pdfs --add`. Use when asked to "find the missing PDFs", "look for the papers criba-ref didn't find", "go through missing-pdfs.csv", or to get the full texts for a second (full-text) screening after `criba-ref pdfs`.
---

# Find the missing PDFs

`criba-ref pdfs` asks APIs (OpenAlex, Unpaywall, Europe PMC, Semantic Scholar, arXiv, bioRxiv/medRxiv/EarthArXiv/EcoEvoRxiv preprints, DOI landing pages)
for open-access copies. This skill is the next step: search the web, like a person would, for copies the
APIs don't know about, and record what you find so the screening stays reproducible.

## What you need

- A criba-ref project folder: the one with `criba-ref.toml`. Run every `criba-ref` command with
  `-c <that folder>`. If `criba-ref` is not on the PATH, use `<criba-ref repo>/.venv/bin/criba-ref`.
- The list of references without a PDF. If there is no `missing-pdfs.csv` in the folder, or it is older
  than the last `criba-ref pdfs` run, write it: `criba-ref pdfs -c DIR --no-lookup --missing DIR/missing-pdfs.csv`
  (add `--decision include,maybe` if the user screens only those). Columns: id, title, year, authors, doi,
  doi_url, landing, tried (what each source said).
- Ask the user how many references to work on, unless they said it. Start with about 10.
- criba-ref may print `note: unpaywall skipped ...`: that is about its own API lookups, ignore it.

## Rules

- **Legal open-access copies only.** Take a PDF only from: the publisher (when it is free to read there),
  the authors' own or their lab's pages, institutional or government repositories, subject repositories
  and preprint servers (arXiv, bioRxiv, EarthArXiv, Preprints.org, SSRN, OSF, HAL), Zenodo, Figshare,
  PMC / Europe PMC, CORE, theses repositories. Work by a US federal agency (e.g. USDA Forest Service,
  Treesearch) is public domain.
- **Never** use Sci-Hub, LibGen, Z-Library, Anna's Archive or any mirror of them, nor ResearchGate or
  Academia.edu (their uploads are often not authorised, and they block programs).
- **No logins, no paywalls, no tricks.** Don't use institutional credentials, don't change the
  User-Agent to look like a browser, and don't try to get around a "checking your browser" page or a
  403. If a site refuses, note it and look elsewhere.
- **Never send** the user's email address, names or other personal data to any site or service.
- **About six searches or page reads per reference**, then move on (a download attempt doesn't count).
  Many papers have no free copy.
- **A repository's public API is fine** (e.g. a DSpace or OAI-PMH JSON endpoint, read with plain curl)
  when its web pages need JavaScript. That is not a trick: it is the way the repository offers to
  programs.
- **The right paper, the right version.** Prefer the published version, then the accepted manuscript,
  then a preprint. A preprint with a different title is usually the same work, but say so in the note.
  Don't take a different paper by the same authors, a conference abstract, a poster or a book review.
  A thesis or report on the same study is not the paper: don't record it, but name it in the report
  as something the user may want.
- Never invent a URL. Every URL you record must be one you downloaded from.

## For each reference

1. **Read its row**: title, authors, year, DOI, and `tried` (don't repeat what already failed: a 403 from
   the publisher will still be a 403).
2. **Search** (WebSearch). Judge from the result URLs, not from the search tool's summary text: the
   summaries often say "no PDF" when a result is one. First the most likely place:
   - if an author works for a government research agency, its repository first: for the USDA Forest
     Service, search `site:research.fs.usda.gov <title words>` (Treesearch; use its `download/treesearch/
     <n>.pdf` links: other fs.usda.gov copies often return HTML);
   then, for example:
   - the exact title in quotes, with `pdf`;
   - the first author's surname and a few title words, with `pdf` or `filetype:pdf`;
   - the title with the name of a likely repository: `treesearch`, `zenodo`, `osf`, `biorxiv`, `hal`,
     `core.ac.uk`, the authors' university;
   - for authors at other agencies (USDA, Natural Resources Canada, ...): the agency's publication site.
3. **Check a candidate** before downloading: read the landing page (WebFetch) when the link is not
   clearly a PDF, and find the PDF link on it. Old repository links often redirect to a new portal's
   home page: then search the new portal for the record.
4. **Download** to a staging folder outside the project, with a plain request:
   ```sh
   mkdir -p "$STAGING"
   curl -sL --max-time 120 -o "$STAGING/<n>.pdf" -A "criba-ref find-pdfs" "<url>"
   file "$STAGING/<n>.pdf"      # must say "PDF document"; an HTML file means a refusal or a login page
   ```
   When you are not sure what the PDF is (a CORE or repository download without a clear title), read
   the start of its first page before recording it:
   ```sh
   <criba-ref repo>/.venv/bin/python -c "import pypdf,sys; print(pypdf.PdfReader(sys.argv[1]).pages[0].extract_text()[:800])" FILE
   ```
   Delete from the staging folder the files that turned out to be something else.
5. **Record it**:
   ```sh
   criba-ref pdfs -c DIR --add "<id>" "$STAGING/<n>.pdf" --url "<url>" --kind published \
     --note "find-pdfs: <where it was>"
   ```
   `--kind` is `published`, `accepted` (the accepted manuscript) or `preprint`; leave it out if unsure.
   `--add` checks that the file is a PDF whose first pages carry the reference's title, copies it into
   the PDF folder, extracts its text, and writes a line in `pdfs.jsonl` with the source `manual`.
   If it answers "title not on the first pages", read the first page of the PDF (or its text file in the PDF folder):
   if it is another paper, drop it; if it is the same work with a changed title (e.g. the preprint), say
   so to the user and use `--force` only if they agree.
6. **Log the result**, found or not, in `DIR/find-pdfs-log.csv` (create it with the header if missing;
   write it as proper CSV, e.g. with Python's `csv` module, so notes with commas are quoted):
   `id,date,result,url,where,note`, where result is `found`, `not found` or `refused` (a copy exists but
   the site refused the download). For `not found`, note briefly what you searched.

## At the end

- Write the list again so it is up to date: `criba-ref pdfs -c DIR --no-lookup --missing DIR/missing-pdfs.csv`
  (`--no-lookup` matters: without it the command first asks all the APIs again, which can take long).
- Report to the user, briefly: how many references you tried, found (with where and which version),
  refused (with the site), and not found; plus anything they should check by hand (preprints with a
  different title, copies behind a site that refused programs, papers only available on request).
- Keep the staging folder (only the PDFs you recorded or report) until the user has seen the report.
