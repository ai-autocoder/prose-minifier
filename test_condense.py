import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import condense as c

sys.stdout.reconfigure(encoding="utf-8")
SAMPLES = os.environ.get("EPUB_SAMPLES")
EXAMPLES = Path(__file__).with_name("examples")


def sample_books():
    """The books in examples/, or all in EPUB_SAMPLES, or only number EPUB_ONLY, so that books can be tested side by side."""
    books = sorted(Path(SAMPLES).glob("*.epub") if SAMPLES else (x for x in EXAMPLES.glob("*/*.epub") if "(condensed)" not in x.name))
    return books[int(os.environ["EPUB_ONLY"]):][:1] if "EPUB_ONLY" in os.environ else books


def make_epub(path, files, toc, nav=False, extra={}):
    """files: name -> body HTML. toc: (depth, label, 'file#anchor') with plain, unencoded paths."""
    from xml.sax.saxutils import escape, quoteattr
    link = lambda t: quoteattr(quote(t, safe="/#"))
    names = list(files)
    items = "".join(f'<item id="f{i}" href={link(n)} media-type="application/xhtml+xml"/>' for i, n in enumerate(names))
    items += "".join(f'<item id="x{i}" href={link(n)} media-type="image/png"/>' for i, n in enumerate(extra) if "/" not in n)
    if nav:
        items += '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
    spine = "".join(f'<itemref idref="f{i}"/>' for i in range(len(names)))
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="uid">urn:isbn:123</dc:identifier>'
           '<dc:title>A Book</dc:title><dc:language>en</dc:language></metadata>'
           f'<manifest>{items}<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/></manifest>'
           f'<spine toc="ncx">{spine}</spine></package>')

    def nest(render, wrap):
        out, stack = "", []
        for d, label, target in toc:
            while stack and stack[-1] >= d:
                out += wrap[1]
                stack.pop()
            out += render(label, target)
            stack.append(d)
        return out + wrap[1] * len(stack)

    points = nest(lambda l, t: f'<navPoint id="n"><navLabel><text>{escape(l)}</text></navLabel><content src={link(t)}/>',
                  ("", "</navPoint>"))
    ncx = ('<?xml version="1.0"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head>'
           f'<meta name="dtb:uid" content="urn:isbn:123"/></head><navMap>{points}</navMap></ncx>')
    page = ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n<html xmlns="http://www.w3.org/1999/xhtml" '
            'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>t</title></head><body>{}</body></html>')
    with zipfile.ZipFile(path, "w") as z:
        add = lambda name, data: z.writestr(zipfile.ZipInfo(name), data)  # a fixed date: the same book is the same file
        add("mimetype", "application/epub+zip")
        add("META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles>'
            '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        add("OEBPS/content.opf", opf)
        add("OEBPS/toc.ncx", ncx)
        if nav:
            flat = "".join(f"<li><a href={link(t)}>{escape(l)}</a></li>" for _, l, t in toc)
            add("OEBPS/nav.xhtml", page.format(f'<nav epub:type="toc"><ol>{flat}</ol></nav>'))
        for n, body in files.items():
            add("OEBPS/" + n, page.format(body))
        for n, data in extra.items():
            add(n if "/" in n else "OEBPS/" + n, data)
    return Path(path)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def epub(self, files, toc=None, name="book.epub", **kw):
        if isinstance(files, str):
            files = {"a.xhtml": files}
        if toc is None:
            toc = [(0, f"Chapter {i}", n) for i, n in enumerate(files, 1)]
        return make_epub(self.dir / name, files, toc, **kw)

    def load(self, files, toc=None, **kw):
        return c.load_book(self.epub(files, toc, **kw))

    def work(self, files=None, toc=None, name="A Book, 2nd ed.epub", **kw):
        files = files or {"a.xhtml": "<h1>One</h1><p>Text *x*</p>", "b.xhtml": "<p>two</p>"}
        return c.extract(self.epub(files, toc, name=name, **kw), self.dir / "work")

    def build(self, work):
        return c.load_book(c.build(work, self.dir / "out"))

    def condense(self, files, marks, drafts, toc=None, roles={}, **kw):
        """Marks as {"0001": "P"}, drafts as {"0001+0002": "text"}, both for the first chapter. The rest is kept."""
        work = self.work(files, toc, **kw)
        rows = [r.split("\t") for r in (work / "chapters.tsv").read_text("utf-8").splitlines()]
        for r in rows[1:]:
            r[1] = "keep" if r[1] == "main" else r[1]
        rows = [[r[0], roles.get(r[0], r[1]), *r[2:]] for r in rows]
        (work / "chapters.tsv").write_text("".join("\t".join(r) + "\n" for r in rows), "utf-8")
        (work / "marks/c01-01.txt").write_text("".join(f"c01.{i} {m} said\n" for i, m in marks.items()), "utf-8")
        (work / "drafts/c01-01.txt").write_text("".join(f"[c01.{i}] {x}\n" for i, x in drafts.items()), "utf-8")
        return work


def texts(book):
    return [b.text for ch in book.chapters for b in ch.blocks]


def contents(path):
    """Every file in an EPUB, without the identifier: build makes a new one each time."""
    with zipfile.ZipFile(path) as z:
        return {n: re.sub(rb"urn:uuid:[0-9a-f-]{36}", b"urn:uuid:", z.read(n)) for n in z.namelist()}


def titles(book):
    return [ch.title for ch in book.chapters]


class ReadBook(Case):
    def test_text_in_div_is_a_block(self):
        self.assertEqual(texts(self.load("<div>Rain fell all day.</div><p>One</p>")), ["Rain fell all day.", "One"])

    def test_loose_text_beside_blocks(self):
        self.assertEqual(texts(self.load("<div>Loose <i>bit</i><p>One</p>tail</div>")), ["Loose *bit*", "One", "tail"])

    def test_numbers(self):
        book = self.load({"a.xhtml": "<p>a</p><p>b</p>", "b.xhtml": "<p>c</p>"})
        self.assertEqual([b.id for ch in book.chapters for b in ch.blocks], ["c01.0001", "c01.0002", "c02.0001"])

    def test_kinds(self):
        book = self.load('<p>x</p><div><img src="i.png" alt=""/></div><table><tr><td>a</td><td>b</td></tr></table>')
        self.assertEqual([b.kind for b in book.chapters[0].blocks], ["text", "image", "table"])
        self.assertEqual(texts(book)[1:], ["{img:1}", "a | b"])

    def test_inline_markup(self):
        book = self.load('<p>5 * 3 <i>a</i><i>b</i> <b><i>c</i></b> 10<sup>2</sup> H<sub>2</sub>O one<br/>two '
                         '<a href="http://x.org">site</a> <span class="s">plain</span></p>')
        self.assertEqual(texts(book), [r"5 \* 3 *ab* ***c*** 10{sup:2} H{sub:2}O one{br}two [site]{link:1} plain"])

    def test_part_children_are_chapters(self):
        book = self.load({n + ".xhtml": f"<p>{n}</p>" for n in "abc"},
                         [(0, "Part I", "a.xhtml"), (1, "1. Intro", "b.xhtml"), (1, "2. More", "c.xhtml")])
        self.assertEqual(titles(book), ["Part I", "1. Intro", "2. More"])

    def test_section_children_are_not(self):
        book = self.load({n + ".xhtml": f"<p>{n}</p>" for n in "abc"},
                         [(0, "1. Start Here", "a.xhtml"), (1, "A Closer Look", "b.xhtml"), (0, "2. Next", "c.xhtml")])
        self.assertEqual(titles(book), ["1. Start Here", "2. Next"])
        self.assertEqual(len(book.chapters[0].blocks), 2)

    def test_single_root_entry(self):
        book = self.load({"a.xhtml": "<p>a</p>", "b.xhtml": "<p>b</p>"},
                         [(0, "The Book", "a.xhtml"), (1, "One", "a.xhtml"), (1, "Two", "b.xhtml")])
        self.assertEqual(titles(book), ["One", "Two"])

    def test_two_chapters_in_one_file(self):
        book = self.load('<h1 id="one">One</h1><p>x</p><a id="two"/><h1>Two</h1><p>y</p>',
                         [(0, "One", "a.xhtml#one"), (0, "Two", "a.xhtml#two")])
        self.assertEqual([[b.text for b in ch.blocks] for ch in book.chapters], [["One", "x"], ["Two", "y"]])

    def test_no_contents(self):
        book = self.load({"a.xhtml": "<h1>First</h1><p>x</p>", "b.xhtml": "<p>y</p>"}, [])
        self.assertEqual(titles(book), ["First", "b.xhtml"])

    def test_files_before_first_entry_and_after(self):
        book = self.load({n + ".xhtml": f"<p>{n}</p>" for n in "abc"}, [(0, "One", "b.xhtml")])
        self.assertEqual([(ch.title, ch.role, len(ch.blocks)) for ch in book.chapters],
                         [("Front matter", "keep", 1), ("One", "main", 2)])

    def test_roles(self):
        want = {"References": "drop", "Bibliography": "drop", "Also by Jane Doe": "drop", "Other Books": "drop",
                "Index": "index", "INDEX.": "index", "Copyright Page": "keep", "Cover": "keep", "Contents": "keep", "Acknowledgments": "keep",
                "About the Author": "keep", "Praise for THIS BOOK": "keep", "Notes": "keep", "DETAILED CONTENTS.": "keep",
                "List of Illustrations": "keep", "THE FULL PROJECT GUTENBERG\u2122 LICENSE": "keep", "Introduction": "main",
                "Notes on Listening": "main", "Appendix A Outline": "main", "The Index Finger": "main"}
        self.assertEqual({t: c.suggest_role(t) for t in want}, want)

    def test_note_needs_a_link_back(self):
        book = self.load({
            "a.xhtml": '<p>See <a href="b.xhtml#ch">4</a>.</p><p>Said so.<a id="r1" href="#n1">*1</a></p>'
                       '<p>More.<sup><a id="r2" href="#n2">2</a></sup></p>'
                       '<p id="n1"><a href="#r1">*1</a> A source.</p><div id="n2"><p><a href="#r2">2</a> B</p><p>B2</p></div>',
            "b.xhtml": '<h1 id="ch">Four</h1>'})
        self.assertEqual(texts(book)[:3], ["See [4]{link:1}.", "Said so.{note:1}", "More.{note:2}"])
        self.assertEqual([b.kind for b in book.chapters[0].blocks], ["text"] * 3 + ["note"] * 3)
        self.assertEqual([b.id for b in book.notes[2]], ["c01.0005", "c01.0006"])

    def test_entities(self):
        self.assertEqual(texts(self.load("<p>a&nbsp;b &amp; c&hellip;</p>")), ["a\u00a0b & c\u2026"])

    def test_words(self):
        self.assertEqual(c.words(r"Three *plain* words{note:1} [a link]{link:2} 10{sup:2} {img:1}"), 6)

    def test_drm_stops(self):
        enc = b'<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><EncryptedData><EncryptionMethod Algorithm="%s"/></EncryptedData></encryption>'
        for extra in ({"META-INF/rights.xml": b"<r/>"}, {"META-INF/encryption.xml": enc % b"http://www.w3.org/2001/04/xmlenc#aes128-cbc"}):
            with self.assertRaisesRegex(c.BookError, "protected"):
                self.load("<p>x</p>", extra=extra)
        self.load("<p>x</p>", extra={"META-INF/encryption.xml": enc % b"http://www.idpf.org/2008/embedding"})

    def test_not_an_epub(self):
        (self.dir / "x.epub").write_text("hello")
        with self.assertRaises(c.BookError):
            c.load_book(self.dir / "x.epub")

    def test_real_books_lose_nothing(self):
        for f in sample_books():
            with self.subTest(f.name[:30]):
                book = c.load_book(f)
                print(f"\n{f.name[:40]}: {sum(c.words(t) for t in texts(book))} words, {len(book.notes)} notes")
                for ch in book.chapters:
                    print(f"  {ch.id} {ch.role:5} {sum(c.words(b.text) for b in ch.blocks):6} {ch.title[:60]}")


class Repository(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git") and Path(__file__).with_name(".git").exists(), "not a git checkout")
    def test_only_examples_may_hold_books(self):
        def ignored(path):
            return subprocess.run(["git", "check-ignore", "-q", "--no-index", path], cwd=Path(__file__).parent).returncode == 0
        for path in ("book.epub", "samples/book.epub", "work/book/book.json", "output/book.epub", "trial/book.epub", "sub/work/a.txt"):
            self.assertTrue(ignored(path), path)
        for path in ("examples/book/book.epub", "examples/book/work/book.json", "examples/book/work/drafts/c01-01.txt"):
            self.assertFalse(ignored(path), path)


def para(n, word="word"):
    return "<p>" + " ".join([word] * n) + "</p>"


class Extract(Case):
    def chunks(self, body):
        return c.make_chunks(self.load(body).chapters[0])

    def test_chunk_limits(self):
        body = "".join(para(100, f"w{i}") for i in range(120))
        parts = self.chunks(body)
        self.assertEqual(len(parts), 3)
        self.assertLessEqual(max(sum(c.words(b.text) for b in p) for p in parts), 5000)
        self.assertEqual([b.id for p in parts for b in p], [f"c01.{i:04}" for i in range(1, 121)])

    def test_cut_prefers_heading(self):
        parts = self.chunks(para(100) * 43 + "<h2>Next</h2>" + para(100) * 36 + para(99))
        self.assertEqual([len(p) for p in parts], [43, 38])
        self.assertEqual(parts[1][0].text, "Next")

    def test_heading_is_never_left_at_the_end(self):
        parts = self.chunks(para(100) * 39 + "<h2>Next</h2>" + para(1000) + para(100) * 30 + para(99))
        self.assertEqual(parts[1][0].text, "Next")

    def test_short_chapter_is_one_chunk(self):
        self.assertEqual(len(self.chunks(para(100) * 49)), 1)

    def test_huge_block_stands_alone(self):
        parts = self.chunks(para(100) * 30 + para(7000) + para(100) * 30)
        self.assertEqual([len(p) for p in parts if any(c.words(b.text) == 7000 for b in p)], [1])

    def test_notes_are_left_out(self):
        parts = self.chunks('<p>x<a id="r" href="#n">1</a></p><p id="n"><a href="#r">1</a> note</p>')
        self.assertEqual([b.id for b in parts[0]], ["c01.0001"])

    def test_extract_writes_files(self):
        work = self.work()
        self.assertEqual(work.name, "a-book-2nd-ed")
        self.assertEqual((work / "chunks/c01-01.txt").read_text("utf-8"), "c01.0001 One\nc01.0002 Text \\*x\\*\n")
        self.assertEqual((work / "chapters.tsv").read_text("utf-8"), "c01\tmain\t3\tChapter 1\nc02\tmain\t1\tChapter 2\n")
        self.assertEqual(c.main_chunks(work), {"c01-01": ["c01.0001", "c01.0002"], "c02-01": ["c02.0001"]})

    def test_extract_twice_keeps_work(self):
        work = self.work()
        (work / "marks/c01-01.txt").write_text("mine", "utf-8")
        roles = work / "chapters.tsv"
        roles.write_text(roles.read_text("utf-8").replace("c02\tmain", "c02\tkeep"), "utf-8")
        before = roles.read_text("utf-8")
        c.extract(self.dir / "A Book, 2nd ed.epub", self.dir / "work")
        self.assertEqual(((work / "marks/c01-01.txt").read_text("utf-8"), roles.read_text("utf-8")), ("mine", before))

    def test_changed_source_stops(self):
        work = self.work()
        with self.assertRaisesRegex(c.BookError, "a-book-2nd-ed"):
            self.work({"a.xhtml": "<p>different</p>"})
        with self.assertRaisesRegex(c.BookError, "changed"):
            c.open_work(work)
        (self.dir / "A Book, 2nd ed.epub").unlink()
        with self.assertRaisesRegex(c.BookError, "not found"):
            c.open_work(work)

    def test_source_is_relative_to_the_work_folder(self):
        work = self.work()
        self.assertEqual(c.read_info(work)["source"], "../../A Book, 2nd ed.epub")
        moved = self.dir / "elsewhere"
        moved.mkdir()
        shutil.move(self.dir / "work", moved / "work")
        shutil.move(self.dir / "A Book, 2nd ed.epub", moved)
        self.assertEqual(len(c.open_work(moved / "work/a-book-2nd-ed").chapters), 2)

    def test_absolute_source_still_works(self):
        with mock.patch("os.path.relpath", side_effect=ValueError):  # Windows: the book is on another drive
            work = self.work()
        self.assertTrue(Path(c.read_info(work)["source"]).is_absolute())
        self.assertEqual(len(c.open_work(work).chapters), 2)

    def test_role_edit_applies(self):
        work = self.work()
        roles = work / "chapters.tsv"
        roles.write_text(roles.read_text("utf-8").replace("c02\tmain", "c02\tkeep"), "utf-8")
        self.assertEqual(list(c.main_chunks(work)), ["c01-01"])
        self.assertEqual([ch.role for ch in c.open_work(work).chapters], ["main", "keep"])
        roles.write_text("c01\tmian\t3\tx\n", "utf-8")
        with self.assertRaisesRegex(c.BookError, "mian"):
            c.main_chunks(work)
        roles.write_text("c01 main 3 x\n", "utf-8")
        with self.assertRaisesRegex(c.BookError, "line 1.*tabs"):
            c.main_chunks(work)

    def test_nothing_to_condense(self):
        work = self.work()
        roles = work / "chapters.tsv"
        roles.write_text(roles.read_text("utf-8").replace("\tmain", "\tkeep"), "utf-8")
        with self.assertRaisesRegex(c.BookError, "nothing to condense"):
            c.check_marks(work)

    def test_damaged_book_file(self):
        work = self.work()
        for damaged in ("{", "[]", "{}"):
            (work / "book.json").write_text(damaged, "utf-8")
            with self.assertRaisesRegex(c.BookError, "missing or damaged"):
                c.open_work(work)

    def test_real_books_chunk(self):
        for f in sample_books():
            for ch in c.load_book(f).chapters:
                for part in c.make_chunks(ch):
                    self.assertTrue(sum(c.words(b.text) for b in part) <= 5000 or len(part) == 1, (f.name, ch.title))


def identity(work):
    """Mark everything as a point and use the original text as the draft, so the book must come back unchanged."""
    blocks = {b.id: b for b in c.open_work(work).blocks}
    for chunk, ids in c.main_chunks(work).items():
        c.write(work / f"marks/{chunk}.txt", "".join(f"{i} P said\n" for i in ids))
        c.write(work / f"drafts/{chunk}.txt", "".join(f"[{i}] {blocks[i].text}\n" for i in ids if blocks[i].kind == "text"))


def broken_links(book):
    bad = []
    for name, tree in book.trees.items():
        for a in tree.iter():
            to = c.resolve(name, a.get("href")) if c.tag(a) == "a" and a.get("href") else None
            if to and (to[0] not in book.raw or (to[1] and to[0] in book.trees and to not in book.ids)):
                bad.append((name, a.get("href")))
    for _, label, target in book.toc:
        file, _, anchor = target.partition("#")
        if file not in book.raw or (anchor and (file, anchor) not in book.ids):
            bad.append((label, target))
    return bad


class Build(Case):
    def test_reading_drafts(self):
        f = self.dir / "d.txt"
        f.write_text("[c08.0015+0016+c08.0018] Some [text] here\n\n[c08.0020] More\n", "utf-8")
        self.assertEqual(c.read_drafts(f), [c.Draft(["c08.0015", "c08.0016", "c08.0018"], "Some [text] here"), c.Draft(["c08.0020"], "More")])
        f.write_text("[c08.0015] ok\nno number\n", "utf-8")
        with self.assertRaisesRegex(c.BookError, "d.txt line 2"):
            c.read_drafts(f)

    def test_identity_build_keeps_text(self):
        work = self.work({"a.xhtml": "<h1>One</h1><p>a <b>b</b></p><ul><li>c</li><li>d</li></ul>", "b.xhtml": "<p>two</p>"})
        identity(work)
        self.assertEqual(texts(self.build(work)), ["One", "a **b**", "c", "d", "two"])

    def test_special_characters(self):
        html = ('<p>5 * 3 &lt; 20 &amp; {x} \\ 10<sup>2</sup> <i>a</i><b>b</b><b><i>c</i></b> [see <a href="b.xhtml">[the] <i>end</i></a>]'
                '<br/>new\u00a0line<img src="i.png" alt=""/></p>')
        work = self.work({"a.xhtml": html, "b.xhtml": "<p>x</p>"})
        before = texts(c.open_work(work))
        identity(work)
        book = self.build(work)
        self.assertEqual(texts(book), before)
        p = book.chapters[0].blocks[0].el
        self.assertEqual("".join(p.itertext()), "5 * 3 < 20 & {x} \\ 102 abc [see [the] end]new\u00a0line")
        self.assertEqual([c.tag(e) for e in p.iter()], ["p", "sup", "i", "b", "b", "i", "a", "i", "br", "img"])

    def test_merge_and_drop(self):
        work = self.condense('<p class="first">a</p><p>b</p><div class="box"><p>c</p></div><p>d</p>',
                             {"0001": "P", "0002": "P", "0003": "F", "0004": "P"}, {"0001+0002": "X *y*", "0004": "D"})
        book = self.build(work)
        els = [b.el for b in book.blocks]
        self.assertEqual([(e.get("class"), "".join(e.itertext())) for e in els], [("first", "X y"), (None, "D")])
        self.assertNotIn(b"box", book.raw["OEBPS/a.xhtml"])

    def test_wrapping_span_keeps_its_style(self):
        work = self.condense('<p><span class="big">old <i class="it">x</i></span></p>', {"0001": "P"}, {"0001": "new *y*"})
        self.assertIn(b'<p><span class="big">new <i class="it">y</i></span></p>', self.build(work).raw["OEBPS/a.xhtml"])

    def test_unchanged_caption_keeps_its_markup(self):
        caption = '<p><img src="fig1.png" alt="Fig. 1." aria-labelledby="caption1"/><br/> <span class="caption" id="caption1">Fig. 1.</span></p>'
        work = self.work({"a.xhtml": caption + "<p>Wind, wind, wind.</p>"}, name="caption.epub", extra={"fig1.png": b"png"})
        c.write(work / "marks/c01-01.txt", "c01.0001 E figure\nc01.0002 P wind")
        text = c.open_work(work).blocks[0].text
        c.write(work / "drafts/c01-01.txt", f"[c01.0001] {text}\n[c01.0002] Wind.")
        page = self.build(work).raw["OEBPS/a.xhtml"].decode("utf-8")
        self.assertIn('<span class="caption" id="caption1">Fig. 1.</span>', page)
        self.assertIn("<p>Wind.</p>", page)

    def test_headings_images_and_tables_are_carried(self):
        body = '<h1>T</h1><p>x</p><div><img src="i.png" alt=""/></div><div><img src="j.png" alt=""/></div><table><tr><td>q</td></tr></table>'
        work = self.condense(body, {"0001": "H", "0002": "P", "0003": "E", "0004": "F", "0005": "P"}, {"0002": "y"})
        book = self.build(work)
        self.assertEqual([(b.kind, b.text) for b in book.blocks], [("text", "T"), ("text", "y"), ("image", "{img:1}"), ("table", "q")])
        self.assertIn(b"i.png", book.raw["OEBPS/a.xhtml"])

    def test_anchor_moves(self):
        work = self.condense({"a.xhtml": '<p>a</p><p>b <a id="mid"/>c</p><p id="gone">d</p><p>e</p>',
                              "b.xhtml": '<p><a href="a.xhtml#gone">x</a> <a href="a.xhtml#mid">y</a></p>'},
                             {"0001": "P", "0002": "P", "0003": "F", "0004": "P"}, {"0001+0002": "A", "0004": "E"})
        book = self.build(work)
        self.assertEqual([book.owner[book.ids["OEBPS/a.xhtml", i]].text for i in ("mid", "gone")], ["A", "E"])
        self.assertEqual(broken_links(book), [])

    def test_anchor_moves_to_another_file(self):
        work = self.condense({"a.xhtml": "<p>a</p>", "a2.xhtml": '<p id="gone">b</p>', "a3.xhtml": "<p>c</p>",
                              "b.xhtml": '<p><a href="a2.xhtml#gone">x</a> <a href="a2.xhtml">y</a></p>'},
                             {"0001": "P", "0002": "F", "0003": "P"}, {"0001": "A", "0003": "C"},
                             toc=[(0, "One", "a.xhtml"), (1, "Sub", "a2.xhtml"), (0, "Two", "b.xhtml")])
        book = self.build(work)
        self.assertNotIn("OEBPS/a2.xhtml", book.raw)
        self.assertEqual(broken_links(book), [])
        self.assertEqual([t.partition("#")[0] for _, _, t in book.toc], ["OEBPS/a.xhtml", "OEBPS/a3.xhtml", "OEBPS/b.xhtml"])

    def test_encoded_names(self):
        name = "Chapter 1\u00e9.xhtml"
        work = self.condense({name: '<p>a</p><p id="s">b</p>', "b.xhtml": '<p><a href="Chapter%201%C3%A9.xhtml#s">x</a></p>'},
                             {"0001": "P", "0002": "P"}, {"0001+0002": "A"},
                             toc=[(0, "One", name), (1, "Sub", name + "#s"), (0, "Two", "b.xhtml")])
        book = self.build(work)
        self.assertEqual(broken_links(book), [])
        self.assertIn(("OEBPS/" + name, "s"), book.ids)

    def test_note_follows_marker(self):
        body = ('<p>a<a id="r1" href="#n1">1</a></p><p>b<a id="r2" href="#n2">2</a></p>'
                '<p id="n1"><a href="#r1">1</a> first</p><p id="n2"><a href="#r2">2</a> second</p>')
        work = self.condense(body, {"0001": "P", "0002": "P"}, {"0001": "a", "0002": "b{note:2}"})
        book = self.build(work)
        self.assertEqual([b.kind for b in book.blocks], ["text", "text", "note"])
        self.assertIn("second", book.blocks[2].text)
        self.assertEqual(broken_links(book), [])

    def test_dropped_chapter(self):
        for nav in (False, True):
            work = self.condense({"a.xhtml": '<p>As <a href="r.xhtml#smith">Smith</a> said</p>', "r.xhtml": '<p id="smith">Smith 2001</p>'},
                                 {"0001": "P"}, {"0001": "As [Smith]{link:1} said"},
                                 toc=[(0, "One", "a.xhtml"), (0, "References", "r.xhtml")], nav=nav, name=f"n{nav}.epub")
            book = self.build(work)
            self.assertEqual((texts(book), titles(book)), (["As Smith said"], ["One"]))
            for name, data in book.raw.items():
                self.assertNotIn(b"r.xhtml", data, name)

    def test_uncovered_point_is_kept_whole(self):
        work = self.condense("<p>a</p><p>b <i>i</i></p><p>c</p><p>d</p>", {"0001": "P", "0002": "P", "0003": "F", "0004": "E"}, {"0001": "A"})
        c.write(work / "plan.txt", "# notes\nREPEAT c01.0004 c01.0001\n")
        self.assertEqual(texts(self.build(work)), ["A", "b *i*"])
        self.assertIn("c01-01\tbuild\tKEPT\tc01.0002", (work / "log.tsv").read_text("utf-8"))

    def test_title_and_identifier(self):
        font = b'<encryption xmlns="x"><EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/></encryption>'
        for extra, same in (({}, False), ({"META-INF/encryption.xml": font}, True)):
            work = self.condense("<p>a</p>", {"0001": "P"}, {"0001": "A"}, extra=extra, name=f"b{same}.epub")
            book = self.build(work)
            opf, ncx = book.raw["OEBPS/content.opf"].decode(), book.raw["OEBPS/toc.ncx"].decode()
            self.assertIn("<dc:title>A Book (condensed)</dc:title>", opf)
            uid = re.search(r'<dc:identifier id="uid">(.*?)<', opf)[1]
            self.assertEqual(uid == "urn:isbn:123", same)
            self.assertIn(uid, ncx)

    def test_two_builds_differ_only_in_the_identifier(self):
        work = self.condense("<p>a</p>", {"0001": "P"}, {"0001": "A"})
        one, two = (c.build(work, self.dir / out) for out in ("one", "two"))
        self.assertEqual(contents(one), contents(two))
        with zipfile.ZipFile(one) as a, zipfile.ZipFile(two) as b:
            self.assertEqual([n for n in a.namelist() if a.read(n) != b.read(n)], ["OEBPS/content.opf", "OEBPS/toc.ncx"])
        (work / "drafts/c01-01.txt").write_text("[c01.0001] B\n", "utf-8")
        self.assertNotEqual(contents(one), contents(c.build(work, self.dir / "three")))

    def test_archive_layout(self):
        work = self.condense({"a.xhtml": "<p>a</p>", "b.xhtml": "<p>b</p>"}, {"0001": "P"}, {"0001": "A"})
        out = c.build(work, self.dir / "out")
        self.assertEqual(out.name, "A Book, 2nd ed (condensed).epub")
        with zipfile.ZipFile(out) as z, zipfile.ZipFile(self.dir / "A Book, 2nd ed.epub") as old:
            self.assertEqual((z.infolist()[0].filename, z.infolist()[0].compress_type), ("mimetype", zipfile.ZIP_STORED))
            self.assertEqual(z.read("OEBPS/b.xhtml"), old.read("OEBPS/b.xhtml"))
            self.assertIn(b"<!DOCTYPE html>", z.read("OEBPS/a.xhtml"))

    def test_source_untouched(self):
        work = self.condense("<p>a</p>", {"0001": "P"}, {"0001": "A"})
        source = self.dir / "A Book, 2nd ed.epub"
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        c.build(work, self.dir)
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)

    def test_build_refuses(self):
        work = self.condense("<h1>h</h1><p>a</p>", {"0001": "H", "0002": "P"}, {})
        for draft, message in (("[c01.0009] x", "c01.0009"), ("[c01.0002] x\n[c01.0002] y", "twice"), ("[c01.0001] x", "c01.0001")):
            (work / "drafts/c01-01.txt").write_text(draft, "utf-8")
            with self.assertRaisesRegex(c.BookError, message):
                c.build(work, self.dir / "out")
        (work / "drafts/c01-01.txt").unlink()
        with self.assertRaisesRegex(c.BookError, "c01-01"):
            c.build(work, self.dir / "out")

    def test_real_books_round_trip(self):
        for f in sample_books():
            with self.subTest(f.name[:30]):
                work = c.extract(f, self.dir / "work")
                identity(work)
                before, after = c.open_work(work), self.build(work)
                count = lambda book: [(ch.title, sum(c.words(b.text) for b in ch.blocks)) for ch in book.chapters if ch.role in ("main", "keep")]  # the index changes on purpose
                self.assertEqual(count(after), count(before))
                self.assertEqual(broken_links(after), [] if not broken_links(before) else broken_links(before))


class Example(Case):
    def test_examples_rebuild_the_same_book(self):
        self.assertTrue(list(EXAMPLES.glob("*/work")))
        for example in (x.parent for x in EXAMPLES.glob("*/work")):
            with self.subTest(example.name):
                copy = self.dir / example.name  # build and report write in the folder
                shutil.copytree(example, copy)
                self.assertEqual([i.message for check in (c.check_marks, c.check_drafts, c.check_verdicts, c.check_accuracy) for i in check(copy / "work")], [])
                new = c.build(copy / "work", self.dir / "new")
                self.assertEqual(contents(new), contents(example / new.name))
                self.assertEqual(broken_links(c.load_book(new)), [])
                self.assertEqual(c.report(copy / "work", self.dir / "new"), (example / f"{new.stem} - report.txt").read_text("utf-8"))
                for epub in example.glob("*.epub"):
                    self.assertNotIn(b"gutenberg", b"".join(contents(epub).values()).lower())


class Index(Case):
    PAGES = ('<p><a id="page_1"/>Opening words.</p><p>Edith Arden took photos.</p><p><a id="page_2"/>ACME started small.</p>'
             '<p>Then it grew.</p><p><a id="page_3"/>ACME won.</p><p>The end.</p>')

    def index(self, entries, marks="PPPPPP", drafts=None, pages=PAGES, title="One"):
        marks = {f"{i:04}": m for i, m in enumerate(marks, 1)}
        self.assertIsNotNone(drafts)
        work = self.condense({"a.xhtml": pages, "i.xhtml": "<h1>Index</h1>" + entries}, marks, drafts,
                             toc=[(0, title, "a.xhtml"), (0, "Index", "i.xhtml")])
        self.log = work / "log.tsv"
        book = self.build(work)
        self.assertEqual(broken_links(book), [])
        return book

    def entries(self, book):
        return ["".join(b.el.itertext()) for b in book.chapters[-1].blocks[1:]]

    def test_links_into_a_file_where_no_text_changed(self):
        texts = ["Opening words.", "Edith Arden took photos.", "ACME started small.", "Then it grew.", "ACME won.", "The end."]
        book = self.index('<p>ACME, <a href="a.xhtml#page_2">2</a></p>', drafts={f"{i:04}": t for i, t in enumerate(texts, 1)})
        self.assertEqual(self.lands_on(book), ["ACME started small."])

    def lands_on(self, book):
        links = [a for b in book.chapters[-1].blocks for a in b.el.iter() if c.tag(a) == "a" and a.get("href")]
        return [book.owner[book.ids[c.resolve("OEBPS/i.xhtml", a.get("href"))]].text for a in links]

    def test_index_points_to_paragraph(self):
        book = self.index('<p class="e">Arden, Edith, <a href="a.xhtml#page_1">1</a></p><p class="e">x, <a href="a.xhtml#page_2">2</a></p>',
                          drafts={"0001": "Opening.", "0002": "Arden took photos.", "0003+0004": "ACME grew.", "0005+0006": "ACME won."})
        self.assertEqual(self.lands_on(book)[0], "Arden took photos.")

    def test_cut_term_loses_its_page(self):
        entry = '<p class="e">ACME, <a href="a.xhtml#page_1">1</a>–92, <a href="a.xhtml#page_2">2</a>–99, <a href="a.xhtml#page_3">3</a></p>'
        pages = '<p id="page_1">ACME one.</p><p>x</p><p id="page_2">y</p><p>ACME two.</p><p>z</p><p id="page_3">w</p><p>ACME three.</p>'
        drafts = {"0001": "ACME one.", "0002": "x", "0003": "y", "0004": "ACME two.", "0005": "z", "0006": "w", "0007": "ACME three."}
        for cut, want in (("0004", "ACME, 1–92, 3"), ("0007", "ACME, 1–92, 2–99"), ("0001", "ACME, 2–99, 3")):
            book = self.index(entry, "PPPPPPP", {**drafts, cut: "It is gone."}, pages)
            self.assertEqual(self.entries(book), [want])

    def test_topic_never_named(self):
        book = self.index('<p class="e">photography, history of, <a href="a.xhtml#page_1">1</a></p><p class="e">growth, <a href="a.xhtml#page_2">2</a></p>',
                          "FPPPPP", {"0002": "Arden took photos.", "0003+0004": "ACME grew.", "0005+0006": "ACME won."})
        self.assertEqual(self.lands_on(book), ["Arden took photos.", "ACME grew."])

    def test_entry_without_links_is_removed(self):
        body = ('<p class="letter">A</p>'
                '<p class="e" id="arden">Arden, Edith, <a href="a.xhtml#page_1">1</a></p>'
                '<p class="e">Edith. <i>See</i> <a href="#arden">Arden</a></p>'
                '<p class="e">Arden family, <a href="a.xhtml#page_1">1</a></p><p class="s">success of ACME, <a href="a.xhtml#page_3">3</a></p>'
                '<p class="e">ACME, <a href="a.xhtml#page_3">3</a>. <i>See also</i> <a href="#arden">Arden</a></p>')
        book = self.index(body, drafts={"0001+0002": "Someone took photos.", "0003+0004": "ACME grew.", "0005+0006": "ACME won."})
        self.assertEqual(self.entries(book), ["A", "Arden family", "success of ACME, 3", "ACME, 3. See also Arden"])
        self.assertIn("index\tbuild\tREMOVED\t2\n", self.log.read_text("utf-8"))

    def test_index_without_links(self):
        body = '<p class="l">C</p><p>Cole, Martin</p><p>Cat</p><p>Candle wax: invention of; sales of</p><p>Chaos (theory)</p>'
        book = self.index(body, "PPP", {"0001": "Martin Cole built *planes*.", "0002": "We sold candle wax.", "0003": "A catalogue."},
                          "<p>a</p><p>b</p><p>c</p>", title="The Third Room: PAINT")
        self.assertEqual(self.entries(book), ["C", "Cole, Martin — The Third Room", "Candle wax: invention of; sales of — The Third Room"])
        self.assertEqual(self.lands_on(book), ["Martin Cole built *planes*.", "We sold candle wax."])

    def test_real_indexes_resolve(self):
        for f in sample_books():
            book = c.load_book(f)
            if not any(ch.role == "index" for ch in book.chapters):
                continue
            with self.subTest(f.name[:30]):
                work = c.extract(f, self.dir / "work")
                identity(work)
                after = self.build(work)
                self.assertEqual(broken_links(after), [])
                links = lambda k: sum(1 for ch in k.chapters if ch.role == "index" for b in ch.blocks for a in b.el.iter() if a.get("href"))
                size = lambda k: sum(len(ch.blocks) for ch in k.chapters if ch.role == "index")
                print(f"\n{f.name[:30]}: index links {links(book)} -> {links(after)}, entries {size(book)} -> {size(after)}")


class Checks(Case):
    BODY = "<h1>Top</h1><p>Point one is here.</p><p>Example with Mozart in 1791.</p><p>Padding, padding.</p><h1>Next</h1><p>Point two.</p>"
    MARKS = ["c01.0001 H", "c01.0002 P one", "c01.0003 E mozart", "c01.0004 F padding", "c01.0005 H", "c01.0006 P two"]
    DRAFTS = ["[c01.0002+0003] Point one, as Mozart.", "[c01.0006] Two."]

    def run_check(self, stage, lines, body=None, marks=None, plan="", reasons=""):
        shutil.rmtree(self.dir / "work", ignore_errors=True)
        work = self.work({"a.xhtml": body or self.BODY})
        c.write(work / "marks/c01-01.txt", "\n".join(marks or self.MARKS))
        c.write(work / f"{stage}/c01-01.txt", "\n".join(lines))
        c.write(work / "plan.txt", plan)
        c.write(work / "reasons.txt", reasons)
        self.folder = work
        return (c.check_marks if stage == "marks" else c.check_drafts)(work)

    def assert_issue(self, issues, level, *parts):
        self.assertEqual([i.level for i in issues], [level], issues)
        for part in parts:
            self.assertIn(part, issues[0].message)

    # marks
    def test_marks_clean(self):
        self.assertEqual(self.run_check("marks", self.MARKS), [])

    def test_marks_missing(self):
        self.assert_issue(self.run_check("marks", self.MARKS[:3] + self.MARKS[4:]), "FAIL", "c01.0004", "no mark")

    def test_marks_twice(self):
        self.assert_issue(self.run_check("marks", self.MARKS + ["c01.0004 F padding"]), "FAIL", "c01.0004", "more than once")

    def test_marks_unknown_paragraph(self):
        self.assert_issue(self.run_check("marks", self.MARKS + ["c01.0099 F padding"]), "FAIL", "c01.0099")

    def test_marks_unknown_mark(self):
        self.assert_issue(self.run_check("marks", self.MARKS[:3] + ["c01.0004 X"] + self.MARKS[4:]), "FAIL", "c01.0004", "X")

    def test_marks_without_statement(self):
        self.assert_issue(self.run_check("marks", self.MARKS[:1] + ["c01.0002 P"] + self.MARKS[2:]), "FAIL", "c01.0002", "statement")

    def test_marks_filler_without_reason(self):
        self.assert_issue(self.run_check("marks", self.MARKS[:3] + ["c01.0004 F"] + self.MARKS[4:]), "FAIL", "c01.0004", "why")

    def test_marks_long_statement(self):
        long = "c01.0002 P " + "word " * 16
        self.assert_issue(self.run_check("marks", self.MARKS[:1] + [long] + self.MARKS[2:]), "FAIL", "c01.0002", "15")

    def test_marks_malformed_or_absent_file(self):
        self.assert_issue(self.run_check("marks", self.MARKS + ["oops"]), "FAIL", "line 7")
        (self.folder / "marks/c01-01.txt").unlink()
        self.assert_issue(c.check_marks(self.folder), "FAIL", "nothing written yet")

    def test_marks_empty_section(self):
        self.assert_issue(self.run_check("marks", self.MARKS[:5] + ["c01.0006 F padding"]), "FAIL", "c01.0005", "Next", "empty")

    def test_marks_heading_above_subsections(self):
        body = "<h1>Top</h1><p>Intro.</p><h2>Sub</h2><p>Point.</p>"
        self.assertEqual(self.run_check("marks", ["c01.0001 H", "c01.0002 F padding", "c01.0003 H", "c01.0004 P x"], body), [])
        body = "<h2>Top</h2><p>Intro.</p><h2>Sub</h2><p>Point.</p>"
        self.assert_issue(self.run_check("marks", ["c01.0001 H", "c01.0002 F padding", "c01.0003 H", "c01.0004 P x"], body), "FAIL", "c01.0001")

    def test_marks_section_over_two_chunks(self):
        work = self.work({"a.xhtml": "<h1>Top</h1>" + para(4000) + para(4000)})
        self.assertEqual(list(c.main_chunks(work)), ["c01-01", "c01-02"])
        c.write(work / "marks/c01-01.txt", "c01.0001 H\nc01.0002 F padding")
        self.assertEqual(c.check_marks(work, ["c01-01"]), [])  # the rest of the section is not marked yet

    def test_marks_section_inside_one_chunk(self):
        work = self.work({"a.xhtml": "<h1>Top</h1><p>Fluff.</p><h1>Next</h1>" + para(3990) + para(4000)})
        self.assertEqual(c.main_chunks(work)["c01-01"][-1], "c01.0004")
        c.write(work / "marks/c01-01.txt", "c01.0001 H\nc01.0002 F padding\nc01.0003 H\nc01.0004 F padding")
        self.assert_issue(c.check_marks(work, ["c01-01"]), "FAIL", "c01.0001", "empty")  # c01.0003 goes on in the next chunk

    def test_marks_section_over_two_chunks_whole_book(self):
        work = self.work({"a.xhtml": "<h1>Top</h1>" + para(4000) + para(4000)})
        c.write(work / "marks/c01-01.txt", "c01.0001 H\nc01.0002 F padding")
        c.write(work / "marks/c01-02.txt", "c01.0003 F padding")
        self.assert_issue(c.check_marks(work), "FAIL", "c01.0001", "empty")

    # drafts
    def test_section_of_repeats_only(self):
        issues = self.run_check("drafts", self.DRAFTS[:1], plan="REPEAT c01.0006 c01.0002")
        self.assert_issue(issues, "FAIL", "c01.0005", "empty")

    def test_merging_across_a_heading(self):
        body, marks = self.BODY + "<p>Three.</p>", self.MARKS + ["c01.0007 P three"]
        issues = self.run_check("drafts", ["[c01.0002+0003+0006] Point one, as Mozart.", "[c01.0007] Three."], body, marks)
        self.assert_issue(issues, "FAIL", "c01.0002+c01.0003+c01.0006", "heading c01.0005")

    def test_drafts_clean(self):
        self.assertEqual(self.run_check("drafts", self.DRAFTS), [])

    def test_drafts_uncovered(self):
        self.assert_issue(self.run_check("drafts", ["[c01.0002] Point one is just here.", self.DRAFTS[1]]), "FAIL", "c01.0003", "not covered", "mozart")

    def test_drafts_covered_twice(self):
        self.assert_issue(self.run_check("drafts", self.DRAFTS + ["[c01.0006] Two."]), "FAIL", "c01.0006", "twice")

    def test_drafts_unknown_paragraph(self):
        self.assert_issue(self.run_check("drafts", [self.DRAFTS[0], "[c01.0006+0099] Two."]), "FAIL", "c01.0099")

    def test_drafts_heading_or_filler(self):
        self.assert_issue(self.run_check("drafts", [self.DRAFTS[0], "[c01.0005+0006] Two."]), "FAIL", "c01.0005", "marked H")
        self.assert_issue(self.run_check("drafts", [self.DRAFTS[0], "[c01.0004+0006] Two."]), "FAIL", "c01.0004", "marked F")

    def test_drafts_out_of_order(self):
        self.assert_issue(self.run_check("drafts", self.DRAFTS[::-1]), "FAIL", "order")

    def test_drafts_unknown_token(self):
        self.assert_issue(self.run_check("drafts", [self.DRAFTS[0], "[c01.0006] Two.{note:9}"]), "FAIL", "{note:9}")

    def test_repeat_excuses_a_point(self):
        self.assertEqual(self.run_check("drafts", [self.DRAFTS[0], "[c01.0007] Three."], self.BODY + "<p>Three.</p>",
                                        self.MARKS + ["c01.0007 P three"], plan="REPEAT c01.0006 c01.0002"), [])

    def test_repeat_chain_fails(self):
        body, marks = self.BODY + "<p>Three.</p><p>Four.</p>", self.MARKS + ["c01.0007 P three", "c01.0008 P four"]
        drafts = [self.DRAFTS[0], "[c01.0008] Four."]
        issues = self.run_check("drafts", drafts, body, marks, plan="REPEAT c01.0006 c01.0007\nREPEAT c01.0007 c01.0002")
        self.assert_issue(issues, "FAIL", "c01.0007", "itself")
        issues = self.run_check("drafts", [*drafts[:1], "[c01.0007] Three.", drafts[1]], body, marks, plan="REPEAT c01.0006 c01.0004")
        self.assert_issue(issues, "FAIL", "c01.0004", "not P or E")

    def test_drafts_empty_section(self):
        marks = self.MARKS[:5] + ["c01.0006 F padding"]
        self.assert_issue(self.run_check("drafts", self.DRAFTS[:1], marks=marks), "FAIL", "c01.0005", "empty")

    def test_heading_above_subsections_may_be_empty(self):
        body = "<h1>Top</h1><p>Intro.</p><h2>Sub</h2><p>Point.</p>"
        self.assertEqual(self.run_check("drafts", ["[c01.0004] Point."], body, ["c01.0001 H", "c01.0002 F padding", "c01.0003 H", "c01.0004 P x"]), [])

    def test_drafts_empty_untagged_section(self):
        body = "<p>TOP</p><p>Fluff.</p><p>NEXT</p><p>Point.</p>"
        marks = ["c01.0001 H", "c01.0002 F padding", "c01.0003 H", "c01.0004 P x"]
        self.assert_issue(self.run_check("drafts", ["[c01.0004] Point."], body, marks), "FAIL", "c01.0001", "empty")

    def test_drafts_length(self):
        body, marks = para(100) + para(100, "w"), ["c01.0001 P x", "c01.0002 E y"]  # expected 70 + 50 words
        for n, ok in ((120, True), (97, True), (143, True), (95, False), (145, False)):
            issues = self.run_check("drafts", ["[c01.0001+0002] " + "word " * n], body, marks)
            self.assertEqual([i.level for i in issues], [] if ok else ["FLAG"], n)

    def test_drafts_new_names_and_numbers(self):
        for draft, name in (("Two for Beethoven.", "Beethoven"), ("Two in 1850.", "1850")):
            body = self.BODY.replace("Point two.", "Point two is for him.")
            self.assert_issue(self.run_check("drafts", [self.DRAFTS[0], f"[c01.0006] {draft}"], body), "FLAG", name)

    def test_linked_paragraph_allows_a_name(self):
        files = {"a.xhtml": "<p>Beethoven was first of all.</p>", "b.xhtml": "<p>He came again later on.</p>"}
        work = self.work(files)
        for i in "12":
            c.write(work / f"marks/c0{i}-01.txt", f"c0{i}.0001 P x")
        c.write(work / "drafts/c01-01.txt", "[c01.0001] Beethoven was first.")
        c.write(work / "drafts/c02-01.txt", "[c02.0001] Then Beethoven came again.")
        self.assert_issue(c.check_drafts(work), "FLAG", "Beethoven")
        c.write(work / "plan.txt", "LINK c02.0001 c01.0001 same man")
        self.assertEqual(c.check_drafts(work), [])

    def test_reason_silences_flag(self):
        body = self.BODY.replace("Point two.", "Point two is for him.")
        lines = [self.DRAFTS[0], "[c01.0006] Two for Beethoven."]
        self.assertEqual(self.run_check("drafts", lines, body, reasons="c01-01 he is named in the title"), [])
        self.assertEqual(len(self.run_check("drafts", lines + ["[c01.0099] x"], body, reasons="c01-01 fine")), 1)

    def test_clean_book_writes_points_and_condensed(self):
        self.run_check("marks", self.MARKS)
        self.assertEqual((self.folder / "points.txt").read_text("utf-8"), "## c01 Chapter 1\nc01.0002 P one\nc01.0003 E mozart\nc01.0006 P two\n")
        self.run_check("drafts", self.DRAFTS)
        self.assertEqual((self.folder / "condensed.txt").read_text("utf-8"),
                         "## c01 Chapter 1\nc01.0001 Top\n[c01.0002+c01.0003] Point one, as Mozart.\nc01.0005 Next\n[c01.0006] Two.\n")

    def test_issues_are_logged_and_one_chunk_can_be_checked(self):
        self.run_check("marks", self.MARKS + ["c01.0099 F padding"])
        self.assertIn("c01-01\tmarks\tFAIL\tc01.0099", (self.folder / "log.tsv").read_text("utf-8"))
        c.write(self.folder / "marks/c01-01.txt", "\n".join(self.MARKS))
        self.assertEqual(c.check_marks(self.folder, ["c01-01"]), [])
        with self.assertRaisesRegex(c.BookError, "c09-01"):
            c.check_marks(self.folder, ["c09-01"])

    def test_log_has_one_line_per_check(self):
        self.run_check("marks", self.MARKS[:1])  # five paragraphs have no mark
        c.check_marks(self.folder)
        (self.folder / "marks/c01-01.txt").unlink()
        c.check_marks(self.folder)  # nothing written yet is not a failed attempt
        self.assertEqual(len((self.folder / "log.tsv").read_text("utf-8").splitlines()), 2)

    def test_filler_share(self):
        work = self.work({"a.xhtml": para(60) + para(20) + para(20)})
        c.write(work / "marks/c01-01.txt", "c01.0001 P x\nc01.0002 E y\nc01.0003 F padding")
        self.assertEqual(c.forecast(work), (100, 20, 52))  # words, filler words, expected words: 60 * 0.7 + 20 * 0.5


class Limits(Case):
    """Words that limit a claim, such as "often": which ones did the short version lose?"""

    def test_lost_and_new_words(self):
        for short, original, found in (
                ("Green tests hide a broken build.", "Green tests can often hide a broken build.", "gone: can, often"),
                ("A full disk will stop the job.", "A full disk might stop the job.", "gone: might; new: will"),
                ("The alarm is about the disk.", "In general, the alarm is about the disk: check it first.", "gone: general"),
                ("Every team skips the restore test.", "Many teams skip the restore test.", "gone: many; new: every"),
                ("The backup reads the disk.", "The backup doesn’t read the disk.", "gone: not")):
            with self.subTest(short):
                self.assertEqual(c.lost_limits(short, [original]), [(found, original)])

    def test_nothing_to_report(self):
        for short, original in (("Green tests can hide a broken build.", "And yet green tests can hide a badly broken build."),
                                ("The job *can* fail.", "The job can fail."),
                                ("We’ll restore a file.", "We will restore a file."),
                                ("No test seems to see it.", "It does not seem that a test can’t see it."),
                                ("Restore one file.", "Perhaps the weather was nicer in those days."), ("", "It may rain.")):
            with self.subTest(short):
                self.assertEqual(c.lost_limits(short, [original]), [])

    def test_the_sentence_it_comes_from(self):
        originals = ["Disks fail. Tapes may stretch in a warm room.", "Tapes are cheap."]
        self.assertEqual(c.lost_limits("Disks fail. Tapes stretch in a warm room.", originals), [("gone: may", "Tapes may stretch in a warm room.")])

    def test_check_wording(self):
        work = self.work({"a.xhtml": "<p>Tapes may stretch in a warm room.</p><p>Disks fail without a warning.</p>"})
        c.write(work / "marks/c01-01.txt", "c01.0001 P tapes\nc01.0002 P disks\n")
        self.assertEqual([i.message for i in c.check_wording(work)], [c.NOT_YET])
        c.write(work / "drafts/c01-01.txt", "[c01.0001+0002] Tapes stretch in a warm room. Disks fail without a warning.")
        issues = c.check_wording(work, ["c01-01"])
        self.assertEqual([(i.level, i.message) for i in issues], [("LOOK", "c01.0001 gone: may — Tapes may stretch in a warm room.")])
        self.assertFalse((work / "log.tsv").exists())  # a hint is not a failed check


class Accuracy(Case):
    BODY = ("<h1>Top</h1><p>Restore one file every month, but only when the job is idle.</p><p>Let me start with a question for you.</p>"
            "<p>Anna warned Mark that the disk would fail.</p><p>Half of the forty teams ignored her.</p>")
    MARKS = "c01.0001 H\nc01.0002 P restore\nc01.0003 F build-up\nc01.0004 P anna\nc01.0005 P half\n"
    GOOD = ["[c01.0002] Restore one file every month, but only when the job is idle.",
            "[c01.0004+0005] Anna warned Mark that the disk would fail. Half of the forty teams ignored her."]
    OK = {"0002": "OK only when the job is idle | but only when the job is idle", "0003": "CUT Let me start with a question | build-up",
          "0004": "OK Anna warned Mark | Anna warned Mark", "0005": "OK Half of the forty teams | Half of the forty teams"}
    ISSUE = "ISSUE only when the job is idle | Restore one file every month | the condition is gone"

    def setUp(self):
        super().setUp()
        self.folder = self.work({"a.xhtml": self.BODY})
        c.write(self.folder / "marks/c01-01.txt", self.MARKS)
        self.draft(*self.GOOD)

    def draft(self, *lines):
        c.write(self.folder / "drafts/c01-01.txt", "\n".join(lines))

    def verdicts(self, n=1, only=None, **changed):
        rows = self.OK | {k[1:]: v for k, v in changed.items()}
        c.write(self.folder / f"verdicts/c01-01.{n}.txt", "".join(f"c01.{i}.01 {v}\n" for i, v in rows.items() if v and i in (only or rows)))

    def answer(self, n, line):
        c.write(self.folder / f"answers/c01-01.{n}.txt", line)

    def sheet(self, n):
        return (self.folder / f"sheets/c01-01.{n}.txt").read_text("utf-8")

    def messages(self, stage=None):
        return [i.message for i in (stage or c.check_accuracy)(self.folder)]

    def built(self):
        return texts(self.build(self.folder))

    # sheets
    def test_sheet_shows_short_text_and_originals(self):
        self.assertEqual(c.make_sheets(self.folder), ["c01-01.1"])
        self.assertEqual(self.sheet(1), (
            "# Top\n\n[c01.0002] Restore one file every month, but only when the job is idle.\n"
            "  c01.0002.01 Restore one file every month, but only when the job is idle.\n\n"
            "[left out]\n  c01.0003.01 Let me start with a question for you.\n\n"
            "[c01.0004+c01.0005] Anna warned Mark that the disk would fail. Half of the forty teams ignored her.\n"
            "  c01.0004.01 Anna warned Mark that the disk would fail.\n  c01.0005.01 Half of the forty teams ignored her.\n"))

    def test_clean_run(self):
        self.assertIn("4 paragraphs need a check", self.messages()[0])
        c.make_sheets(self.folder)
        self.assertEqual(c.make_sheets(self.folder), ["c01-01.1"])  # not answered yet: the same round
        self.verdicts()
        self.assertEqual(self.messages(c.check_verdicts), [])
        self.assertEqual(self.messages(), [])
        self.assertEqual(c.make_sheets(self.folder), [])

    def test_long_chunk_gets_several_sheets(self):
        with mock.patch.object(c, "SHEET_WORDS", 45):
            self.assertEqual(c.make_sheets(self.folder), ["c01-01.1", "c01-01.2"])
        self.assertIn("c01.0002", self.sheet(1))
        self.assertTrue(self.sheet(2).startswith("# Top\n\n"))  # each sheet names its section
        self.assertIn("[c01.0004+c01.0005]", self.sheet(2))        # a merged paragraph is never split
        self.verdicts(1, only=["0002", "0003"])
        self.assertEqual([i.chunk for i in c.check_verdicts(self.folder)], ["c01-01.2"])
        self.verdicts(2, only=["0004", "0005"])
        self.assertEqual(self.messages(c.check_verdicts), [])
        self.assertEqual(self.messages(), [])

    def test_sheet_without_verdicts_is_replaced_and_numbers_are_not_reused(self):
        with mock.patch.object(c, "SHEET_WORDS", 45):
            c.make_sheets(self.folder)
        self.verdicts(2, only=["0004", "0005"])
        self.assertEqual(c.make_sheets(self.folder), ["c01-01.3"])  # what sheet 1 was about
        self.assertEqual(c.sheet_names(self.folder, "c01-01"), ["c01-01.2", "c01-01.3"])
        self.assertNotIn("c01.0004", self.sheet(3))

    def test_sheet_shows_lost_words_as_a_hint(self):
        self.draft("[c01.0002] Restore one file every month when the job is idle.", self.GOOD[1])
        c.make_sheets(self.folder)
        self.assertIn("job is idle.\n  LOOK gone: only — Restore one file every month, but only when the job is idle.\n", self.sheet(1))
        self.verdicts(_0002="OK Restore one file every month | Restore one file every month")
        self.assertEqual(self.messages(c.check_verdicts), [])

    def test_later_edit_reopens_only_that_paragraph(self):
        c.make_sheets(self.folder)
        self.verdicts()
        self.draft("[c01.0002] Restore a file every month, only when the job is idle.", self.GOOD[1])
        self.assertIn("1 paragraph needs a check", self.messages()[0])
        self.assertEqual(c.make_sheets(self.folder), ["c01-01.2"])
        self.assertIn("c01.0002", self.sheet(2))
        self.assertNotIn("c01.0004", self.sheet(2))

    def test_edit_while_the_checker_reads(self):
        c.make_sheets(self.folder)
        self.draft("[c01.0002] Restore one file every month, but only when the job is idle, never else.", self.GOOD[1])
        self.verdicts()
        self.assertIn("1 paragraph needs a check", self.messages()[0])

    def test_repeat_left_out_is_checked_and_missed_point_is_not(self):
        self.draft(self.GOOD[0])  # c01.0004 and c01.0005 are not covered
        c.write(self.folder / "plan.txt", "REPEAT c01.0005 c01.0004")
        c.make_sheets(self.folder)
        self.assertIn("[left out]\n  c01.0005", self.sheet(1))
        self.assertNotIn("  c01.0004", self.sheet(1))  # the build puts it back as it was

    # verdicts
    def test_verdicts_that_do_not_count(self):
        c.make_sheets(self.folder)
        for bad, part in ((None, "no verdict"), ("MAYBE x | y", "OK, CUT or ISSUE"), ("OK only when the job is busy | but only when the job", "original"),
                          ("OK only when the job is idle | but never when the job", "short version"), ("OK only when the job is idle", "two parts"),
                          ("OK the | but only when the job", "longer"), ("ISSUE - | - | odd", "quote"),
                          ("ISSUE only when the job is idle | -", "three parts"), ("OK", "two parts"),
                          ("CUT only when the job is busy | aside", "original"), ("CUT only when the job is idle", "why nothing is lost"),
                          (self.OK["0002"] + "\nc01.0002.01 CUT Restore one file every month", "why nothing is lost")):
            with self.subTest(bad):
                self.verdicts(_0002=bad)
                found = self.messages(c.check_verdicts)
                self.assertEqual(len(found), 1, found)
                self.assertIn("c01.0002", found[0])
                self.assertIn(part, found[0])
                self.assertIn("1 paragraph needs a check", self.messages()[0])

    def test_verdict_on_unknown_or_left_out_sentence(self):
        c.make_sheets(self.folder)
        self.verdicts(_0099="OK a b c | d")
        self.assertIn("c01.0099.01 is not on this sheet", self.messages(c.check_verdicts)[0])
        self.verdicts(_0003="OK Let me start with a question | build-up")
        self.assertIn("CUT or ISSUE", self.messages(c.check_verdicts)[0])
        c.write(self.folder / "verdicts/c01-01.1.txt", "c01.0002 OK only when the job is idle | only when the job is idle")
        self.assertIn("c01.0001.01 OK", self.messages(c.check_verdicts)[0])  # a verdict on a whole paragraph

    def test_every_sentence_needs_a_verdict(self):
        work = self.work({"a.xhtml": "<p>Dr. Lee tests on Mondays. She keeps the log: it is short. Nobody else may.</p>"}, name="sentences.epub")
        c.write(work / "marks/c01-01.txt", "c01.0001 P lee tests")
        c.write(work / "drafts/c01-01.txt", "[c01.0001] Dr. Lee tests on Mondays.")
        c.make_sheets(work)
        self.assertIn("  c01.0001.01 Dr. Lee tests on Mondays.\n  c01.0001.02 She keeps the log: it is short.\n  c01.0001.03 Nobody else may.\n",
                      (work / "sheets/c01-01.1.txt").read_text("utf-8"))
        first = "c01.0001.01 OK Lee tests on Mondays | Lee tests on Mondays\nc01.0001.02 CUT keeps the log | aside\n"
        c.write(work / "verdicts/c01-01.1.txt", first)
        self.assertEqual([i.message for i in c.check_verdicts(work)], ["c01.0001.03 has no verdict"])
        self.assertIn("1 paragraph needs a check", c.check_accuracy(work)[0].message)
        c.write(work / "verdicts/c01-01.1.txt", first + "c01.0001.03 CUT Nobody else may | aside\n")
        self.assertEqual(c.check_accuracy(work), [])
        c.write(work / "verdicts/c01-01.1.txt", first + "c01.0001.03 ISSUE Nobody else may | - | the limit is gone\n")
        self.assertEqual(c.check_verdicts(work), [])
        self.assertIn("the limit is gone", c.check_accuracy(work)[0].message)

    def test_half_a_sentence_can_be_gone(self):
        self.raise_issue()
        self.verdicts(_0002="OK Restore one file every month | Restore one file every month\nc01.0002.01 " + self.ISSUE)
        self.assertEqual(self.messages(c.check_verdicts), [])
        self.assertIn("the condition is gone", self.messages()[0])

    def test_split_sentences(self):
        for text, parts in (("It broke (see Fig. 3). Why? *Heat.* “So it did,” said Mr. A. B. Lee.", ["It broke (see Fig. 3). Why? *Heat.*", "“So it did,” said Mr. A. B. Lee."]),
                            ("One thing: The end. It rose by 3.5 mm, i.e. a lot.", ["One thing:", "The end.", "It rose by 3.5 mm, i.e. a lot."]),
                            ("C’était long. École fermée.", ["C’était long.", "École fermée."]), ("no end", ["no end"]), ("", [""])):
            with self.subTest(text):
                self.assertEqual(" ".join(c.split_sentences(text)), text)
                self.assertEqual(c.split_sentences(text), parts)

    def test_quotes_ignore_case_punctuation_and_marks(self):
        self.draft("[c01.0002] Restore *one* file every month{br}but “only” when the job is idle.", self.GOOD[1])
        c.make_sheets(self.folder)
        self.verdicts(_0002="OK restore one file … job is idle | restore one file every month, but only when")
        self.assertEqual(self.messages(c.check_verdicts), [])

    def test_quotes_in_other_scripts_and_short_paragraphs(self):
        self.assertEqual(c.quoted("只有在备份任务空闲时才能", "每月恢复一个文件，只有在备份任务空闲时才能这样做。"), "")
        self.assertEqual(c.quoted("Only then.", "Only then."), "")
        self.assertEqual(c.quoted("Дела́ идут хорошо", "Все дела́ идут хорошо."), "")
        self.assertIn("longer", c.quoted("…", "Only then."))
        self.assertEqual(c.quoted("* * * * *", "* * * * *"), "")  # a row of stars between two sections
        self.assertIn("not contain", c.quoted("idle is the job … only when", "but only when the job is idle"))

    def test_ten_rounds_stay_in_order(self):
        for n in (10, 2, 1):
            c.write(self.folder / f"sheets/c01-01.{n}.txt", "")
        self.assertEqual(c.sheet_names(self.folder, "c01-01"), ["c01-01.1", "c01-01.2", "c01-01.10"])

    def test_plants_are_spread_and_few(self):
        work = self.work({"a.xhtml": para(12) * 400}, name="long.epub")
        ids = c.main_chunks(work)["c01-01"]
        for k, ids in c.main_chunks(work).items():
            c.write(work / f"drafts/{k}.txt", "".join(f"[{i}] {'word ' * 12}\n" for i in ids))
        self.assertEqual(c.plant(work), 20)
        self.assertEqual([d.ids[0] for d in c.read_drafts(work / "plant.txt")], [f"c01.{n:04}" for n in range(10, 400, 20)])

    def test_unknown_sheet(self):
        with self.assertRaisesRegex(c.BookError, "c01-01.7"):
            c.check_verdicts(self.folder, ["c01-01.7"])

    # issues, answers and disputes
    def raise_issue(self):
        self.draft("[c01.0002] Restore one file every month.", self.GOOD[1])
        c.make_sheets(self.folder)
        self.verdicts(_0002=self.ISSUE)

    def test_issue_waits_for_the_writer(self):
        self.raise_issue()
        self.assertEqual(self.messages(c.check_verdicts), [])
        found = self.messages()
        self.assertEqual(len(found), 1)
        for part in ("c01.0002", "the condition is gone", "answers/c01-01.1.txt"):
            self.assertIn(part, found[0])
        self.assertEqual(c.make_sheets(self.folder), [])

    def test_agree_needs_a_change_and_a_new_check(self):
        self.raise_issue()
        self.answer(1, "c01.0002 AGREE condition back")
        self.assertIn("has not changed", self.messages()[0])
        self.draft(*self.GOOD)
        self.assertIn("1 paragraph needs a check", self.messages()[0])
        c.make_sheets(self.folder)
        self.verdicts(2, only=["0002"])
        self.assertEqual(self.messages(), [])

    def test_disagree_goes_to_a_second_checker(self):
        self.raise_issue()
        self.answer(1, "c01.0002 DISAGREE")
        self.assertIn("reason", self.messages()[0])
        self.answer(1, "c01.0002 DISAGREE the next section says it")
        self.assertEqual(c.make_sheets(self.folder), ["c01-01.2"])
        self.assertIn("the condition is gone", self.sheet(2))
        self.assertIn("the next section says it", self.sheet(2))
        self.verdicts(2, only=["0002"], _0002="OK only when the job is idle | Restore one file every month")
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.built()[1], "Restore one file every month.")

    def test_open_issue_never_reaches_the_book(self):
        self.raise_issue()
        self.assertEqual(self.built()[1], "Restore one file every month, but only when the job is idle.")

    def test_issue_in_merged_paragraph_puts_all_of_it_back(self):
        self.draft(self.GOOD[0], "[c01.0004+0005] Mark warned Anna that the disk would fail. Half of the forty teams ignored her.")
        c.make_sheets(self.folder)
        self.verdicts(_0004="ISSUE Anna warned Mark | Mark warned Anna | swapped")
        self.assertEqual(self.built()[2:], ["Anna warned Mark that the disk would fail.", "Half of the forty teams ignored her."])

    def test_idea_lost_with_filler_comes_back(self):
        c.make_sheets(self.folder)
        self.verdicts(_0003="ISSUE Let me start with a question | - | this is an idea")
        self.assertIn("Let me start with a question for you.", self.built())

    def test_filler_that_was_an_idea_can_be_marked_and_written(self):
        c.make_sheets(self.folder)
        self.verdicts(_0003="ISSUE Let me start with a question | - | this is an idea")
        c.write(self.folder / "marks/c01-01.txt", self.MARKS.replace("c01.0003 F", "c01.0003 P"))
        self.draft(self.GOOD[0], "[c01.0003] Let me start with a question.", self.GOOD[1])
        self.assertEqual(c.make_sheets(self.folder), ["c01-01.2"])
        self.verdicts(2, only=["0003"], _0003="OK start with a question | start with a question")
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.built()[2], "Let me start with a question.")

    def test_third_issue_ends_it(self):
        self.raise_issue()
        for n in (2, 3):
            self.answer(n - 1, "c01.0002 DISAGREE no")
            self.assertEqual(c.make_sheets(self.folder), [f"c01-01.{n}"])
            self.verdicts(n, only=["0002"], _0002=self.ISSUE)
        self.assertEqual(self.messages(), [])
        self.draft("[c01.0002] Restore something.", self.GOOD[1])  # changed again, but nobody will check it any more
        self.assertEqual(c.make_sheets(self.folder), [])
        self.assertIn("but only when the job is idle", self.built()[1])

    # planted errors
    def plant(self):
        self.assertEqual(c.plant(self.folder), 1)
        self.assertEqual((self.folder / "plant.txt").read_text("utf-8"), self.GOOD[0] + "\n")
        c.write(self.folder / "planted.txt", "[c01.0002] Restore one file every month, but never when the job is idle.\n")
        c.make_sheets(self.folder)

    def test_planted_error_is_scored_and_stays_out_of_the_book(self):
        for verdict, caught in (("ISSUE only when the job | but never when the job | reversed", "1 of 1"), ("OK restore one file | restore one file", "0 of 1")):
            with self.subTest(caught):
                shutil.rmtree(self.folder / "sheets", ignore_errors=True)
                shutil.rmtree(self.folder / "verdicts", ignore_errors=True)
                self.plant()
                self.assertIn("never", self.sheet(1))
                self.assertNotIn("never", (self.folder / "drafts/c01-01.txt").read_text("utf-8"))
                self.verdicts(_0002=verdict)
                self.assertEqual(self.messages(c.check_verdicts), [])
                self.assertEqual(len(self.messages()), 1)
                self.assertIn("1 paragraph needs a check", self.messages()[0])  # the real text; the writer hears nothing of the error
                self.assertEqual(c.make_sheets(self.folder), ["c01-01.2"])
                self.assertNotIn("never", self.sheet(2))
                self.verdicts(2, only=["0002"])
                self.assertEqual(self.messages(), [])
                c.build(self.folder, self.dir / "out")
                text = c.report(self.folder, self.dir / "out")
                self.assertIn(f"Planted errors caught: {caught}", text)
                self.assertIn("Paragraphs with a problem: 0", text)

    def test_issue_about_something_else_does_not_catch_the_error(self):
        for was, now, issue, caught in (("Tapes may stretch in heat.", "Tapes stretch in heat.", "Tapes may stretch | Tapes stretch | stronger", True),
                                        ("Tapes may stretch in heat.", "Tapes stretch in heat.", "a warm room | in heat | broader", False),
                                        ("Half of them left.", "Most of them left.", "- | Most of them | changed", True),
                                        ("It is on the shelf.", "It is on a shelf.", "the shelf | a shelf | which one", True)):
            with self.subTest(issue):
                self.assertEqual(c.names_error(issue, was, now), caught)

    def test_unchanged_or_outdated_plants_do_not_count(self):
        c.plant(self.folder)
        c.write(self.folder / "planted.txt", self.GOOD[0])
        c.make_sheets(self.folder)
        self.verdicts()
        self.draft("[c01.0002] Restore a file monthly, only when the job is idle.", self.GOOD[1])
        c.build(self.folder, self.dir / "out")
        self.assertNotIn("Planted", c.report(self.folder, self.dir / "out"))

    # checking the whole book again
    def fix(self, n):
        """The writer agrees with the issue on sheet n - 1, and a new checker is content."""
        self.draft(*self.GOOD)
        c.make_sheets(self.folder)
        self.verdicts(n, only=["0002"])

    def test_many_real_problems_ask_for_another_check(self):
        self.raise_issue()
        self.assertEqual(c.advice(self.folder), "")  # not finished yet
        self.fix(2)
        text = c.advice(self.folder)
        self.assertIn("Full check 1: real problems in 1 of 4 paragraphs (25%)", text)
        self.assertIn("recheck", text)
        self.assertIn(f"recheck {self.folder.as_posix()}", c.status(self.folder, self.dir / "out"))

    def test_withdrawn_issues_do_not_count(self):
        self.raise_issue()
        self.answer(1, "c01.0002 DISAGREE the next section says it")
        c.make_sheets(self.folder)
        self.verdicts(2, only=["0002"], _0002="OK only when the job is idle | Restore one file every month")
        self.assertIn("real problems in 0 of 4", c.advice(self.folder))
        self.assertNotIn("recheck", c.advice(self.folder))

    def test_limit_of_real_problems(self):
        self.raise_issue()
        self.fix(2)
        with mock.patch.object(c, "REPEAT_SHARE", .25):  # one in four is not more than one in four
            self.assertNotIn("recheck", c.advice(self.folder))

    def test_poor_catch_rate_asks_for_another_check(self):
        self.plant()
        self.verdicts(_0002="OK restore one file | restore one file")
        c.make_sheets(self.folder)
        self.verdicts(2, only=["0002"])
        self.assertIn("0 of 1 planted errors caught", c.advice(self.folder))
        self.assertIn("recheck", c.advice(self.folder))

    def test_recheck_starts_over_and_counts_on_its_own(self):
        self.raise_issue()
        with self.assertRaisesRegex(c.BookError, "[Ff]inish"):
            c.recheck(self.folder)
        self.fix(2)
        self.assertEqual(c.recheck(self.folder), 2)
        self.assertIn("4 paragraphs need a check", self.messages()[0])
        self.assertEqual(c.make_sheets(self.folder), ["c01-01.3"])
        self.verdicts(3)
        self.assertEqual(self.messages(), [])
        text = c.advice(self.folder)
        self.assertIn("Full check 2: real problems in 0 of 4", text)
        self.assertNotIn("recheck", text)
        c.build(self.folder, self.dir / "out")
        text = c.report(self.folder, self.dir / "out")
        self.assertIn("Paragraphs with a problem: 1 (1 fixed", text)  # the report adds up all checks
        self.assertIn("Full check 2", text)

    def test_recheck_gets_its_own_planted_errors(self):
        self.plant()
        self.verdicts(_0002="OK restore one file | restore one file")
        c.make_sheets(self.folder)
        self.verdicts(2, only=["0002"])
        c.recheck(self.folder)
        self.assertEqual(c.plant(self.folder), 1)
        self.assertEqual((self.folder / "plant-2.txt").read_text("utf-8"), "[c01.0004+c01.0005] " + self.GOOD[1].split("] ")[1] + "\n")
        c.write(self.folder / "planted-2.txt", self.GOOD[1].replace("Half", "Most"))
        c.make_sheets(self.folder)
        self.assertIn("Most of the forty", self.sheet(3))
        self.assertNotIn("never", self.sheet(3))
        self.verdicts(3, _0005="ISSUE Half of the forty teams | Most of the forty teams | half became most", _0004=self.OK["0004"])
        c.make_sheets(self.folder)
        self.verdicts(4, only=["0004", "0005"])
        self.assertEqual(self.messages(), [])
        self.assertIn("1 of 1 planted errors caught", c.advice(self.folder))
        c.build(self.folder, self.dir / "out")
        self.assertIn("Planted errors caught: 1 of 2 (missed: c01.0002)", c.report(self.folder, self.dir / "out"))

    def test_estimate_of_what_was_missed(self):
        now = {"c01-01": {f"c01.{n:04}": "short" for n in range(100)}}
        for found, caught, left in ((20, 16, 6), (0, 20, 1), (4, 20, 1), (20, 5, 53)):
            plants = {(f"c01.{n:04}",): ("a", "b") for n in range(20)}
            a = c.Accuracy(now=now, found={f"c01.{n:04}": "was" for n in range(found)}, planted={k: n < caught for n, k in enumerate(plants)})
            with self.subTest(found=found, caught=caught), mock.patch.object(c, "planted_errors", lambda *_: plants):
                self.assertEqual(c.still_there(self.folder, a), left)

    def test_it_ends_after_the_last_full_check(self):
        for n in range(1, c.FULL_CHECKS + 1):
            self.draft("[c01.0002] Restore one file every month.", self.GOOD[1])
            with mock.patch.object(c, "LAST_ISSUE", 9):
                name = c.make_sheets(self.folder)[0]
                k = int(name.split(".")[1])
                self.verdicts(k, _0002=self.ISSUE)
                self.fix(k + 1)
                text = c.advice(self.folder)
                self.assertEqual("recheck" in text, n < c.FULL_CHECKS, text)
                if n < c.FULL_CHECKS:
                    c.recheck(self.folder)
        self.assertIn("tell the user", text)

    # report and status
    def test_report_says_how_it_ended(self):
        c.build(self.folder, self.dir / "out")
        self.assertIn("Accuracy check: not done", c.report(self.folder, self.dir / "out"))
        self.raise_issue()
        c.build(self.folder, self.dir / "out")
        text = c.report(self.folder, self.dir / "out")
        self.assertIn("Accuracy check: 4 of 4 paragraphs", text)
        self.assertIn("Paragraphs with a problem: 1 (0 fixed, 0 withdrawn, 1 put back in full)", text)
        self.assertIn("put back in full because the accuracy check was not satisfied: 1 (c01.0002)", text)
        self.draft(*self.GOOD)
        c.build(self.folder, self.dir / "out")
        self.assertIn("Not checked: c01.0002", c.report(self.folder, self.dir / "out"))
        c.make_sheets(self.folder)
        self.verdicts(2, only=["0002"])
        self.assertIn("1 (1 fixed, 0 withdrawn, 0 put back in full)", c.report(self.folder, self.dir / "out"))

    def test_status_line(self):
        self.assertIn("Accuracy: 0 of 1 chunks done, to do: c01-01", c.status(self.folder, self.dir / "out"))
        c.make_sheets(self.folder)
        self.verdicts()
        self.assertIn("Accuracy: done", c.status(self.folder, self.dir / "out"))
        c.write(self.folder / "verdicts/c01-01.1.txt", "c01.00")
        self.assertIn("Accuracy: c01-01.1.txt line 1", c.status(self.folder, self.dir / "out"))
        (self.folder / "drafts/c01-01.txt").unlink()
        self.assertIn("Accuracy: finish the drafts first", c.status(self.folder, self.dir / "out"))


