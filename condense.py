"""Condense an EPUB: everything mechanical. See CLAUDE.md."""
import argparse
import hashlib
import html.entities
import json
import os
import posixpath
import re
import sys
import uuid
import zipfile
from bisect import bisect_left
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path
from urllib.parse import quote, unquote
from xml.etree import ElementTree as ET
from xml.etree.ElementTree import Element

HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOCKS = HEADINGS | set("address article aside blockquote body caption center dd details div dl dt fieldset figcaption "
                        "figure footer form header hr li main nav ol p pre section summary table tbody td tfoot th "
                        "thead tr ul".split())
ATOMS = set("img svg image math audio video object iframe".split())
SKIP = {"script", "style"}
FONT_ONLY = {"http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"}
EPUB_TYPE = "{http://www.idpf.org/2007/ops}type"
TocEntry = tuple[int, str, str]  # depth, label, "file#anchor" with the path decoded


class BookError(Exception):
    """Something the user has to know about; the message is shown as is."""


@dataclass
class Block:
    id: str
    file: str
    el: Element
    kind: str  # text | image | table | note
    text: str = ""


@dataclass
class Chapter:
    id: str
    title: str
    role: str  # main | keep | drop | index
    blocks: list[Block]


@dataclass
class Book:
    path: Path
    raw: dict[str, bytes]
    opf: str
    trees: dict[str, Element] = field(default_factory=dict)
    spine: list[str] = field(default_factory=list)
    toc: list[TocEntry] = field(default_factory=list)
    chapters: list[Chapter] = field(default_factory=list)
    tokens: dict[str, Element] = field(default_factory=dict)      # "{img:3}" -> original element
    notes: dict[int, list[Block]] = field(default_factory=dict)   # note number -> its blocks
    refs: dict[Element, int] = field(default_factory=dict)        # footnote marker -> note number
    ids: dict[tuple[str, str], Element] = field(default_factory=dict)
    owner: dict[Element, Block] = field(default_factory=dict)     # any element inside a block -> the block
    order: dict[Element, int] = field(default_factory=dict)       # position in reading order

    @property
    def blocks(self) -> list[Block]:
        return [b for ch in self.chapters for b in ch.blocks]


# ---------- XML helpers

def tag(el: Element) -> str:
    return el.tag.rsplit("}", 1)[-1].lower() if isinstance(el.tag, str) else ""


def parse_xml(name: str, data: bytes) -> Element:
    def entity(m):
        char = html.entities.html5.get(m[1].decode() + ";")
        if char is None or m[1] in (b"amp", b"lt", b"gt", b"quot", b"apos"):
            return m[0]
        return "".join(f"&#{ord(ch)};" for ch in char).encode()
    try:
        return ET.fromstring(re.sub(rb"&([A-Za-z][A-Za-z0-9]*);", entity, data))
    except ET.ParseError as e:
        raise BookError(f"{name} is not valid XHTML ({e})")


def plain(el: Element) -> str:
    if tag(el) in SKIP:
        return ""
    return (el.text or "") + "".join(plain(c) + (c.tail or "") for c in el)


def letters(text: str) -> str:
    return re.sub(r"\s", "", text)


def resolve(base: str, href: str) -> tuple[str, str] | None:
    """(file, anchor) for a link inside the book, None for a web link."""
    if re.match(r"[A-Za-z][\w+.-]*:", href):
        return None
    path, _, anchor = href.partition("#")
    file = posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(path))) if path else base
    return file, unquote(anchor)


# ---------- Inline text

def escape(text: str) -> str:
    return re.sub(r"([\\*{])", r"\\\1", text)


def visible(text: str) -> str:
    """Marked-up text as a reader sees it."""
    text = re.sub(r"(?<!\\)\{(?:img|note|link):\d+\}", "", text).replace("{br}", " ")
    text = re.sub(r"(?<!\\)\{su[pb]:([^}]*)\}", r"\1", text)
    return re.sub(r"\\(.)|\*+", lambda m: m[1] or "", text)


def words(text: str) -> int:
    return len(visible(text).split())


# ---------- Reading a book

def find_blocks(el: Element, out: list[Element]) -> None:
    """Collect the innermost elements that hold text, wrapping loose text so nothing is missed."""
    if tag(el) in SKIP:
        return
    blockish = {c for c in el if any(tag(x) in BLOCKS for x in c.iter())}
    if tag(el) == "table" or not blockish:
        if plain(el).strip() or any(tag(x) in ATOMS for x in el.iter()):
            out.append(el)
        return
    children, wrapped, run = [], set(), None
    ns = el.tag.rpartition("}")[0]
    for child, text in [(None, el.text)] + [(c, c.tail) for c in el]:
        if child in blockish:
            children, run = children + [child], None
        if run is None:
            run = Element((ns + "}" if ns else "") + ("li" if tag(el) in ("ul", "ol") else "div"))
            children.append(run)
        if child is not None and child not in blockish:
            run.append(child)
        elif len(run) == 0:
            run.text = text
    for i, c in reversed(list(enumerate(children))):
        if c in blockish:
            continue
        if plain(c).strip() or any(tag(x) in ATOMS for x in c.iter()):
            wrapped.add(c)
        else:
            children[i:i + 1] = list(c)  # only whitespace and empty anchors: no wrapper needed
    if wrapped:
        el.text = None
        for c in blockish:
            c.tail = None
        el[:] = children
    for c in list(el):
        if c in wrapped:
            out.append(c)
        elif c in blockish:
            find_blocks(c, out)


def suggest_role(title: str) -> str:
    t = title.strip(" .:").lower()
    if re.search(r"^(references|(selected )?bibliography|works cited|next reads)$|^(also by|other books)\b", t):
        return "drop"
    if re.search(r"^(\w+ )?index$", t):
        return "index"
    if re.search(r"^(cover|title|title page|half ?title( page)?|((table of|detailed) )?contents|dedication|epigraph|reviews?|"
                 r"praise|publisher|front matter|(end|foot)?notes|list of (illustrations|figures|tables|plates))$|"
                 r"^(copyright|acknowledge?ments?|about the author|praise for|(the )?(full )?project gutenberg)\b", t):
        return "keep"
    return "main"


def read_archive(path: Path) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(path) as z:
            raw = {n: z.read(n) for n in z.namelist() if not n.endswith("/")}
    except (zipfile.BadZipFile, RuntimeError, OSError) as e:
        raise BookError(f"{path} can't be opened as an EPUB ({e})")
    algorithms = set()
    if "META-INF/encryption.xml" in raw:
        tree = parse_xml("META-INF/encryption.xml", raw["META-INF/encryption.xml"])
        algorithms = {e.get("Algorithm") for e in tree.iter() if tag(e) == "encryptionmethod"}
    if "META-INF/rights.xml" in raw or algorithms - FONT_ONLY:
        raise BookError(f"{path.name} is copy-protected, so its text can't be read")
    return raw


def read_toc(raw: dict[str, bytes], opf: str, manifest: list[Element]) -> list[TocEntry]:
    toc = []

    def add(depth, label, base, href):
        target = resolve(base, href)
        if target:
            toc.append((depth, " ".join(label.split()), target[0] + ("#" + target[1] if target[1] else "")))

    def ncx(el, depth):
        for p in el:
            if tag(p) == "navpoint":
                label = next((plain(x) for x in p if tag(x) == "navlabel"), "")
                src = next((x.get("src") for x in p if tag(x) == "content"), None)
                if src:
                    add(depth, label, name, src)
                ncx(p, depth + 1)

    def nav(el, depth):
        for li in (x for x in el if tag(x) == "li"):
            link = next((x for x in li.iter() if tag(x) == "a" and x.get("href")), None)
            label = next((x for x in li if tag(x) in ("a", "span")), link)
            if link is not None:
                add(depth, plain(label), name, link.get("href"))
            for ol in (x for x in li if tag(x) == "ol"):
                nav(ol, depth + 1)

    paths = {"ncx": [], "nav": []}
    for item in manifest:
        name = resolve(opf, item.get("href", ""))[0]
        if item.get("media-type") == "application/x-dtbncx+xml":
            paths["ncx"].append(name)
        if "nav" in (item.get("properties") or "").split():
            paths["nav"].append(name)
    for name in paths["ncx"]:
        for m in (e for e in parse_xml(name, raw.get(name, b"<x/>")).iter() if tag(e) == "navmap"):
            ncx(m, 0)
    if not toc:
        for name in paths["nav"]:
            for n in (e for e in parse_xml(name, raw.get(name, b"<x/>")).iter() if tag(e) == "nav"):
                if n.get(EPUB_TYPE, "toc") == "toc":
                    for ol in (x for x in n if tag(x) == "ol"):
                        nav(ol, 0)
    return toc


def load_book(path: Path) -> Book:
    path = Path(path)
    raw = read_archive(path)
    if "META-INF/container.xml" not in raw:
        raise BookError(f"{path.name} is not an EPUB: it has no META-INF/container.xml")
    container = parse_xml("META-INF/container.xml", raw["META-INF/container.xml"])
    opf = next((e.get("full-path") for e in container.iter() if tag(e) == "rootfile"), None)
    if opf not in raw:
        raise BookError(f"{path.name} is not a complete EPUB: its package file is missing")
    book = Book(path, raw, opf)
    package = parse_xml(opf, raw[opf])
    manifest = {e.get("id"): e for e in package.iter() if tag(e) == "item"}
    for ref in (e for e in package.iter() if tag(e) == "itemref"):
        item = manifest.get(ref.get("idref"))
        if item is None or "html" not in item.get("media-type", ""):
            continue
        name = resolve(opf, item.get("href"))[0]
        if name not in raw:
            raise BookError(f"{path.name} is damaged: {name} is missing")
        book.spine.append(name)
    book.toc = read_toc(raw, opf, list(manifest.values()))

    blocks = []
    for name in book.spine:
        tree = book.trees[name] = parse_xml(name, raw[name])
        body = next((e for e in tree.iter() if tag(e) == "body"), None)
        if body is None:
            continue
        before, found = letters(plain(body)), []
        find_blocks(body, found)
        after = "".join(letters(plain(e)) for e in found)
        if before != after:
            at = next((i for i, (x, y) in enumerate(zip(before, after)) if x != y), min(len(before), len(after)))
            raise BookError(f"Some text in {name} could not be extracted, near “{before[max(0, at - 20):at + 40]}”")
        for e in found:
            kind = "table" if tag(e) == "table" else "text" if plain(e).strip() else "image"
            blocks.append(Block("", name, e, kind))
        for e in tree.iter():
            book.order[e] = len(book.order)
            anchor = e.get("id") or (e.get("name") if tag(e) == "a" else None)
            if anchor:
                book.ids.setdefault((name, anchor), e)
    for b in blocks:
        for e in b.el.iter():
            book.owner[e] = b
    book.chapters = split_chapters(book, blocks)
    book.refs = find_notes(book, blocks)
    counts = Counter()
    for b in blocks:
        b.text = get_text(book, b, counts)
    return book


