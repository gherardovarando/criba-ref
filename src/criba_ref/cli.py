"""The criba-ref command."""
import argparse
import sys
from importlib import resources
from pathlib import Path

from . import (__version__, abstracts, backends, batch, compare, config, export, pdfs, prompt, readers, report, screen,
               sheet)


def common():
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("-c", "--config", help=f"the project config, or its folder (default: ./{config.CONFIG_NAME})")
    p.add_argument("--backend", choices=config.BACKENDS, help="model back-end (overrides model.backend)")
    p.add_argument("--model", help="model name (overrides model.name)")
    p.add_argument("--model-url", help="Ollama server URL (overrides model.url)")
    p.add_argument("-o", "--output-dir", help="results folder (overrides output.dir), e.g. one per model")
    p.add_argument("-i", "--input", help="input file (overrides input.file)")
    return p


def parser():
    p = argparse.ArgumentParser(prog="criba-ref",
                                description="Screen lists of references (titles and abstracts) with a language model.")
    p.add_argument("--version", action="version", version=f"criba-ref {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = common()
    i = sub.add_parser("init", help=f"write an example {config.CONFIG_NAME} to edit")
    i.add_argument("dir", nargs="?", default=".")
    ck = sub.add_parser("check", parents=[c], help="check the config, read the input and test the model")
    ck.add_argument("--no-model", action="store_true", help="don't call the model")
    pr = sub.add_parser("prompt", parents=[c], help="show what the model gets, or copy the built-in prompt to edit")
    pr.add_argument("action", nargs="?", choices=["show", "copy"], default="show")
    pr.add_argument("--item", help="also show the text sent for this item id (or 'first')")
    pr.add_argument("--schema", action="store_true", help="also show the JSON schema of the answer")
    r = sub.add_parser("run", parents=[c], help="screen the items that have no result yet")
    r.add_argument("-n", "--limit", type=int, help="screen at most N items in this run")
    r.add_argument("--ids", nargs="+", help="only these item ids")
    r.add_argument("--rerun", action="store_true",
                   help="also redo items screened with another prompt, questions or model")
    r.add_argument("--dry-run", action="store_true", help="list what would be screened, call no model")
    b = sub.add_parser("batch", parents=[c], help="screen with the Anthropic Batch API (half price, within 24 h)",
                       description="submit: send the items that `run` would screen as Message Batches. "
                                   "status: show the batches. collect: write the results of the batches that "
                                   "have ended. cancel: stop the batches still running. Needs model.backend = "
                                   "\"anthropic\" and an API key in ANTHROPIC_API_KEY.")
    b.add_argument("action", choices=("submit", "status", "collect", "cancel"))
    b.add_argument("-n", "--limit", type=int, help="submit: send at most N items")
    b.add_argument("--rerun", action="store_true", help="submit: also items screened with another config")
    b.add_argument("--ids", nargs="+", help="submit: only these item ids")
    b.add_argument("--dry-run", action="store_true", help="submit: only count what would be sent")
    e = sub.add_parser("export", parents=[c], help="write the results as CSV, one row per item")
    e.add_argument("-f", "--file", default="-", help="CSV file to write (default: print)")
    sub.add_parser("stats", parents=[c], help="counts per status and per label")
    s = sub.add_parser("sheet", parents=[c], help="write a blinded labelling sheet (CSV) for an expert",
                       description="A CSV with the references and one empty column per question, without any "
                                   "model answer. Fill it in and give it to `compare`.")
    s.add_argument("-f", "--file", required=True, help="the CSV to write (never overwritten)")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--sample", type=int, metavar="N", help="a random sample of N references")
    g.add_argument("--ids", metavar="FILE", help="the references listed in FILE, one id per line")
    s.add_argument("--seed", type=int, default=1, help="seed of the random sample (default 1)")
    s.add_argument("--questions", help="comma-separated question ids (default: all)")
    s.add_argument("--html", action="store_true",
                   help="also write a labelling page (same name, .html) that the expert opens in a browser")
    a = sub.add_parser("abstracts", parents=[c], help="look up missing abstracts and write a filled-in list",
                       description="Look up the references without an abstract in public sources (by DOI, else "
                                   "by a close title match), keep every lookup in the cache (abstracts.cache), "
                                   "and write the list with the abstracts found. Point input.file to that list.")
    a.add_argument("-f", "--file", help="the filled-in list to write (a CSV; a CSV/TSV input keeps its columns)")
    a.add_argument("--sources", help=f"comma-separated, in order (default: abstracts.sources; "
                                     f"any of {', '.join(abstracts.SOURCES)})")
    a.add_argument("--ids", metavar="FILE", help="only the references listed in FILE")
    a.add_argument("-n", "--limit", type=int, help="look up at most N references in this run")
    a.add_argument("--retry", action="store_true", help="also ask again for those not found before")
    a.add_argument("--no-lookup", action="store_true", help="ask nothing, only write the list from the cache")
    a.add_argument("--dry-run", action="store_true", help="list what would be looked up, ask nothing")
    a.add_argument("--force", action="store_true", help="overwrite FILE if it exists")
    pd = sub.add_parser("pdfs", parents=[c], help="download open-access PDFs and their text, for a full-text screening",
                        description="Look for an open-access PDF of each reference (pdfs.sources, best first: the "
                                    "list's own pdf link, OpenAlex, Unpaywall, Semantic Scholar, arXiv, the DOI "
                                    "landing page), check that it is the right paper, keep it with its text in "
                                    "pdfs.dir, and note every lookup in pdfs.cache.")
    pd.add_argument("--decision", metavar="LABELS",
                    help="only the items whose result (in output.dir, or -o) has one of these comma-separated "
                         "labels, e.g. include,maybe")
    pd.add_argument("--question", default="decision", help="the question --decision looks at (default: decision)")
    pd.add_argument("--ids", nargs="+", help="only these item ids")
    pd.add_argument("--ids-file", metavar="FILE", help="only the items listed in FILE, one id per line")
    pd.add_argument("-n", "--limit", type=int, help="fetch at most N items in this run")
    pd.add_argument("--sources", help=f"comma-separated, in order (default: pdfs.sources; any of {', '.join(pdfs.SOURCES)})")
    pd.add_argument("--dir", help="the folder for the PDFs (overrides pdfs.dir)")
    pd.add_argument("--retry", action="store_true", help="also ask again for those not found before")
    pd.add_argument("--dry-run", action="store_true", help="list what would be fetched, ask nothing")
    pd.add_argument("--no-lookup", action="store_true", help="ask nothing; with --missing, only write the list")
    pd.add_argument("--missing", metavar="FILE", help="write a CSV of the selected items still without a PDF")
    pd.add_argument("--add", nargs=2, metavar=("ID", "PDF"), help="record a PDF found by hand for item ID")
    pd.add_argument("--url", default="", help="with --add: where the PDF was found")
    pd.add_argument("--note", default="", help="with --add: a note for the cache")
    pd.add_argument("--kind", choices=["published", "accepted", "preprint"],
                    help="with --add: which version the PDF is (published, accepted manuscript, preprint)")
    pd.add_argument("--force", action="store_true", help="with --add: keep the PDF even if its title check fails")
    pd.add_argument("--text-only", action="store_true", help="only extract the text again from the PDFs kept")
    pd.add_argument("--text-engine", choices=["pypdf", "liteparse", "none"],
                    help="how to extract the text (overrides pdfs.text): pypdf (plain text), liteparse (Markdown), none")
    pd.add_argument("--ocr", action=argparse.BooleanOptionalAction, default=None,
                    help="liteparse: OCR the pages without text (overrides pdfs.ocr)")
    k = sub.add_parser("compare", help="compare screenings: result folders and CSV labels",
                       description="Compare two or more screenings question by question. A source is a results "
                                   "folder or a CSV with an id column and question columns (e.g. a filled-in "
                                   "sheet), as PATH or NAME=PATH.")
    k.add_argument("sources", nargs="+", metavar="SOURCE")
    k.add_argument("-c", "--config", help=f"the project config, or its folder (default: ./{config.CONFIG_NAME})")
    k.add_argument("-r", "--reference", metavar="NAME", help="score the others against this source (e.g. the expert)")
    k.add_argument("--questions", help="comma-separated question ids (default: all label questions)")
    k.add_argument("--ids", metavar="FILE", help="only the references listed in FILE")
    k.add_argument("-o", "--out", metavar="DIR", help="also write the report files into DIR")
    k.add_argument("--formats", default=",".join(report.FORMATS),
                   help=f"with -o: comma-separated, any of {', '.join(report.FORMATS)} (default: all)")
    k.add_argument("--bootstrap", type=int, default=1000, help="bootstrap resamples for kappa intervals (0: none)")
    k.add_argument("--seed", type=int, default=0, help="bootstrap seed (default 0)")
    return p


def load(args):
    over = {"model": {"backend": args.backend, "name": args.model, "url": args.model_url},
            "output": {"dir": args.output_dir}, "input": {"file": args.input}}
    cfg = config.load(args.config, over)
    for key, val in (("output", args.output_dir), ("input", args.input)):  # relative to where you are
        if val:
            cfg[key]["dir" if key == "output" else "file"] = str(Path(val).expanduser().resolve())
    return cfg


def items_of(cfg, warn=True, keep_doi_only=False):
    items, problems = readers.read_items(cfg["input"]["file"], cfg["input"]["format"], cfg["input"]["fields"],
                                         keep_doi_only=keep_doi_only)
    if warn:
        for msg in problems[:20]:
            print(f"warning: {msg}", file=sys.stderr)
        if len(problems) > 20:
            print(f"warning: ... and {len(problems) - 20} more", file=sys.stderr)
    return items, problems


def cmd_init(args):
    d = Path(args.dir)
    d.mkdir(parents=True, exist_ok=True)
    target = d / config.CONFIG_NAME
    if target.exists():
        sys.exit(f"{target} exists already: not overwritten")
    target.write_text(resources.files("criba_ref").joinpath(f"data/{config.CONFIG_NAME}").read_text())
    print(f"wrote {target}: set input.file, prompt.context and the questions, then run `criba-ref check`")


def cmd_check(args):
    cfg = load(args)
    print(f"config: {cfg['_path']}")
    items, problems = items_of(cfg, warn=False)
    no_abs = sum(1 for it in items if not it.abstract)
    no_doi = sum(1 for it in items if not it.doi)
    skipped = f", {len(problems)} records skipped" if problems else ""
    print(f"input: {cfg['input']['file']}: {len(items)} items, {no_abs} without abstract, "
          f"{no_doi} without DOI{skipped}")
    if no_abs:
        print(f"  ({no_abs} without abstract: `criba-ref abstracts` can look them up)")
    for msg in problems[:10]:
        print(f"  {msg}")
    qs = cfg["question"]
    print(f"questions: {', '.join(q['id'] for q in qs)}")
    old = screen.results(cfg, items)
    print(f"results: {cfg['output']['dir']}: {len(old)} of {len(items)} items have one")
    m = cfg["model"]
    if args.no_model:
        return
    probe = readers.Item(id="check", title="A test reference about nothing in particular",
                         abstract="This is a made-up abstract used to check that the model answers.")
    try:
        raw, used, _ = backends.complete(m, prompt.system_prompt(cfg), prompt.item_text(probe, 1000),
                                      prompt.schema(qs))
    except backends.BackendError as e:
        sys.exit(f"model: {m['backend']} {m['name']}: FAILED: {e}")
    _, bad = screen.clean(raw, qs)
    print(f"model: {m['backend']} {used}: answers" + (f", but: {'; '.join(bad)}" if bad else " in the right format"))


def cmd_prompt(args):
    cfg = load(args)
    if args.action == "copy":
        target = Path(cfg["_base"]) / "prompt.md"
        if target.exists():
            sys.exit(f"{target} exists already: not overwritten")
        target.write_text("<!-- Instructions for the model. {context} and {questions} are filled in from "
                          f"{config.CONFIG_NAME}. Set prompt.file = \"prompt.md\" to use this file. -->\n"
                          + prompt.PROMPT)
        print(f"wrote {target}: set prompt.file = \"prompt.md\" in {config.CONFIG_NAME} to use it")
        return
    print(prompt.system_prompt(cfg))
    if args.schema:
        import json
        print("--- answer schema ---")
        print(json.dumps(prompt.schema(cfg["question"]), indent=2))
    if args.item:
        items, _ = items_of(cfg, warn=False)
        it = items[0] if args.item == "first" and items else next((x for x in items if x.id == args.item), None)
        if not it:
            sys.exit(f"no item with id {args.item!r}")
        print(f"--- item {it.id} ---")
        print(prompt.item_text(it, cfg["prompt"]["abstract_chars"]))


def cmd_run(args):
    cfg = load(args)
    items, _ = items_of(cfg)
    if args.ids:
        want = set(args.ids)
        items = [it for it in items if it.id in want]
        missing = want - {it.id for it in items}
        if missing:
            print(f"warning: no item with id {', '.join(sorted(missing))}", file=sys.stderr)
    m = cfg["model"]
    print(f"screening {len(items)} items with {m['backend']} {m['name']} -> {cfg['output']['dir']}", file=sys.stderr)
    st = screen.run(cfg, items, rerun=args.rerun, dry_run=args.dry_run, limit=args.limit)
    counts = ", ".join(f"{k} {v}" for k, v in sorted(st.counts.items())) or "nothing new"
    print(f"done: {counts}; {st.skipped} already screened"
          + (f"; {st.stale} screened with another config, left as they are (use --rerun)" if st.stale else ""),
          file=sys.stderr)
    if st.counts.get("error"):
        sys.exit(1)


def cmd_batch(args):
    cfg = load(args)
    try:
        if args.action == "status":
            rows = batch.status(cfg)
            if not rows:
                print("no batches yet")
            for r in rows:
                state = (f"collected {r['collected']}" if r["collected"] else
                         f"{r['status']}: " + ", ".join(f"{k} {v}" for k, v in r["counts"].items() if v))
                print(f"{r['batch']}  {r['created']}  {r['model']}  {r['requests']} requests  {state}")
            return
        if args.action == "cancel":
            print(f"{batch.cancel(cfg)} batches cancelled")
            return
        items, _ = items_of(cfg)
        if args.action == "collect":
            counts = batch.collect(cfg, items)
            print("written: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "nothing"))
            return
        if args.ids:
            want = set(args.ids)
            items = [it for it in items if it.id in want]
            if want - {it.id for it in items}:
                print(f"warning: no item with id {', '.join(sorted(want - {it.id for it in items}))}", file=sys.stderr)
        m = cfg["model"]
        counts, ids = batch.submit(cfg, items, rerun=args.rerun, limit=args.limit, dry_run=args.dry_run)
        print(f"{m['name']}" + (f", effort {m['effort']}" if m.get("effort") else "") + ": "
              + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in counts.items()))
        if ids:
            print(f"sent {len(ids)} batch(es); check with `criba-ref batch status`, then `criba-ref batch collect`")
    except (batch.BatchError, backends.BackendError) as e:
        sys.exit(f"error: {e}")
    except Exception as e:  # errors of the anthropic SDK (key, network, HTTP status)
        if type(e).__module__.split(".")[0] == "anthropic":
            sys.exit(f"error: Anthropic API: {e}")
        raise


def cmd_export(args):
    cfg = load(args)
    items, _ = items_of(cfg, warn=False)
    text = export.to_csv(cfg, screen.results(cfg, items))
    if args.file == "-":
        sys.stdout.write(text)
    else:
        Path(args.file).write_text(text)
        print(f"wrote {args.file}", file=sys.stderr)


def cmd_stats(args):
    cfg = load(args)
    items, _ = items_of(cfg, warn=False)
    res = screen.results(cfg, items)
    print(f"{len(items)} items in the input")
    print(export.stats(cfg, res))


def read_ids(path):
    return [l.strip() for l in Path(path).read_text().splitlines() if l.strip() and not l.startswith("#")]


def pick_questions(cfg, spec):
    if not spec:
        return cfg["question"]
    want = [x.strip() for x in spec.split(",") if x.strip()]
    qmap = {q["id"]: q for q in cfg["question"]}
    unknown = [x for x in want if x not in qmap]
    if unknown:
        raise config.ConfigError(f"no question {', '.join(unknown)}")
    return [qmap[x] for x in want]


def cmd_sheet(args):
    cfg = load(args)
    items, _ = items_of(cfg, warn=False)
    chosen, missing = sheet.choose(items, args.sample, args.seed, read_ids(args.ids) if args.ids else None)
    if missing:
        print(f"warning: {len(missing)} ids not in the input: {', '.join(missing[:5])}", file=sys.stderr)
    qs = pick_questions(cfg, args.questions)
    info = {"config": cfg["_path"], "input": cfg["input"]["file"],
            "selection": (f"random sample of {args.sample}, seed {args.seed}" if args.sample else
                          f"ids from {args.ids}" if args.ids else "all")}
    page = Path(args.file).with_suffix(".html") if args.html else None
    if page:
        info["html"] = str(page)
    try:
        side = sheet.write(args.file, chosen, qs, info)
        if page:
            sheet.write_html(page, Path(args.file).stem, chosen, qs, cfg["prompt"]["context"], info)
    except FileExistsError as e:
        sys.exit(f"error: {e}")
    print(f"wrote {args.file}: {len(chosen)} references, questions {', '.join(q['id'] for q in qs)} "
          f"(how it was made: {side})", file=sys.stderr)
    if page:
        print(f"wrote {page}: open it in a browser; its Download CSV gives a sheet that compare reads", file=sys.stderr)


def cmd_abstracts(args):
    cfg = load(args)
    opts = dict(cfg["abstracts"])
    if args.sources:
        opts["sources"] = [x.strip() for x in args.sources.split(",") if x.strip()]
        bad = set(opts["sources"]) - set(abstracts.SOURCES)
        if bad:
            sys.exit(f"error: unknown source(s) {', '.join(sorted(bad))}")
    out = Path(args.file).resolve() if args.file else None
    if out and out == Path(cfg["input"]["file"]).resolve():
        sys.exit("error: --file is the input file: write the filled-in list to another file")
    if out and out.exists() and not args.force and not args.dry_run:
        sys.exit(f"error: {out} exists already (use --force to overwrite)")
    items, _ = items_of(cfg)
    missing = sum(1 for it in items if not it.abstract)
    print(f"{len(items)} items, {missing} without abstract; cache {opts['cache']}", file=sys.stderr)
    if not args.no_lookup:
        ids = set(read_ids(args.ids)) if args.ids else None
        asked, found = abstracts.run(items, opts["cache"], opts, ids=ids, limit=args.limit, retry=args.retry,
                                     dry_run=args.dry_run)
        if not args.dry_run:
            print(f"looked up {asked}, found {found}", file=sys.stderr)
    if out and not args.dry_run:
        rows, filled = abstracts.fill(cfg["input"]["file"], cfg["input"]["format"], cfg["input"]["fields"],
                                      opts["cache"], out)
        print(f"wrote {out}: {rows} rows, {filled} abstracts filled in, {missing - filled} still missing. "
              f"Set input.file to it to screen with these abstracts.", file=sys.stderr)


def cmd_pdfs(args):
    cfg = load(args)
    opts = dict(cfg["pdfs"])
    if args.dir:
        opts["dir"] = str(Path(args.dir).expanduser().resolve())
    if args.sources:
        opts["sources"] = [x.strip() for x in args.sources.split(",") if x.strip()]
        bad = set(opts["sources"]) - set(pdfs.SOURCES)
        if bad:
            sys.exit(f"error: unknown source(s) {', '.join(sorted(bad))}")
    if args.text_engine:
        opts["text"] = "" if args.text_engine == "none" else args.text_engine
    if args.ocr is not None:
        opts["ocr"] = args.ocr
    engine = pdfs.engine_of(opts)
    why = pdfs.engine_ready(engine) if engine else None
    if why:
        sys.exit(f"error: text engine: {why}, or set pdfs.text to another engine")
    if "unpaywall" in opts["sources"] and not opts["mailto"]:
        opts["sources"] = [x for x in opts["sources"] if x != "unpaywall"]  # it needs a contact address
        print("note: unpaywall skipped: it needs a contact address; set pdfs.mailto to use it (recommended)",
              file=sys.stderr)
    items, _ = items_of(cfg, keep_doi_only=True)
    if args.add:
        it = next((x for x in items if x.id == args.add[0]), None)
        if it is None:
            sys.exit(f"error: no item with id {args.add[0]!r}")
        if not Path(args.add[1]).is_file():
            sys.exit(f"error: no file {args.add[1]}")
        kind = {"published": "publishedVersion", "accepted": "acceptedVersion", "preprint": "submittedVersion"}
        rec, why = pdfs.add_manual(it, args.add[1], opts, url=args.url, note=args.note, force=args.force,
                                   version=kind.get(args.kind, ""))
        if rec is None:
            sys.exit(f"error: {args.add[1]}: {why}" + (" (use --force to keep it anyway)" if why.startswith("title") else ""))
        print(f"kept {opts['dir']}/{rec['file']} for {it.id} (title check {rec.get('title_check')})", file=sys.stderr)
        return
    want = set(args.ids or []) | set(read_ids(args.ids_file) if args.ids_file else [])
    if want:
        items = [it for it in items if it.id in want]
        if want - {it.id for it in items}:
            print(f"warning: no item with id {', '.join(sorted(want - {it.id for it in items}))}", file=sys.stderr)
    if args.decision:
        labels = [x.strip() for x in args.decision.split(",") if x.strip()]
        items = pdfs.select_by_label(cfg, items, args.question, labels)
        print(f"{len(items)} items with {args.question} {' or '.join(labels)} in {cfg['output']['dir']}",
              file=sys.stderr)
    if args.text_only:
        if not engine:
            sys.exit("error: --text-only needs a text engine (pdfs.text or --text-engine)")
        print(f"text extracted again with {engine} from {pdfs.text_again(items, opts)} PDFs", file=sys.stderr)
        return
    print(f"{len(items)} items; sources {', '.join(opts['sources'])}; text {engine or 'none'}"
          + (" with OCR" if engine == "liteparse" and opts.get("ocr") else "")
          + f"; PDFs in {opts['dir']}; cache {opts['cache']}", file=sys.stderr)
    if not args.no_lookup:
        asked, found = pdfs.run(items, opts, limit=args.limit, retry=args.retry, dry_run=args.dry_run)
        if not args.dry_run:
            print(f"looked for {asked}, found {found}", file=sys.stderr)
    if args.missing:
        n = pdfs.write_missing(items, opts, args.missing)
        print(f"wrote {args.missing}: {n} items without a PDF", file=sys.stderr)


def cmd_compare(args):
    cfg = config.load(args.config)
    qids = [q["id"] for q in pick_questions(cfg, args.questions)] if args.questions else None
    rep = compare.build(cfg, args.sources, args.reference, qids, read_ids(args.ids) if args.ids else None,
                        args.bootstrap, args.seed, command="criba-ref " + " ".join(sys.argv[1:]))
    print(report.text(rep))
    if args.out:
        formats = [f.strip() for f in args.formats.split(",") if f.strip()]
        bad = set(formats) - set(report.FORMATS)
        if bad:
            sys.exit(f"error: unknown format(s) {', '.join(sorted(bad))}")
        files = report.write(rep, args.out, formats)
        print(f"wrote {len(files)} files to {args.out}", file=sys.stderr)


COMMANDS = {"init": cmd_init, "check": cmd_check, "prompt": cmd_prompt, "run": cmd_run, "export": cmd_export,
            "stats": cmd_stats, "sheet": cmd_sheet, "compare": cmd_compare,
            "abstracts": cmd_abstracts, "batch": cmd_batch, "pdfs": cmd_pdfs}


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        COMMANDS[args.cmd](args)
    except (config.ConfigError, readers.InputError) as e:
        sys.exit(f"error: {e}")
    except KeyboardInterrupt:
        sys.exit("interrupted: the items screened so far are saved; run again to go on")


if __name__ == "__main__":
    main()