class Report(Case):
    def finished(self, files=None, drafts=("c01.0001", 30), more=("c02.0001", 50), toc=None, plan=""):
        """Two chapters of 100 and 200 words, cut to 30 and 50."""
        work = self.work(files or {"a.xhtml": para(100), "b.xhtml": para(200)}, toc)
        for i, n in (drafts, more):
            ch = i.split(".")[0]
            c.write(work / f"marks/{ch}-01.txt", "".join(f"{x} P said\n" for x in c.main_chunks(work)[f"{ch}-01"]))
            ids = "+".join(x.split(".")[1] for x in c.main_chunks(work)[f"{ch}-01"])
            c.write(work / f"drafts/{ch}-01.txt", f"[{ch}.{ids}] " + "word " * n)
        c.write(work / "plan.txt", plan)
        return work

    def rows(self, text):
        """The table as {title: [original, condensed, kept]}."""
        table = text.split("\n\n")[0].splitlines()[1:]
        return {m[1].strip(): m[2].split() for m in (re.match(r"(.+?)\s{2,}(.+)", x) for x in table)}

    def test_report_rows(self):
        work = self.finished()
        out = c.build(work, self.dir / "out")
        text = c.report(work, self.dir / "out")
        self.assertEqual(self.rows(text), {"Chapter 1": ["100", "30", "30%"], "Chapter 2": ["200", "50", "25%"],
                                           "Main text": ["300", "80", "27%"], "Whole file": ["300", "80", "27%"]})
        self.assertEqual((self.dir / "out" / f"{out.stem} - report.txt").read_text("utf-8"), text)

    def test_report_counts_the_files(self):
        work = self.finished()
        c.build(work, self.dir / "out")
        before = c.report(work, self.dir / "out")
        c.write(work / "drafts/c01-01.txt", "[c01.0001] Changed.")
        self.assertEqual(c.report(work, self.dir / "out"), before)

    def test_split_chapter_is_one_row(self):
        files = {"a.xhtml": para(60), "a2.xhtml": para(40), "b.xhtml": para(200), "z.xhtml": para(10)}
        work = self.finished(files, toc=[(0, "First", "a.xhtml"), (0, "Second", "b.xhtml"), (0, "Bibliography", "z.xhtml")])
        c.build(work, self.dir / "out")
        self.assertEqual(self.rows(c.report(work, self.dir / "out")),
                         {"First": ["100", "30", "30%"], "Second": ["200", "50", "25%"],
                          "Main text": ["300", "80", "27%"], "Whole file": ["310", "80", "26%"]})

    def test_report_of_equal_titles(self):
        work = self.finished(toc=[(0, "Notes to self", "a.xhtml"), (0, "Notes to self", "b.xhtml")])
        c.build(work, self.dir / "out")
        text = c.report(work, self.dir / "out")
        self.assertRegex(text, r"Notes to self +100 +30 +30%\nNotes to self +200 +50 +25%")

    def test_report_lists_what_happened(self):
        work = self.finished({"a.xhtml": para(100) + para(5, "v"), "b.xhtml": para(200)}, plan="REPEAT c02.0001 c01.0001")
        c.write(work / "drafts/c01-01.txt", "[c01.0001] " + "word " * 10)
        c.check_drafts(work)
        c.check_drafts(work)
        c.write(work / "reasons.txt", "c01-01 the words are all the same")
        c.build(work, self.dir / "out")
        text = c.report(work, self.dir / "out")
        self.assertRegex(text, r"c01-01: 2 times, last for: .*c01\.0002 is not covered.*\n.*the words are all the same")
        self.assertIn("Points put back in full because the draft missed them: 1 (c01.0002)", text)
        self.assertIn("Repeats merged: 1", text)
        self.assertNotIn("Index", text)

    def test_report_before_build(self):
        with self.assertRaisesRegex(c.BookError, "not built"):
            c.report(self.finished(), self.dir / "out")

    def test_status_after_interruption(self):
        work = self.work({"a.xhtml": para(5) + para(5), "b.xhtml": para(5)})
        c.write(work / "marks/c01-01.txt", "c01.0001 P one\n")  # its last line is missing
        c.write(work / "marks/c02-01.txt", "c02.0001 P two\n")
        text = c.status(work, self.dir / "out")
        self.assertIn("Marks: 1 of 2 chunks done, to do: c01-01", text)
        self.assertFalse((work / "log.tsv").exists())
        self.assertFalse((work / "points.txt").exists())
        c.write(work / "marks/c01-01.txt", "c01.0001 P one\nc01.00")
        self.assertIn("to do: c01-01", c.status(work, self.dir / "out"))

    def test_status_says_how_much_is_kept(self):
        work = self.finished()  # 30 of 100 and 50 of 200 words
        self.assertIn("Length: 27% kept in 2 of 2 chunks", c.status(work, self.dir / "out"))
        (work / "marks/c02-01.txt").unlink()  # one trial chunk, and nothing else is marked yet
        self.assertIn("Length: 30% kept in 1 of 2 chunks", c.status(work, self.dir / "out"))
        (work / "drafts/c01-01.txt").unlink()
        self.assertIn("Length: nothing written yet", c.status(work, self.dir / "out"))

    def test_status_of_each_stage(self):
        work = self.finished(drafts=("c01.0001", 60), more=("c02.0001", 120))
        draft = (work / "drafts/c02-01.txt").read_text("utf-8")
        (work / "drafts/c02-01.txt").unlink()
        (work / "plan.txt").unlink()
        text = c.status(work, self.dir / "out")
        self.assertIn("Marks: done", text)
        self.assertIn("Plan: to do", text)
        self.assertIn("Drafts: 1 of 2 chunks done, to do: c02-01", text)
        self.assertIn("Book: not built", text)
        c.write(work / "drafts/c02-01.txt", draft)
        c.write(work / "plan.txt", "")
        out = c.build(work, self.dir / "out")
        text = c.status(work, self.dir / "out")
        for line in ("Plan: done", "Drafts: done", f"Book: built, {out}"):
            self.assertIn(line, text)
        os.utime(work / "drafts/c02-01.txt", (out.stat().st_mtime + 5,) * 2)
        self.assertIn("Book: out of date", c.status(work, self.dir / "out"))


if __name__ == "__main__":
    unittest.main()