def block_at(book: Book, blocks: list[Block], target: tuple[str, str]) -> int | None:
    """Index of the block holding the target, or of the first one after it."""
    file, anchor = target
    if file not in book.trees:
        return None
    el = book.ids.get((file, anchor), book.trees[file])
    if el in book.owner:
        el = book.owner[el].el
    return bisect_left(blocks, book.order[el], key=lambda b: book.order[b.el])


def split_chapters(book: Book, blocks: list[Block]) -> list[Chapter]:
    tops = sum(d == 0 for d, _, _ in book.toc)
    starts, group = [], False
    for depth, label, target in book.toc:
        if depth == 0:
            group = bool(re.match(r"(part|book|volume|section|unit|appendices)\b", label, re.I)) or tops == 1
        if depth == 0 or (depth == 1 and group):
            file, _, anchor = target.partition("#")
            at = block_at(book, blocks, (file, anchor))
            if at is not None:
                starts.append((at, label))
    if not starts:
        for name in book.spine:
            own = [b for b in blocks if b.file == name]
            if own:
                heading = next((plain(b.el) for b in own if tag(b.el) in HEADINGS), posixpath.basename(name))
                starts.append((blocks.index(own[0]), " ".join(heading.split())))
    starts.sort(key=lambda s: s[0])
    if starts and starts[0][0] > 0:
        starts.insert(0, (0, "Front matter"))
    ends = [s[0] for s in starts[1:]] + [len(blocks)]
    chapters = [Chapter("", title, suggest_role(title), blocks[a:z]) for (a, title), z in zip(starts, ends) if z > a]
    width = 3 if len(chapters) > 99 else 2
    for i, ch in enumerate(chapters, 1):
        ch.id = f"c{i:0{width}}"
        for j, b in enumerate(ch.blocks, 1):
            b.id = f"{ch.id}.{j:04}"
    return chapters


def find_notes(book: Book, blocks: list[Block]) -> dict[Element, int]:
    """Number the footnote markers. A marker is a short link to a later block that links back."""
    refs, numbers = {}, {}

    def target(b, a):
        to = resolve(b.file, a.get("href")) if tag(a) == "a" and a.get("href") else None
        return book.ids.get(to) if to else None

    for b in blocks:
        for a in b.el.iter():
            el = target(b, a)
            if el is None:
                continue
            if el in book.owner:
                note = [book.owner[el]]
            else:
                note = [book.owner[x] for x in el.iter() if x in book.owner and book.owner[x].el is x]
                note = note or blocks[block_at(book, blocks, resolve(b.file, a.get("href"))):][:1]
            if not note or note[0] is b or tag(note[0].el) in HEADINGS:
                continue
            back = any(book.owner.get(target(n, x)) is b for n in note for x in n.el.iter())
            if a.get(EPUB_TYPE) == "noteref" or (back and len(plain(a).strip()) <= 5 and book.order[el] > book.order[a]):
                n = refs[a] = numbers.setdefault(note[0].id, len(numbers) + 1)
                book.notes[n] = note
                for x in note:
                    x.kind = "note"
    return refs


def get_text(book: Book, block: Block, counts: Counter) -> str:
    """The block as one line of marked-up text. set_text is the way back."""
    refs = book.refs
    if block.kind == "table":
        rows = [[" ".join(plain(d).split()) for d in r if tag(d) in ("td", "th")] for r in block.el.iter() if tag(r) == "tr"]
        return escape(" / ".join(" | ".join(r) for r in rows))
    runs = []  # (text, (italic, bold))

    def token(kind, el, n=None):
        counts[kind] += n is None
        name = f"{{{kind}:{n or counts[kind]}}}"
        book.tokens[name] = el
        return name

    def walk(e, style):
        t = tag(e)
        if t in SKIP:
            return
        inner_refs = [x for x in e.iter() if x in refs]
        if e in refs:
            return runs.append((token("note", e, refs[e]), style))
        if t in ("sup", "sub"):
            if len(inner_refs) == 1 and plain(e).strip() == plain(inner_refs[0]).strip():
                return runs.append((token("note", e, refs[inner_refs[0]]), style))
            if not inner_refs:
                return runs.append((f"{{{t}:{escape(plain(e).strip())}}}" if plain(e).strip() else "", style))
        if t in ATOMS:
            return runs.append((token("img", e), style))
        if t == "br":
            return runs.append(("{br}", style))
        style_in = (style[0] or t in ("i", "em"), style[1] or t in ("b", "strong"))
        link = token("link", e) if t == "a" and e.get("href") and plain(e).strip() else None
        if link:
            runs.append(("[", style))
        children(e, style_in)
        if link:
            runs.append(("]" + link, style))

    def children(e, style):
        runs.append((escape(e.text or ""), style))
        for x in e:
            walk(x, style)
            runs.append((escape(x.tail or ""), style))

    if tag(block.el) in ATOMS:
        walk(block.el, (False, False))
    else:
        children(block.el, (False, False))
    out, now = "", (False, False)
    for text, style in [r for r in runs if r[0]] + [("", (False, False))]:
        out += "*" * ((style[0] != now[0]) + 2 * (style[1] != now[1])) + text
        now = style
    return re.sub(r"[ \t\r\n\f]+", " ", out).strip(" ")


# ---------- The work folder

ROLES = ("main", "keep", "drop", "index")


def make_chunks(ch: Chapter) -> list[list[Block]]:
    """About 4,000 words each, at most 5,000, cut at headings where possible."""
    blocks = [b for b in ch.blocks if b.kind != "note"]
    if not blocks:
        return []
    total = [0]
    for b in blocks:
        total.append(total[-1] + words(b.text))
    if total[-1] <= 5000:
        return [blocks]
    heads = [i for i in range(1, len(blocks)) if tag(blocks[i].el) in HEADINGS]
    for parts in range(-(-total[-1] // 4000), len(blocks) + 1):
        cuts = {0, len(blocks)}
        for k in range(1, parts):
            ideal = total[-1] * k / parts
            near = [i for i in heads if abs(total[i] - ideal) <= 800] or range(1, len(blocks))
            cut = min(near, key=lambda i: abs(total[i] - ideal))
            while cut > 1 and tag(blocks[cut - 1].el) in HEADINGS:
                cut -= 1
            cuts.add(cut)
        cuts = sorted(cuts)
        chunks = [blocks[a:z] for a, z in zip(cuts, cuts[1:])]
        if all(total[z] - total[a] <= 5000 or z - a == 1 for a, z in zip(cuts, cuts[1:])):
            break
    return chunks


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8", newline="\n")


def read_info(work: Path) -> dict[str, str]:
    """Where the original book is, seen from the work folder, and its checksum."""
    path = Path(work) / "book.json"
    try:
        info = json.loads(path.read_text("utf-8"))
        return {"source": info["source"], "sha256": info["sha256"]}
    except (OSError, ValueError, KeyError, TypeError):
        raise BookError(f"{path} is missing or damaged. Rename or delete {work} and run extract again.")


def extract(epub: Path, root=Path("work")) -> Path:
    epub = Path(epub).resolve()
    book = load_book(epub)
    work = Path(root) / re.sub(r"[\W_]+", "-", epub.stem.lower()).strip("-")[:40].strip("-")
    sha = hashlib.sha256(epub.read_bytes()).hexdigest()
    if (work / "book.json").exists():
        if read_info(work)["sha256"] != sha:
            raise BookError(f"{work} already holds work on a different book or version. Rename or delete it to start over.")
        return work
    for ch in book.chapters:
        for i, part in enumerate(make_chunks(ch), 1):
            write(work / f"chunks/{ch.id}-{i:02}.txt", "".join(f"{b.id} {b.text}\n" for b in part))
    write(work / "chapters.tsv", "".join(
        f"{ch.id}\t{ch.role}\t{sum(words(b.text) for b in ch.blocks)}\t{ch.title}\n" for ch in book.chapters))
    for folder in ("marks", "drafts"):
        (work / folder).mkdir(exist_ok=True)
    try:
        source = Path(os.path.relpath(epub, work.resolve())).as_posix()  # so that an example works on any computer
    except ValueError:  # Windows: another drive
        source = str(epub)
    write(work / "book.json", json.dumps({"source": source, "sha256": sha}, ensure_ascii=False))  # last: marks it complete
    return work


def read_roles(work: Path) -> dict[str, str]:
    path = Path(work) / "chapters.tsv"
    if not path.exists():
        raise BookError(f"{work} is not a work folder. Run extract first.")
    roles = {}
    for n, line in lines_of(path):
        ch, tab, rest = line.partition("\t")
        if not tab:
            raise BookError(f"chapters.tsv line {n}: the columns have to be separated by tabs, found “{line[:60]}”")
        role = roles[ch] = rest.split("\t")[0]
        if role not in ROLES:
            raise BookError(f"chapters.tsv: {ch} has the unknown role “{role}”. Use {', '.join(ROLES)}.")
    return roles


def open_work(work: Path) -> Book:
    roles = read_roles(work)
    info = read_info(work)
    source = (Path(work) / info["source"]).resolve()
    if not source.exists():
        raise BookError(f"The original book was not found at {source}")
    if hashlib.sha256(source.read_bytes()).hexdigest() != info["sha256"]:
        raise BookError(f"{source.name} has changed since it was extracted")
    book = load_book(source)
    for ch in book.chapters:
        ch.role = roles.get(ch.id, ch.role)
    return book


def main_chunks(work: Path) -> dict[str, list[str]]:
    roles = read_roles(work)
    return {f.stem: [line.split(" ", 1)[0] for line in f.read_text("utf-8").splitlines()]
            for f in sorted((Path(work) / "chunks").glob("*.txt")) if roles.get(f.stem.split("-")[0]) == "main"}


def log(work: Path, chunk: str, stage: str, level: str, message: str) -> None:
    with open(Path(work) / "log.tsv", "a", encoding="utf-8", newline="\n") as f:
        f.write(f"{chunk}\t{stage}\t{level}\t{message}\n")


@dataclass
class Draft:
    ids: list[str]
    text: str


def lines_of(path: Path):
    for n, line in enumerate(path.read_text("utf-8-sig").splitlines(), 1):
        if line.strip():
            yield n, line.strip()


def read_drafts(path: Path) -> list[Draft]:
    drafts = []
    for n, line in lines_of(path):
        m = re.match(r"\[(c\d+)\.(\d+(?:\+(?:c\d+\.)?\d+)*)\]\s*(.+)", line)
        if not m:
            raise BookError(f"{path.name} line {n}: expected “[c01.0001+0002] text”, found “{line[:60]}”")
        ids = [i if "." in i else f"{m[1]}.{i}" for i in m[2].split("+")]
        drafts.append(Draft(ids, m[3]))
    return drafts


def mark_lines(path: Path, example="c01.0001 P statement", number=r"c\d+\.\d+") -> list[tuple[str, str, str]]:
    rows = []
    for n, line in lines_of(path):
        m = re.match(rf"({number})\s+(\S+)\s*(.*)", line)
        if not m:
            raise BookError(f"{path.name} line {n}: expected “{example}”, found “{line[:60]}”")
        rows.append((m[1], m[2], m[3]))
    return rows


def read_marks(path: Path) -> dict[str, tuple[str, str]]:
    return {i: (mark, statement) for i, mark, statement in mark_lines(path)}


def read_plan(work: Path) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """REPEAT lines as {paragraph: the one that makes the point in full}, and LINK pairs. Other lines are comments."""
    repeats, links, path = {}, [], Path(work) / "plan.txt"
    for n, line in lines_of(path) if path.exists() else ():
        if line.startswith(("REPEAT", "LINK")):
            m = re.match(r"(REPEAT|LINK)\s+(c\d+\.\d+)\s+(c\d+\.\d+)", line)
            if not m:
                raise BookError(f"plan.txt line {n}: expected “{line.split()[0]} c07.0012 c02.0040”, found “{line[:60]}”")
            if m[1] == "REPEAT":
                repeats[m[2]] = m[3]
            else:
                links.append((m[2], m[3]))
    return repeats, links


# ---------- Checking the agent's work

KEEP_POINT, KEEP_EXAMPLE = 0.7, 0.5  # share of the words expected to stay, measured on chapters of three books
DRIFT, DRIFT_WORDS = 1 / 5, 20  # how far off a draft may be: a fifth, or 20 words in tiny chunks


@dataclass
class Issue:
    chunk: str
    level: str  # FAIL: has to be fixed | FLAG: fix it or give a reason | LOOK: a hint to judge
    message: str


def pick_chunks(work: Path, chunks: list[str] | None) -> dict[str, list[str]]:
    every = main_chunks(work)
    if not every:
        raise BookError("No chapter has the role main in chapters.tsv, so there is nothing to condense")
    for k in chunks or ():
        if k not in every:
            raise BookError(f"There is no chunk {k} to condense in {work}")
    return {k: every[k] for k in chunks} if chunks else every


NOT_YET = "nothing written yet"


def record_issues(work: Path, stage: str, issues: list[Issue]) -> None:
    """One line per chunk, so that the report can say how often a chunk was sent back."""
    for chunk in dict.fromkeys(i.chunk for i in issues if i.message != NOT_YET):
        found = [i for i in issues if i.chunk == chunk]
        log(work, chunk, stage, min(i.level for i in found), "; ".join(i.message for i in found))  # FAIL sorts before FLAG


def empty_sections(book: Book, every: dict[str, list[str]], done, mark, kept: set[str]):
    """Headings that would be left with nothing under them, as (chunk, message). A section can run over several
    chunks, so this looks only at sections whose chunks are all in done."""
    by_id = {b.id: b for b in book.blocks}
    for ch in book.chapters:
        home = {i: k for k in every if k.split("-")[0] == ch.id for i in every[k]}
        ids = list(home)
        heads = [n for n, i in enumerate(ids) if mark(i) == "H"]
        for n, end in zip(heads, heads[1:] + [len(ids)]):
            here = tag(by_id[ids[n]].el)
            after = tag(by_id[ids[end]].el) if end < len(ids) else ""
            leads_into_subsections = here in HEADINGS and after in HEADINGS and after > here
            complete = all(home[i] in done for i in ids[n:end])
            if complete and end > n + 1 and not kept & set(ids[n + 1:end]) and not leads_into_subsections:
                yield home[ids[n]], f"the section {ids[n]} “{visible(by_id[ids[n]].text)[:50]}” ends up empty: keep a sentence or two of it"


def check_marks(work: Path, chunks: list[str] | None = None, record=True) -> list[Issue]:
    work, issues = Path(work), []
    every, done, marks = main_chunks(work), set(), {}
    book = open_work(work)
    for chunk, ids in pick_chunks(work, chunks).items():
        fail = lambda message: issues.append(Issue(chunk, "FAIL", message))
        path = work / f"marks/{chunk}.txt"
        if not path.exists():
            fail(NOT_YET)
            continue
        try:
            rows = mark_lines(path)
        except BookError as e:
            fail(str(e))
            continue
        done.add(chunk)
        marks |= {i: m for i, m, _ in rows}
        seen = Counter(i for i, _, _ in rows)
        for i in ids:
            if i not in seen:
                fail(f"{i} has no mark")
        for i, n in seen.items():
            if i not in ids:
                fail(f"{i} is not in this chunk")
            elif n > 1:
                fail(f"{i} is marked more than once")
        for i, mark, statement in rows:
            if mark not in ("H", "P", "E", "F"):
                fail(f"{i} has the unknown mark {mark}: use H, P, E or F")
            elif mark == "F" and not statement:
                fail(f"{i} is marked F but does not say why it can go")
            elif mark in "PE" and not statement:
                fail(f"{i} is marked {mark} but has no statement of what it says")
            elif mark in "PE" and len(statement.split()) > 15:
                fail(f"{i}: the statement has {len(statement.split())} words, the limit is 15")
    for chunk, message in empty_sections(book, every, done, marks.get, {i for i, m in marks.items() if m in ("P", "E")}):
        issues.append(Issue(chunk, "FAIL", message))
    if record:
        record_issues(work, "marks", issues)
    if record and not issues and not chunks:
        points = ""
        for ch in book.chapters:
            if ch.role == "main":
                points += f"## {ch.id} {ch.title}\n"
                for k in (k for k in every if k.split("-")[0] == ch.id):
                    points += "".join(f"{i} {m} {s}\n" for i, m, s in mark_lines(work / f"marks/{k}.txt") if m in "PE")
        write(work / "points.txt", points)
    return issues


def expected_words(blocks: list[Block], marks: dict[str, tuple[str, str]], repeats: dict[str, str]) -> float:
    share = {"P": KEEP_POINT, "E": KEEP_EXAMPLE}
    return sum(words(b.text) * share.get(marks[b.id][0], 0) for b in blocks if b.kind == "text" and b.id in marks and b.id not in repeats)


def forecast(work: Path) -> tuple[int, int, int]:
    """Words in the chapters to condense, words of filler, and the words expected to be left."""
    by_id = {b.id: b for b in open_work(work).blocks}
    repeats, _ = read_plan(work)
    total = filler = expected = 0
    for chunk, ids in main_chunks(work).items():
        marks = read_marks(Path(work) / f"marks/{chunk}.txt")
        blocks = [by_id[i] for i in ids]
        total += sum(words(b.text) for b in blocks)
        filler += sum(words(b.text) for b in blocks if marks[b.id][0] == "F")
        carried = [b for b in blocks if marks[b.id][0] == "H" or (b.kind != "text" and marks[b.id][0] != "F")]
        expected += expected_words(blocks, marks, repeats) + sum(words(b.text) for b in carried)
    return total, filler, round(expected)


def kept_so_far(work: Path) -> str:
    """How much stays in the chunks that have a draft. Not shown to a writer: the content decides, not a number."""
    work, by_id, done, was, now = Path(work), {b.id: b for b in open_work(work).blocks}, [], 0, 0
    for chunk, ids in main_chunks(work).items():
        if (work / f"marks/{chunk}.txt").exists() and (work / f"drafts/{chunk}.txt").exists():
            marks = read_marks(work / f"marks/{chunk}.txt")
            carried = [by_id[i] for i in ids if marks.get(i, ("P",))[0] == "H" or (by_id[i].kind != "text" and marks.get(i, ("P",))[0] != "F")]
            done.append(chunk)
            was += sum(words(by_id[i].text) for i in ids)
            now += sum(words(b.text) for b in carried) + sum(words(d.text) for d in read_drafts(work / f"drafts/{chunk}.txt"))
    return f"Length: {f'{now / max(1, was):.0%} kept in {len(done)} of {len(main_chunks(work))} chunks' if done else 'nothing written yet'}"


def check_drafts(work: Path, chunks: list[str] | None = None, record=True) -> list[Issue]:
    work, issues = Path(work), []
    every, picked = main_chunks(work), pick_chunks(work, chunks)
    book = open_work(work)
    by_id = {b.id: b for b in book.blocks}
    marks = {}
    for chunk in every:
        if (work / f"marks/{chunk}.txt").exists():
            marks |= read_marks(work / f"marks/{chunk}.txt")
    repeats, links = read_plan(work)
    reasons = {line.split(" ", 1)[0] for _, line in lines_of(work / "reasons.txt")} if (work / "reasons.txt").exists() else set()
    mark = lambda i: marks.get(i, ("", ""))[0]
    kept = set()  # blocks that will be in the condensed book, over all drafts read
    drafts = {}

    def fail(chunk, message):
        issues.append(Issue(chunk, "FAIL", message))

    def flag(chunk, message):
        if chunk not in reasons:
            issues.append(Issue(chunk, "FLAG", message))

    for chunk, ids in picked.items():
        path = work / f"drafts/{chunk}.txt"
        if not path.exists():
            fail(chunk, NOT_YET)
            continue
        try:
            drafts[chunk] = read_drafts(path)
        except BookError as e:
            fail(chunk, str(e))
            continue
        covered = Counter(i for d in drafts[chunk] for i in d.ids)
        kept |= {next((i for i in d.ids if mark(i) in ("P", "E")), "") for d in drafts[chunk]}  # a merged paragraph lands where its first one was
        for i, n in covered.items():
            if i not in ids:
                fail(chunk, f"{i} is not in this chunk")
            elif n > 1:
                fail(chunk, f"{i} is covered twice")
            elif mark(i) in ("H", "F"):
                fail(chunk, f"{i} is marked {mark(i)}, so it does not belong in a draft")
            elif by_id[i].kind != "text":
                fail(chunk, f"{i} is an image or table: the script copies those")
        for i in ids:
            if mark(i) not in ("P", "E") or by_id[i].kind != "text" or i in covered:
                continue
            if i not in repeats:
                fail(chunk, f"{i} is not covered: {marks[i][1]}")
            elif repeats[i] in repeats:
                fail(chunk, f"{i} repeats {repeats[i]}, which is itself listed as a repeat")
            elif mark(repeats[i]) not in ("P", "E"):
                fail(chunk, f"{i} repeats {repeats[i]}, which is not P or E")
        firsts = [d.ids[0] for d in drafts[chunk]]
        if firsts != sorted(firsts):
            fail(chunk, "the paragraphs are not in the order of the book")
        for d in drafts[chunk]:
            places = sorted(ids.index(i) for i in d.ids if i in ids and mark(i) in ("P", "E"))
            for i in ids[places[0]:places[-1]] if places else ():
                if mark(i) == "H":
                    fail(chunk, f"{'+'.join(d.ids)} is merged across the heading {i}")
            for token in re.findall(r"(?<!\\)\{(?:img|note|link):\d+\}", d.text):
                if token not in book.tokens:
                    fail(chunk, f"unknown token {token} in {'+'.join(d.ids)}")

        blocks = [by_id[i] for i in ids]
        length, expected = sum(words(d.text) for d in drafts[chunk]), expected_words(blocks, marks, repeats)
        if abs(length - expected) > max(expected * DRIFT, DRIFT_WORDS):
            flag(chunk, f"{length} words, but the marks suggest about {round(expected)}")
        near = {i for pair in [*links, *repeats.items()] if set(pair) & set(ids) for i in pair}
        source = " ".join(visible(by_id[i].text) for i in [*ids, *sorted(near - set(ids))] if i in by_id).lower()
        text = " ".join(visible(d.text) for d in drafts[chunk])
        names = re.findall(r"\b[A-Z][^\W\d_]{3,}", re.sub(r"(^|[.!?:]\W+)[A-Z]", lambda m: m[0].lower(), text))
        new = [x for x in dict.fromkeys(names + re.findall(r"\d+", text)) if x.lower() not in source]
        if new:
            flag(chunk, f"not in the original chunk: {', '.join(new)}")

    kept |= {i for ids in every.values() for i in ids if mark(i) in ("P", "E") and by_id[i].kind != "text"}
    for chunk, message in empty_sections(book, every, drafts, mark, kept):
        fail(chunk, message)

    if record:
        record_issues(work, "drafts", issues)
    if record and not issues and not chunks:
        condensed = ""
        for ch in book.chapters:
            parts = [k for k in every if k.split("-")[0] == ch.id]
            if not parts:
                continue
            condensed += f"## {ch.id} {ch.title}\n"
            for k in parts:
                by_first = {d.ids[0]: d for d in drafts[k]}
                for i in every[k]:
                    if i in by_first:
                        condensed += f"[{'+'.join(by_first[i].ids)}] {by_first[i].text}\n"
                    elif mark(i) == "H" or (i in kept and by_id[i].kind != "text"):
                        condensed += f"{i} {by_id[i].text}\n"
        write(work / "condensed.txt", condensed)
    return issues


# ---------- Words that limit a claim: a script can see that "often" is gone, not whether it matters

# shortcut: English only, add a list per language when a book in another language comes up
LIMITS = set("""can could may might often usually generally general normally typically sometimes occasionally mostly mainly largely
primarily some many most few several almost nearly around roughly approximately likely unlikely probably possibly perhaps maybe
seem appear apparently tend suggest said according slightly somewhat relatively fairly
partly not never without unless except only if until always all every none necessarily least merely rarely seldom frequently
commonly potentially certain""".split())
SAME = {"no": "not", "cannot": "not", "seems": "seem", "seemed": "seem", "appears": "appear", "appeared": "appear", "tends": "tend",
        "tended": "tend", "suggests": "suggest", "suggested": "suggest"}
LITTLE = set("""a an the of to in on at for and or but is are was were be been it its this that these those they them their he she his
her you your we our i as with by from so then than do does did have has had will""".split())  # says nothing about the topic


def lost_limits(short: str, originals: list[str]) -> list[tuple[str, str]]:
    """For every condensed sentence: the limiting words that are gone or new, and the original sentence it comes from."""
    def tokens(text):
        found = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text.lower().replace("’", "'"))
        return ["not" if w.endswith("n't") else SAME.get(w, w) for w in found]

    def sentences(text):
        return [s.strip() for s in re.split(r"(?<=[.!?])[”\"')]*\s+|—", visible(text)) if len(tokens(s)) > 2]

    topic = lambda text: {w[:6] for w in tokens(text)} - {w[:6] for w in LIMITS | LITTLE}
    source, found = [s for o in originals for s in sentences(o)], []
    for sentence in sentences(short):
        about = topic(sentence)
        best = max(source, key=lambda s: (len(about & topic(s)), -len(topic(s))), default="")
        if not about or len(about & topic(best)) < len(about) / 2:
            continue
        was, now = tokens(best), tokens(sentence)
        gone = [w for w in dict.fromkeys(was) if w in LIMITS and w not in now]
        new = [w for w in dict.fromkeys(now) if w in LIMITS and w not in was]
        if "will" in now and not any(w == "will" or w.endswith("'ll") for w in was):
            new.append("will")
        if gone or new:
            found.append(("; ".join(f"{name}: {', '.join(x)}" for name, x in (("gone", gone), ("new", new)) if x), best))
    return found


def check_wording(work: Path, chunks: list[str] | None = None) -> list[Issue]:
    """Hints for the writer, who has to judge each one. Most are harmless."""
    work, issues = Path(work), []
    by_id = {b.id: b for b in open_work(work).blocks}
    for chunk in pick_chunks(work, chunks):
        path = work / f"drafts/{chunk}.txt"
        if not path.exists():
            issues.append(Issue(chunk, "FAIL", NOT_YET))
            continue
        for d in read_drafts(path):
            for what, sentence in lost_limits(d.text, [by_id[i].text for i in d.ids if i in by_id]):
                home = next(i for i in d.ids if i in by_id and sentence in visible(by_id[i].text))
                issues.append(Issue(chunk, "LOOK", f"{home} {what} — {sentence}"))
    return issues


# ---------- Checking the meaning: sheets for a checker, verdicts, answers of the writer

PLANTED = 20          # known errors, to measure how many the checkers catch
LAST_ISSUE = 3        # after this many issues a paragraph goes back to the original
SHEET_WORDS = 3000    # a checker who reads more at a time misses more
# When the whole book needs another full check. Measured on one book so far: a check that found real problems in 10% of the
# paragraphs, and caught 16 of 20 planted errors, still left some behind.
REPEAT_SHARE = 0.05   # real problems in more than this share of the paragraphs
REPEAT_CAUGHT = 0.75  # or less than this share of the planted errors caught
FULL_CHECKS = 3       # then stop, and let the user decide


@dataclass
class Row:
    ids: list[str]             # the bracket it is in; empty when it was left out
    short: str                 # the condensed text, empty when it was left out
    sentences: dict[str, str]  # the original, by number: c03.0012.01, c03.0012.02, ...


@dataclass
class Verdict:
    sheet: str
    issues: list[str]        # empty: the paragraph is right
    answer: tuple[str, str]  # AGREE or DISAGREE, and why; ("", "") when the writer has not answered


@dataclass
class Accuracy:
    now: dict[str, dict[str, str]] = field(default_factory=dict)    # chunk -> paragraph -> its text in the draft, or ""
    last: dict[str, Verdict] = field(default_factory=dict)          # the newest verdict on the text a paragraph has now
    raised: Counter = field(default_factory=Counter)                # how often a paragraph had an issue
    first: dict[str, str] = field(default_factory=dict)             # the text its first issue was about
    planted: dict[tuple[str, ...], bool] = field(default_factory=dict)  # planted error -> was it caught?
    round: int = 1                                                  # the full check of the book this is about
    found: dict[str, str] = field(default_factory=dict)             # like first, for this full check only

    def put_back(self, i: str) -> bool:
        """The build uses the original for these: something is wrong, or it was wrong too often."""
        return bool(self.last[i].issues) if i in self.last else self.raised[i] >= LAST_ISSUE

    def given_up(self, i: str) -> bool:
        return self.raised[i] >= LAST_ISSUE and self.put_back(i)

    def to_check(self, chunk: str) -> list[str]:
        """No verdict on the present text yet, or the writer disagrees with the one there is."""
        return [i for i in self.now[chunk] if not self.given_up(i) and
                (i not in self.last or (self.last[i].issues and self.last[i].answer[0] == "DISAGREE" and self.last[i].answer[1]))]


# shortcut: English abbreviations. A sentence cut in two only gets two verdicts, so add others when they get in the way
NO_END = "".join(rf"(?<!\b{x}\.)" for x in ("Mr", "Mrs", "Ms", "Dr", "St", "Prof", "[Ff]ig", "No", "p", "pp", "vs", "i\\.e", "e\\.g", "[A-Z]"))
SENTENCE_END = re.compile(rf"""(?:(?<=[.!?])|(?<=[.!?][”"')\]*])|(?<=:)){NO_END}\s+(?=["“'(\[*]*[^\W\d_a-zß-öø-ÿ])""")


def split_sentences(text: str) -> list[str]:
    """One verdict per paragraph let a single quote pass 600 words, so the checker gets the original sentence by sentence."""
    out = []
    for part in SENTENCE_END.split(text):
        if out and words(part) < 2:
            out[-1] += f" {part}"
        else:
            out.append(part)
    return out


def sheet_names(work: Path, chunk: str) -> list[str]:
    """The sheets of a chunk in order: c03-02.1, c03-02.2, ..."""
    return sorted((f.stem for f in (Path(work) / "sheets").glob(f"{chunk}.*.txt")), key=sheet_number)


def sheet_number(name: str) -> int:
    return int(name.split(".")[1])


def full_checks(work: Path) -> tuple[int, dict[str, int]]:
    """Which full check of the book this is, and the last sheet of every chunk before it began."""
    path = Path(work) / "checks.txt"
    rows = [line.split() for _, line in lines_of(path)] if path.exists() else []
    now = max((int(n) for n, _, _ in rows), default=1)
    return now, {chunk: int(sheet) for n, chunk, sheet in rows if int(n) == now}


def plant_files(work: Path, n: int) -> list[Path]:
    """Every full check has its own planted errors."""
    return [Path(work) / f"{name}{f'-{n}' * (n > 1)}.txt" for name in ("plant", "planted")]


def read_sheet(work: Path, name: str) -> dict[str, Row]:
    rows, ids, short = {}, [], ""
    for line in (Path(work) / f"sheets/{name}.txt").read_text("utf-8").split("\n"):
        if line.startswith("["):
            head, _, short = line[1:].partition("] ")
            ids = head.split("+") if short else []
        elif m := re.match(r"  ((c\d+\.\d+)\.\d+) (.*)", line):
            rows.setdefault(m[2], Row(ids, short, {})).sentences[m[1]] = m[3]
    return rows


def read_verdicts(work: Path, name: str) -> dict[str, list[tuple[str, list[str]]]]:
    """By sentence. One sentence can have several: half of it is there, and the other half was cut."""
    path, verdicts = Path(work) / f"verdicts/{name}.txt", {}
    if path.exists():
        for i, word, rest in mark_lines(path, "c01.0001.01 OK original words | short words", r"c\d+\.\d+\.\d+"):
            verdicts.setdefault(i, []).append((word, [x.strip() for x in rest.split("|")]))
    return verdicts


def quoted(quote: str, text: str) -> str:
    """What is wrong with a quote, or nothing. Case, punctuation and spaces do not count, and … may stand for a gap."""
    bare = lambda x: re.sub(r"[\W_]+", "", visible(x)).lower()
    text, at, size = bare(text), 0, 0
    for part in map(bare, re.split(r"…|\.\.\.", quote)):
        found = text.find(part, at)
        if found < 0:
            return "does not contain"
        at, size = found + len(part), size + len(part)
    return "needs a longer quote than" if size < min(10, len(text)) else ""


def wrong_verdicts(rows: dict[str, Row], verdicts) -> dict[str, str]:
    """Verdicts that do not count, by sentence."""
    sentences = {i: (text, row) for row in rows.values() for i, text in row.sentences.items()}
    wrong = {i: "has no verdict" for i in sentences if i not in verdicts}
    needs = {"OK": "two parts: original words | words of the short version", "CUT": "two parts: original words | why nothing is lost",
             "ISSUE": "three parts: original words or - | words of the short version or - | what is wrong"}
    for i, found in verdicts.items():
        if i not in sentences:
            wrong[i] = "is not on this sheet"
            continue
        original, row = sentences[i]
        for word, parts in found:
            if i in wrong:
                break
            if word not in needs:
                wrong[i] = "needs the verdict OK, CUT or ISSUE"
            elif len(parts) != (3 if word == "ISSUE" else 2) or not all(parts):
                wrong[i] = f"{word} needs {needs[word]}"
            elif word == "OK" and not row.ids:
                wrong[i] = "was left out, so it is CUT or ISSUE"
            elif word == "ISSUE" and parts[:2] == ["-", "-"]:
                wrong[i] = "ISSUE has to quote the original or the short version"
            else:
                for where, quote, text in [("the original sentence", parts[0], original), ("the short version", parts[1], row.short)][:1 + (word != "CUT")]:
                    if not (word == "ISSUE" and quote == "-") and (problem := quoted(quote, text)):
                        wrong[i] = f"{where} {problem} “{quote[:60]}”"
    return wrong


def names_error(issue: str, was: str, now: str) -> bool:
    """Is the issue about the planted error, and not about something else in the same paragraph?"""
    bare = lambda text: re.findall(r"[^\W_]+", visible(text).lower().replace("’", "").replace("'", ""))
    a, b = bare(was), bare(now)
    changed = {w for op, i, j, k, m in SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op != "equal" for w in a[i:j] + b[k:m]}
    return bool((changed - LITTLE or changed) & set(bare(issue)))


def planted_errors(work: Path, only: int = 0) -> dict[tuple[str, ...], tuple[str, str]]:
    """Paragraph -> (its text, the text with an error in it), of one full check or of all."""
    planted = {}
    for n in [only] if only else range(1, full_checks(work)[0] + 1):
        paths = plant_files(work, n)
        if all(p.exists() for p in paths):
            was, now = ({tuple(d.ids): d.text for d in read_drafts(p)} for p in paths)
            planted |= {ids: (was[ids], text) for ids, text in now.items() if ids in was and text != was[ids]}
    return planted


def judge(work: Path, book: Book) -> Accuracy:
    """What the checkers and writers have said so far about the text as it is now."""
    work, a = Path(work), Accuracy()
    kinds = {b.id: b.kind for b in book.blocks}
    repeats, _ = read_plan(work)
    planted = planted_errors(work)
    a.round, before = full_checks(work)
    for chunk, ids in main_chunks(work).items():
        if not ((work / f"marks/{chunk}.txt").exists() and (work / f"drafts/{chunk}.txt").exists()):
            continue
        marks = read_marks(work / f"marks/{chunk}.txt")
        text = {i: d.text for d in read_drafts(work / f"drafts/{chunk}.txt") for i in d.ids}
        now = a.now[chunk] = {i: text.get(i, "") for i in ids if kinds[i] == "text" and (  # a missed point comes back as it was
            i in text or marks.get(i, ("P",))[0] == "F" or (i in repeats and marks.get(i, ("P",))[0] in ("P", "E")))}
        for name in sheet_names(work, chunk):
            rows, verdicts = read_sheet(work, name), read_verdicts(work, name)
            wrong, path = wrong_verdicts(rows, verdicts), work / f"answers/{name}.txt"
            answers = {i: (x, why) for i, x, why in mark_lines(path, "c01.0001 AGREE what changed")} if path.exists() else {}
            for i, row in rows.items():
                if any(x in wrong for x in row.sentences):
                    continue  # a paragraph counts when all its sentences do
                issues = [" | ".join(parts) for x in row.sentences for word, parts in verdicts[x] if word == "ISSUE"]
                group = tuple(row.ids)
                if group in planted and planted[group][1] == row.short:
                    a.planted[group] = a.planted.get(group, False) or any(names_error(x, *planted[group]) for x in issues)
                    continue
                if issues:
                    a.raised[i] += 1
                    a.first.setdefault(i, row.short)
                if sheet_number(name) <= before.get(chunk, 0):
                    continue  # an earlier full check
                if issues:
                    a.found.setdefault(i, row.short)
                if row.short == now.get(i):
                    a.last[i] = Verdict(name, issues, answers.get(i, ("", "")))
    return a


def plant(work: Path) -> int:
    """Choose paragraphs all over the book for the planted errors: one in ten, at most PLANTED."""
    work = Path(work)
    now = full_checks(work)[0]
    used = {i for n in range(1, now) for ids in planted_errors(work, n) for i in ids}
    drafts = [d for k in pick_chunks(work, None) if (work / f"drafts/{k}.txt").exists() for d in read_drafts(work / f"drafts/{k}.txt")]
    long = [d for d in drafts if words(d.text) >= 12 and not used & set(d.ids)]
    n = min(PLANTED, -(-len(long) // 10))
    chosen, planted = plant_files(work, now)
    planted.unlink(missing_ok=True)
    write(chosen, "".join(f"[{'+'.join(d.ids)}] {d.text}\n" for d in (long[((2 * k + 1) * len(long) - 1) // (2 * n)] for k in range(n))))
    return n


def make_sheets(work: Path, chunks: list[str] | None = None) -> list[str]:
    """Sheets of about SHEET_WORDS for every chunk with something to check. A sheet without verdicts is replaced."""
    work, names = Path(work), []
    picked, book = pick_chunks(work, chunks), open_work(work)
    a, by_id, planted = judge(work, book), {b.id: b for b in book.blocks}, planted_errors(work)
    for chunk, ids in picked.items():
        if chunk not in a.now:
            raise BookError(f"Not ready to check: no marks or draft yet for {chunk}")
        old = sheet_names(work, chunk)
        for name in [n for n in old if not (work / f"verdicts/{n}.txt").exists()]:
            (work / f"sheets/{name}.txt").unlink()
            old.remove(name)
        todo = set(a.to_check(chunk))
        if not todo:
            continue
        marks = read_marks(work / f"marks/{chunk}.txt")
        group = {i: d.ids for d in read_drafts(work / f"drafts/{chunk}.txt") for i in d.ids}
        entries, heading, done = [], "", set()
        for i in ids:
            if marks.get(i, ("P",))[0] == "H":
                heading = f"# {by_id[i].text}"
            if i not in todo or i in done:
                continue
            here = [x for x in group.get(i, [i]) if x in todo]
            done |= set(here)
            short = a.now[chunk][i]
            error = tuple(group.get(i, ()))
            if error not in a.planted and planted.get(error, ("", ""))[0] == short != "":
                short = planted[error][1]
            hints = lost_limits(short, [by_id[x].text for x in group.get(i, [i])])
            part = f"[{'+'.join(group[i])}] {short}\n" if short else "[left out]\n"
            for x in here:
                part += "".join(f"  {x}.{n:02} {sentence}\n" for n, sentence in enumerate(split_sentences(by_id[x].text), 1))
                part += "".join(f"  LOOK {what} — {sentence}\n" for what, sentence in hints if sentence in visible(by_id[x].text))
                if x in a.last:  # a dispute: both sides, for the checker who decides
                    part += "".join(f"  RAISED: {issue}\n" for issue in a.last[x].issues) + f"  WRITER DISAGREES: {a.last[x].answer[1]}\n"
            entries.append((heading, part))
        sheets, size = [], 0
        for heading, part in entries:
            if not sheets or size + words(part) > SHEET_WORDS:
                sheets.append([])
                size, last = 0, ""
            sheets[-1] += [f"{heading}\n"] * (heading != last) + [part]
            size, last = size + words(part), heading
        for n, parts in enumerate(sheets, sheet_number(old[-1]) + 1 if old else 1):
            names.append(f"{chunk}.{n}")
            write(work / f"sheets/{names[-1]}.txt", "\n".join(parts))
    return names


def recheck(work: Path) -> int:
    """Start another full check: from here on, the verdicts there are no longer count."""
    work = Path(work)
    if check_accuracy(work):
        raise BookError("Finish the check of the accuracy first: python condense.py check WORK accuracy")
    n, path = full_checks(work)[0] + 1, work / "checks.txt"
    lines = [f"{n} {chunk} {sheet_number(names[-1]) if (names := sheet_names(work, chunk)) else 0}\n" for chunk in main_chunks(work)]
    write(path, (path.read_text("utf-8") if path.exists() else "") + "".join(lines))
    return n


def summary(work: Path, a: Accuracy) -> tuple[str, float, float]:
    """What the present full check found, the share of paragraphs with a real problem, and of planted errors caught."""
    now = {i: text for chunk in a.now.values() for i, text in chunk.items()}
    real = sum(now[i] != text or a.put_back(i) for i, text in a.found.items() if i in now)  # the others were withdrawn
    planted = [a.planted[ids] for ids in planted_errors(work, a.round) if ids in a.planted]
    share, caught = real / max(1, len(now)), sum(planted) / len(planted) if planted else 1
    text = f"Full check {a.round}: real problems in {real} of {len(now)} paragraphs ({share:.0%})"
    text += f", {sum(planted)} of {len(planted)} planted errors caught" if planted else ""
    return text, share, caught


def still_there(work: Path, a: Accuracy) -> int:
    """A rough guess: if the check missed real problems as often as planted ones, this many paragraphs still have one."""
    _, share, _ = summary(work, a)
    planted = [a.planted[ids] for ids in planted_errors(work, a.round) if ids in a.planted]
    caught = (sum(planted) + 1) / (len(planted) + 2)  # 20 of 20 does not prove that nothing gets through
    return max(1, round(share * sum(map(len, a.now.values())) * (1 - caught) / caught))


def advice(work: Path) -> str:
    """Once a full check is finished: what it found, and whether the book needs another one."""
    if check_accuracy(work):
        return ""
    a = judge(work, open_work(work))
    text, share, caught = summary(work, a)
    if share <= REPEAT_SHARE and caught >= REPEAT_CAUGHT:
        return f"{text}. No other full check needed."
    why = " and ".join([f"more than {REPEAT_SHARE:.0%} real problems"] * (share > REPEAT_SHARE)
                       + [f"less than {REPEAT_CAUGHT:.0%} of the planted errors caught"] * (caught < REPEAT_CAUGHT))
    if a.round >= FULL_CHECKS:
        return f"{text}. Still {why}, after {a.round} full checks: stop, and tell the user."
    return f"{text}. That is {why}, so the whole book needs another check: python condense.py recheck {Path(work).as_posix()}"


def check_verdicts(work: Path, sheets: list[str] | None = None) -> list[Issue]:
    """Did the checker judge every sentence on the sheet, with quotes that are really there?"""
    work, issues = Path(work), []
    for name in sheets or [n for k in pick_chunks(work, None) for n in sheet_names(work, k)]:
        if not (work / f"sheets/{name}.txt").exists():
            raise BookError(f"There is no sheet {name} in {work}")
        if not (work / f"verdicts/{name}.txt").exists():
            issues.append(Issue(name, "FAIL", NOT_YET))
            continue
        try:
            wrong = wrong_verdicts(read_sheet(work, name), read_verdicts(work, name))
        except BookError as e:
            wrong = {str(e): ""}
        issues += [Issue(name, "FAIL", f"{i} {problem}".strip()) for i, problem in wrong.items()]
    return issues


def check_accuracy(work: Path, chunks: list[str] | None = None) -> list[Issue]:
    """What still stands between the drafts and a book in which every paragraph was checked."""
    work, issues = Path(work), []
    picked, a = pick_chunks(work, chunks), judge(work, open_work(work))
    for chunk in picked:
        fail = lambda message: issues.append(Issue(chunk, "FAIL", message))
        if chunk not in a.now:
            fail(NOT_YET)
            continue
        for i in a.now[chunk]:
            if i not in a.last or not a.last[i].issues or a.given_up(i):
                continue
            v = a.last[i]
            if not v.answer[0]:
                fail(f"{i} {' / '.join(v.issues)} (answer it in answers/{v.sheet}.txt)")
            elif v.answer[0] == "AGREE":
                fail(f"{i} is answered AGREE, but its text has not changed")
            elif v.answer[0] != "DISAGREE":
                fail(f"{i} has the unknown answer {v.answer[0]}: use AGREE or DISAGREE")
            elif not v.answer[1]:
                fail(f"{i} is answered DISAGREE without a reason")
        if todo := a.to_check(chunk):
            fail(f"{len(todo)} paragraph{'s need' if len(todo) > 1 else ' needs'} a check: {', '.join(todo[:5])}{', …' * (len(todo) > 5)}")
    return issues


def accuracy_report(work: Path, a: Accuracy) -> str:
    now = {i: text for chunk in a.now.values() for i, text in chunk.items()}
    if not (a.last or a.raised or a.planted):
        return "Accuracy check: not done\n"
    unchecked = [i for i in now if i not in a.last and not a.put_back(i)]
    found = [i for i in now if a.raised[i]]
    back = sum(map(a.put_back, found))
    right = [i for i in found if i in a.last and not a.put_back(i)]
    withdrawn = sum(a.first[i] == now[i] for i in right)
    text = f"Accuracy check: {len(now) - len(unchecked)} of {len(now)} paragraphs compared with the original\n"
    text += f"  Paragraphs with a problem: {len(found)}"
    text += f" ({len(right) - withdrawn} fixed, {withdrawn} withdrawn, {back} put back in full)\n" if found else "\n"
    if unchecked:
        text += f"  Not checked: {', '.join(unchecked)}\n"
    text += f"  {summary(work, a)[0]}\n"
    if a.planted:
        missed = ["+".join(ids) for ids, caught in a.planted.items() if not caught]
        text += f"  Planted errors caught: {len(a.planted) - len(missed)} of {len(a.planted)}{' (missed: ' * bool(missed)}{', '.join(missed)}{')' * bool(missed)}\n"
    if not unchecked and any(ids in a.planted for ids in planted_errors(work, a.round)):
        text += f"  Rough estimate of paragraphs that still have a problem nobody saw: {still_there(work, a)}\n"
    return text


# ---------- Rebuilding the book

def set_text(el: Element, text: str, originals: dict[str, Element]) -> None:
    """Replace the content of el with marked-up text. The way back from get_text."""
    while len(el) == 1 and tag(el[0]) == "span" and not (el.text or "").strip() and not (el[0].tail or "").strip():
        el = el[0]  # one span around everything carries the look of the paragraph
    ns = el.tag.rpartition("}")[0]
    new = lambda name: Element((ns + "}" if ns else "") + name)
    look = {k: next((e for e in el.iter() if tag(e) in k), None) for k in (("i", "em"), ("b", "strong"))}
    items, style = [], (False, False)  # (text or element, style)

    def wrapper(kind):
        e = new(tag(look[kind]) if look[kind] is not None else kind[0])
        if look[kind] is not None and look[kind].get("class"):
            e.set("class", look[kind].get("class"))
        return e

    def fill(parent, parts):
        last, last_style = None, (False, False)
        for part, st in parts:
            if st != (False, False) and (last is None or st != last_style):
                outer = inner = None
                for on, kind in ((st[1], ("b", "strong")), (st[0], ("i", "em"))):
                    if on:
                        e = wrapper(kind)
                        if inner is not None:
                            inner.append(e)
                        outer, inner = outer if outer is not None else e, e
                parent.append(outer)
                last = inner
            into = parent if st == (False, False) else last
            if st == (False, False):
                last = None
            last_style = st
            if isinstance(part, Element):
                into.append(part)
            elif len(into):
                into[-1].tail = (into[-1].tail or "") + part
            else:
                into.text = (into.text or "") + part

    def copy(token):
        e = deepcopy(originals[token])
        e.tail = None
        return e

    def close_link(token):
        depth = 0
        for i in range(len(items) - 1, -1, -1):
            if not isinstance(items[i][0], str):
                continue
            for at in range(len(items[i][0]) - 1, -1, -1):
                depth += {"]": 1, "[": -1}.get(items[i][0][at], 0)
                if depth < 0:
                    before, after = items[i][0][:at], items[i][0][at + 1:]
                    inner = [(after, items[i][1])] * bool(after) + items[i + 1:]
                    link = Element(originals[token].tag, originals[token].attrib)
                    fill(link, inner)
                    items[i:] = [(before, items[i][1])] * bool(before) + [(link, (False, False))]
                    return

    pattern = r"\\(.)|(\{(?:img|note):\d+\})|\](\{link:\d+\})|(\{br\})|\{(su[pb]):((?:\\.|[^}\\])*)\}|(\*+)|([^\\{\]*]+|.)"
    for m in re.finditer(pattern, text, re.S):
        literal, atom, link, br, small, inside, stars, other = m.groups()
        if (atom or link) and (atom or link) not in originals:
            raise BookError(f"Unknown token {atom or link} in “{text[:60]}”")
        if atom:
            items.append((copy(atom), style))
        elif link:
            close_link(link)
        elif br:
            items.append((new("br"), style))
        elif small:
            e = new(small)
            e.text = re.sub(r"\\(.)", r"\1", inside)
            items.append((e, style))
        elif stars:
            style = (style[0] ^ (len(stars) % 2 == 1), style[1] ^ (len(stars) in (2, 3)))
        else:
            items.append((literal or other, style))
    attributes, tail = dict(el.attrib), el.tail
    el.clear()
    el.attrib.update(attributes)
    el.tail = tail
    fill(el, items)


def serialize(raw: bytes, tree: Element) -> bytes:
    """The tree as a file, with the prefixes and doctype of the original."""
    default, extra = None, 0
    for _, (prefix, uri) in ET.iterparse(BytesIO(re.sub(rb"&(?!(?:amp|lt|gt|quot|apos|#\w+);)", b"&amp;", raw)), ["start-ns"]):
        if prefix == "" and default not in (None, uri):
            extra += 1
            prefix = {"http://www.w3.org/2000/svg": "svg", "http://www.w3.org/1998/Math/MathML": "m"}.get(uri, f"x{extra}")
        elif prefix == "":
            default = uri
        if not re.match(r"ns\d+$", prefix):
            ET.register_namespace(prefix, uri)
    doctype = re.search(rb"<!DOCTYPE[^>\[]*(\[[^\]]*\])?[^>]*>", raw)
    head = b'<?xml version="1.0" encoding="utf-8"?>\n' + (doctype[0] + b"\n" if doctype else b"")
    return head + ET.tostring(tree, encoding="unicode").encode()


def finished_book(source: Path, out_dir: Path) -> Path:
    return Path(out_dir) / f"{source.stem[:100].strip()} (condensed).epub"  # Windows limits the whole path to 260


def build(work: Path, out_dir=Path("output")) -> Path:
    work, out_dir = Path(work), Path(out_dir)
    book = open_work(work)
    out = finished_book(book.path, out_dir)
    if out.resolve() == book.path.resolve():
        raise BookError(f"{out} is the original book. Choose another output folder.")
    chunks = main_chunks(work)
    missing = [k for k in chunks if not ((work / f"marks/{k}.txt").exists() and (work / f"drafts/{k}.txt").exists())]
    if missing:
        raise BookError(f"Not ready to build: no marks or draft yet for {', '.join(missing)}")
    if (work / "log.tsv").exists():  # forget what an earlier build said
        kept_lines = [x for x in (work / "log.tsv").read_text("utf-8").splitlines(True) if x.split("\t")[1] != "build"]
        write(work / "log.tsv", "".join(kept_lines))

    # 1. Decide what every block becomes
    blocks = book.blocks
    by_id = {b.id: b for b in blocks}
    repeats, _ = read_plan(work)
    accuracy = judge(work, book)
    drafts, placed = [], {}  # placed: block id -> the block now holding its content
    as_is = set()
    for chunk, ids in chunks.items():
        marks = read_marks(work / f"marks/{chunk}.txt")
        carried = {i for i in ids if marks.get(i, ("P",))[0] == "H" or (by_id[i].kind != "text" and marks.get(i, ("P",))[0] != "F")}
        doubtful = {i for i in accuracy.now[chunk] if accuracy.put_back(i)}
        for d in read_drafts(work / f"drafts/{chunk}.txt"):
            for i in d.ids:
                if i not in ids:
                    raise BookError(f"drafts/{chunk}.txt names {i}, which is not in that chunk")
                if i in carried:
                    raise BookError(f"drafts/{chunk}.txt names {i}, a heading, image or table: the script copies those")
                if i in placed:
                    raise BookError(f"drafts/{chunk}.txt covers {i} twice")
                placed[i] = by_id[d.ids[0]]
            if any(map(accuracy.put_back, d.ids)):  # it says something wrong: the original comes back instead
                doubtful |= set(d.ids)
                for i in d.ids:
                    del placed[i]
            else:
                drafts.append(d)
        for i in ids:
            if i in placed:
                continue
            uncovered = marks.get(i, ("P",))[0] in ("P", "E") and i not in repeats
            if i in carried or uncovered or i in doubtful:
                placed[i] = by_id[i]
                as_is.add(i)
                if i not in carried:
                    log(work, chunk, "build", "DOUBT" if i in doubtful else "KEPT", i)
    for ch in book.chapters:
        for b in ch.blocks:
            if ch.role in ("keep", "index") and b.kind != "note":
                placed[b.id] = b
                as_is.add(b.id)
    now = {i: b.text for i, b in placed.items()} | {i: d.text for d in drafts for i in d.ids}
    removed = relink_index(book, {i: b.el for i, b in placed.items()}, now)
    dirty = {b.file for ch in book.chapters if ch.role == "index" for b in ch.blocks}
    for i in removed:
        del placed[i]
    if dirty:
        log(work, "index", "build", "REMOVED", str(len(removed)))
    alive = {int(n) for d in drafts for n in re.findall(r"(?<!\\)\{note:(\d+)\}", d.text)}
    alive |= {book.refs[e] for i in as_is for e in by_id[i].el.iter() if i in placed and e in book.refs}
    for n in alive:
        for b in book.notes.get(n, []):
            if chapter_of(book, b).role != "drop":
                placed[b.id] = b

    # 2. Change the text and take out what is not kept
    parents = {child: parent for tree in book.trees.values() for parent in tree.iter() for child in parent}
    for d in drafts:
        first = by_id[d.ids[0]]
        if len(d.ids) > 1 or d.text != first.text:  # when nothing changed, keep the markup, such as the style and id of a caption
            set_text(first.el, d.text, book.tokens)
        dirty.add(first.file)  # also when nothing changed: the index may have given the paragraph an id
    kept = {b.id for b in placed.values()}
    for b in blocks:
        if b.id in kept:
            continue
        dirty.add(b.file)
        el = b.el
        while tag(el) != "body":
            parent = parents[el]
            parent.remove(el)
            if any((x.text or "").strip() or (x is not parent and (x.tail or "").strip()) or tag(x) in ATOMS | {"hr"}
                   for x in parent.iter()):  # stops at the first find: this runs once per removed paragraph
                break
            el = parent
    had_blocks = {b.file for b in blocks}
    gone = {f for f in had_blocks if not any(b.file == f and b.id in kept for b in blocks)}

    # 3. Links and contents
    fix_links(book, blocks, placed, kept, gone, dirty)
    for name in dirty - gone:
        book.raw[name] = serialize(book.raw[name], book.trees[name])
    for name in gone:
        del book.raw[name]
    fix_package(book, gone)

    out_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        for name, data in book.raw.items():
            if name != "mimetype":
                z.writestr(name, data)
    return out


def chapter_of(book: Book, block: Block) -> Chapter:
    return next(ch for ch in book.chapters if ch.id == block.id.split(".")[0])


def relink_index(book: Book, kept: dict[str, Element], drafts: dict[str, str]) -> set[str]:
    """Point the entries of the index at the paragraphs that still name them. Returns the entries to remove."""
    entries = [b for ch in book.chapters if ch.role == "index" for b in ch.blocks if tag(b.el) not in HEADINGS]
    if not entries:
        return set()
    text_blocks = [b for ch in book.chapters if ch.role != "index" for b in ch.blocks if b.kind != "note"]
    position = {b.id: i for i, b in enumerate(text_blocks)}
    entry_ids = {b.id for b in entries}
    shown = {i: visible(text) for i, text in drafts.items()}
    parents = {child: parent for name in {b.file for b in entries} for parent in book.trees[name].iter() for child in parent}
    pages, sees = {}, {}  # entry id -> [(link, target element)], entry id -> [(link, entry it points to)]
    for b in entries:
        for a in b.el.iter():
            to = resolve(b.file, a.get("href")) if tag(a) == "a" and a.get("href") else None
            el = book.ids.get(to) if to else None
            if el is None:
                continue
            at = block_at(book, text_blocks, to)
            if el in book.owner and book.owner[el].id in entry_ids:
                sees.setdefault(b.id, []).append((a, book.owner[el].id))
            elif at < len(text_blocks):
                pages.setdefault(b.id, []).append((a, el))

    def point(a, block_id, here):
        el = kept[block_id]
        if not el.get("id"):
            el.set("id", "ix-" + block_id.replace(".", "-"))
        file = book.owner[el].file
        a.set("href", ("" if file == here else quote(posixpath.relpath(file, posixpath.dirname(here) or "."))) + "#" + quote(el.get("id")))

    if not pages:  # a plain list of terms: look each one up
        found_none = set()
        main = [ch for ch in book.chapters if ch.role == "main"]
        whole = {ch.id: "\n".join(shown[b.id] for b in ch.blocks if b.id in kept).lower() for ch in main}
        for b in entries:
            term = re.split(r"[:(]", " ".join(plain(b.el).split()))[0].strip(" ,.;")
            if len(letters(term)) <= 2:
                continue  # the letter above a group
            last, comma, first = term.partition(", ")
            for name in [f"{first} {last}", last] if comma else [term]:
                pattern = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.I)
                hits = [(ch, next((x.id for x in ch.blocks if x.id in kept and pattern.search(shown[x.id])), None))
                        for ch in main if name.lower() in whole[ch.id]]
                hits = [(ch, i) for ch, i in hits if i]
                if hits:
                    break
            else:
                found_none.add(b.id)
                continue
            joint = " \u2014 "
            for ch, i in hits:
                a = Element(b.el.tag.rpartition("}")[0] + "}a")
                a.text = ch.title.split(":")[0].strip()
                point(a, i, b.file)
                if len(b.el):
                    b.el[-1].tail = (b.el[-1].tail or "") + joint
                else:
                    b.el.text = (b.el.text or "") + joint
                b.el.append(a)
                joint = ", "
        return found_none

    def level(b):
        depth, e = 0, b.el
        while e is not None:
            depth, e = depth + (tag(e) == "li"), parents.get(e)
        return depth or (tag(b.el), b.el.get("class"))

    levels = Counter(level(b) for b in entries if b.id in pages)
    main_level = min(levels) if all(isinstance(k, int) for k in levels) else levels.most_common(1)[0][0]
    marks = sorted({book.order[el] for links in pages.values() for _, el in links})
    order = {book.order[el]: el for links in pages.values() for _, el in links}

    def page(el):
        """The blocks from this page mark up to the next one."""
        def at(e):
            b = book.owner.get(e)
            return position[b.id] if b and b.id in position else bisect_left(text_blocks, book.order[e], key=lambda x: book.order[x.el])
        k = bisect_left(marks, book.order[el]) + 1
        end = at(order[marks[k]]) if k < len(marks) else len(text_blocks)
        return text_blocks[at(el):end + 1]

    def unlink(a):
        parent = parents[a]
        before = parent[list(parent).index(a) - 1] if list(parent).index(a) else None
        tail = re.sub(r"^\s*[\u2013-]\s*(\d+\w*)?", "", a.tail or "")
        tail, comma = re.subn(r"^\s*[,;]\s*", "", tail)
        head = (before.tail if before is not None else parent.text) or ""
        head = (head if comma else re.sub(r"[,;]?\s*$", "", head)) + tail
        parent.remove(a)
        if before is not None:
            before.tail = head
        else:
            parent.text = head

    cache, group, groups = {}, None, []  # groups: a main entry followed by its sub-entries
    for b in entries:
        name = re.findall(r"[^\W\d_]{3,}", plain(b.el))[:1]
        if level(b) == main_level or group is None:
            group = {"word": name, "blocks": []}
            groups.append(group)
        group["blocks"].append(b)
        wanted = [re.compile(rf"\b{re.escape(w)}", re.I) for w in dict.fromkeys(group["word"] + name)]
        for a, el in list(pages.get(b.id, [])):
            if el not in cache:
                cache[el] = page(el)
            left = [x.id for x in cache[el] if x.id in kept]
            hit = next((i for w in wanted for i in left if w.search(shown[i])), None)
            if hit is None and not any(w.search(visible(x.text)) for w in wanted for x in cache[el]):
                hit = left[0] if left else None
            if hit:
                point(a, hit, b.file)
            else:
                unlink(a)
                pages[b.id] = [x for x in pages[b.id] if x[0] is not a]

    had_pages = set(pages)
    empty = set()
    for g in groups:
        for b in reversed(g["blocks"]):  # sub-entries first, then the main entry they belong to
            main_entry = b is g["blocks"][0]
            alive = pages.get(b.id) or (main_entry and any(pages.get(x.id) for x in g["blocks"]))
            pointed = b.id in had_pages or b.id in sees or (main_entry and any(x.id in had_pages for x in g["blocks"]))
            if pointed and not alive:
                empty.add(b.id)
    says_see = {b.id for b in entries if b.id not in sees and re.search(r"\bsee\b", plain(b.el), re.I)}
    removed = {i for i in empty if i not in says_see and all(to in empty for _, to in sees.get(i, []))}
    for i, links in sees.items():
        for a, to in links:
            if to in removed:
                del a.attrib["href"]
    return removed


def fix_links(book: Book, blocks: list[Block], placed: dict[str, Block], kept: set[str], gone: set[str], dirty: set[str]) -> None:
    """Point every link and contents entry at what is left. Links into dropped chapters become plain text."""
    roles = {ch.id: ch.role for ch in book.chapters}
    present = {(f, e.get("id") or e.get("name")) for f, tree in book.trees.items() if f not in gone for e in tree.iter()}
    extra = {n: parse_xml(n, book.raw[n]) for n in book.raw if n not in book.trees and n.endswith((".ncx", ".xhtml", ".html"))}
    moved = {}  # old target -> new target, or None when it points into a dropped chapter

    def new_target(target):
        file, anchor = target
        if file not in book.trees or (anchor and target not in book.ids):
            return target  # not ours, or already broken in the original
        at = block_at(book, blocks, target)
        if at is not None and at < len(blocks) and roles[blocks[at].id.split(".")[0]] == "drop":
            return None
        if file not in gone and (not anchor or target in present):
            return target
        home = find_home(at)
        if home is None:
            return None
        new = anchor or "start-" + home.id
        while (home.file, new) in present:
            new += "-m"
        put_anchor(home, new)
        present.add((home.file, new))
        dirty.add(home.file)
        return home.file, new

    def find_home(at):
        if at < len(blocks) and blocks[at].id in placed:
            return placed[blocks[at].id]
        chapter = blocks[min(at, len(blocks) - 1)].id.split(".")[0]
        order = [*range(at, len(blocks)), *range(min(at, len(blocks)) - 1, -1, -1)]
        same = (blocks[i] for i in order if blocks[i].id in kept and blocks[i].id.startswith(chapter + "."))
        return next(same, None) or next((blocks[i] for i in order if blocks[i].id in kept), None)

    def put_anchor(block, name):
        ns = block.el.tag.rpartition("}")[0]
        if tag(block.el) in ATOMS or tag(block.el) == "table":
            parent = next(p for p in book.trees[block.file].iter() if block.el in list(p))
            parent.insert(list(parent).index(block.el), Element(ns + "}div", {"id": name}))
            return
        span = Element((ns + "}" if ns else "") + "span", {"id": name})
        span.tail, block.el.text = block.el.text, None
        block.el.insert(0, span)

    for name, tree in [*book.trees.items(), *extra.items()]:
        if name in gone:
            continue
        up = {child: parent for parent in tree.iter() for child in parent}
        for e in list(tree.iter()):
            key = "src" if tag(e) == "content" else "href" if tag(e) == "a" else None
            old = resolve(name, e.get(key)) if key and e.get(key) else None
            if not old:
                continue
            if old not in moved:
                moved[old] = new_target(old)
            if moved[old] == old:
                continue
            dirty.add(name)
            if moved[old]:
                file, anchor = moved[old]
                path = "" if file == name else quote(posixpath.relpath(file, posixpath.dirname(name) or "."))
                e.set(key, path + ("#" + quote(anchor) if anchor else ""))
                continue
            entry = e
            while entry is not None and tag(entry) not in ("li", "navpoint", "pagetarget"):
                entry = up.get(entry)
            in_nav, x = False, e
            while x is not None:
                in_nav, x = in_nav or tag(x) == "nav", up.get(x)
            if entry is not None and (in_nav or tag(entry) != "li"):
                if entry in list(up[entry]):
                    up[entry].remove(entry)
            elif "href" in e.attrib:
                del e.attrib["href"]
    for name in extra:
        if name in dirty:
            book.trees[name] = extra[name]


def fix_package(book: Book, gone: set[str]) -> None:
    package = parse_xml(book.opf, book.raw[book.opf])
    dead = set()
    for parent in list(package.iter()):
        for e in list(parent):
            href = e.get("href") if tag(e) in ("item", "reference") else None
            if href and resolve(book.opf, href)[0] in gone:
                dead.add(e.get("id"))
                parent.remove(e)
    for parent in list(package.iter()):
        for e in list(parent):
            if tag(e) == "itemref" and e.get("idref") in dead:
                parent.remove(e)
    title = next((e for e in package.iter() if tag(e) == "title"), None)
    if title is not None:
        title.text = (title.text or "").strip() + " (condensed)"
    if "META-INF/encryption.xml" not in book.raw:  # obfuscated fonts are unlocked with the identifier
        main = package.get("unique-identifier")
        uid = next((e for e in package.iter() if tag(e) == "identifier" and e.get("id") == main), None)
        if uid is not None:
            uid.text = f"urn:uuid:{uuid.uuid4()}"
            for name in (n for n in book.raw if n.endswith(".ncx")):
                tree = parse_xml(name, book.raw[name])
                for m in tree.iter():
                    if tag(m) == "meta" and m.get("name") == "dtb:uid":
                        m.set("content", uid.text)
                book.raw[name] = serialize(book.raw[name], tree)
    book.raw[book.opf] = serialize(book.raw[book.opf], package)


# ---------- Reporting

def report(work: Path, out_dir=Path("output")) -> str:
    """The length of the two finished files, chapter by chapter, and what happened on the way."""
    work = Path(work)
    before = open_work(work)
    out = finished_book(before.path, out_dir)
    if not out.exists():
        raise BookError(f"The condensed book is not built yet: {out}")
    after = load_book(out)
    size = lambda ch: sum(words(b.text) for b in ch.blocks)
    titles = [[ch.title for ch in book.chapters] for book in (before, after)]
    left = {}  # number of a chapter in the original -> words left of it
    for a, b, n in SequenceMatcher(None, *titles, autojunk=False).get_matching_blocks():
        left |= {a + i: size(after.chapters[b + i]) for i in range(n)}
    rows = [(ch.title, size(ch), left.get(i, 0)) for i, ch in enumerate(before.chapters) if ch.role == "main"]
    rows.append(("Main text", sum(r[1] for r in rows), sum(r[2] for r in rows)))
    rows.append(("Whole file", sum(map(size, before.chapters)), sum(map(size, after.chapters))))
    short = lambda title: title if len(title) <= 50 else title[:49].rstrip() + "…"
    width = max(len(short(r[0])) for r in rows)
    text = f"{'Chapter':{width}}  {'Original':>9}  {'Condensed':>9}  {'Kept':>5}\n"
    for title, was, now in rows:
        text += f"{short(title):{width}}  {was:9,}  {now:9,}  {f'{now / was:.0%}' if was else '-':>5}\n"

    path = work / "log.tsv"
    lines = [x.split("\t", 3) for x in path.read_text("utf-8").splitlines()] if path.exists() else []
    reasons = dict(x.split(" ", 1) for _, x in lines_of(work / "reasons.txt") if " " in x) if (work / "reasons.txt").exists() else {}
    sent_back = {}
    for chunk, stage, _, message in lines:
        if stage != "build":
            sent_back.setdefault(chunk, []).append(message)
    text += "\n"
    if sent_back:
        text += "Chunks a check sent back:\n"
        for chunk, found in sorted(sent_back.items()):
            text += f"  {chunk}: {len(found)} time{'s' * (len(found) > 1)}, last for: {found[-1]}\n"
            if chunk in reasons:
                text += f"    Reason given: {reasons[chunk]}\n"
    restored = [message for _, stage, level, message in lines if (stage, level) == ("build", "KEPT")]
    if restored:
        text += f"Points put back in full because the draft missed them: {len(restored)} ({', '.join(restored)})\n"
    doubted = [message for _, stage, level, message in lines if (stage, level) == ("build", "DOUBT")]
    if doubted:
        text += f"Points put back in full because the accuracy check was not satisfied: {len(doubted)} ({', '.join(doubted)})\n"
    text += accuracy_report(work, judge(work, before))
    text += f"Repeats merged: {len(read_plan(work)[0])}\n"
    for _, stage, level, message in lines:
        if (stage, level) == ("build", "REMOVED"):
            text += f"Index entries removed: {message}\n"
    write(out.with_name(f"{out.stem} - report.txt"), text)
    return text


def status(work: Path, out_dir=Path("output")) -> str:
    """What is done and what is left to do. Changes nothing."""
    work = Path(work)
    chunks = main_chunks(work)

    def line(name, issues):
        todo = [k for k in chunks if any(i.chunk == k for i in issues)]
        return f"{name}: " + (f"{len(chunks) - len(todo)} of {len(chunks)} chunks done, to do: {', '.join(todo)}" if todo else "done")

    marks = check_marks(work, record=False)
    drafts = [] if marks else check_drafts(work, record=False)
    try:
        length = kept_so_far(work)
    except BookError as e:
        length = f"Length: {e}"
    try:
        accuracy = ("Accuracy: finish the drafts first" if marks or any(i.level == "FAIL" for i in drafts)
                    else line("Accuracy", check_accuracy(work)) + f". {advice(work)}".rstrip(". "))
    except BookError as e:
        accuracy = f"Accuracy: {e}"
    out = finished_book(open_work(work).path, out_dir)
    inputs = [f for f in (work / "chapters.tsv", work / "plan.txt", *work.glob("marks/*.txt"), *work.glob("drafts/*.txt"),
                          *work.glob("verdicts/*.txt")) if f.exists()]
    return "\n".join([
        line("Marks", marks),
        "Plan: " + ("done" if (work / "plan.txt").exists() else "to do"),
        "Drafts: finish the marks first" if marks else line("Drafts", drafts),
        length,
        accuracy,
        "Book: " + ("not built" if not out.exists() else
                    "out of date, build it again" if max(f.stat().st_mtime for f in inputs) > out.stat().st_mtime else f"built, {out}")])


# ---------- Command line

def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Condense an EPUB: the mechanical steps.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("extract", help="number the paragraphs of an EPUB and split it into chunks").add_argument("epub", type=Path)
    commands.add_parser("build", help="put the drafts into a copy of the book").add_argument("work", type=Path)
    check = commands.add_parser("check", help="check what the agent wrote")
    check.add_argument("work", type=Path)
    check.add_argument("stage", choices=("marks", "drafts", "wording", "verdicts", "accuracy"))
    check.add_argument("chunks", nargs="*", help="only these chunks, such as c08-01 (for verdicts: sheets, such as c08-01.1)")
    commands.add_parser("plant", help="choose paragraphs for planted errors, to measure the accuracy check").add_argument("work", type=Path)
    sheets = commands.add_parser("sheets", help="put the drafts next to the original, for the accuracy check")
    sheets.add_argument("work", type=Path)
    sheets.add_argument("chunks", nargs="*", help="only these chunks, such as c08-01")
    commands.add_parser("recheck", help="start another accuracy check of the whole book").add_argument("work", type=Path)
    commands.add_parser("report", help="compare the length of the original and the condensed book").add_argument("work", type=Path)
    commands.add_parser("status", help="show what is left to do").add_argument("work", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "extract":
            work = extract(args.epub)
            print(f"{work}\n\n{(work / 'chapters.tsv').read_text('utf-8')}\n{len(main_chunks(work))} chunks to condense")
        elif args.command == "check":
            stages = {"marks": check_marks, "drafts": check_drafts, "wording": check_wording, "verdicts": check_verdicts, "accuracy": check_accuracy}
            issues = stages[args.stage](args.work, args.chunks or None)
            for i in issues:
                print(f"{i.level} {i.chunk}: {i.message}")
            if issues:
                return 1 if any(i.level == "FAIL" for i in issues) else 2
            print("All good")
            if args.stage == "marks" and not args.chunks:
                total, filler, expected = forecast(args.work)
                print(f"{filler / total:.0%} of {total:,} words is filler. Expected length: about {expected:,} words ({expected / total:.0%}).")
            if args.stage == "accuracy" and not args.chunks:
                print(advice(args.work))
        elif args.command == "plant":
            chosen, planted = plant_files(args.work, full_checks(args.work)[0])
            print(f"Paragraphs chosen: {plant(args.work)}, in {chosen}. Write the errors to {planted}")
        elif args.command == "recheck":
            print(f"Full check {recheck(args.work)} of the whole book: plant new errors, then make the sheets")
        elif args.command == "sheets":
            names = make_sheets(args.work, args.chunks or None)
            hidden = planted_errors(args.work)
            on = sum(text == row.short for n in names for ids, (_, text) in hidden.items()
                     for i, row in read_sheet(args.work, n).items() if i == ids[0])
            size = lambda n: words((args.work / f"sheets/{n}.txt").read_text("utf-8"))
            print("\n".join([*(f"{n}  {size(n):,} words" for n in names), f"Sheets: {len(names)}, planted errors on them: {on}"]) if names else "Nothing to check")
        elif args.command == "build":
            print(build(args.work))
        elif args.command == "report":
            print(report(args.work))
        elif args.command == "status":
            print(status(args.work))
    except BookError as e:
        print(f"Stopped: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
