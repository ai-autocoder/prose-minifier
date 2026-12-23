# prose-minifier

**Makes a non-fiction ebook shorter by cutting the filler, not the ideas, in the author's own voice.**

A code minifier strips what the computer doesn't need. This does the same to a book, for the reader: EPUB in, shorter EPUB out.

An AI agent does the reading and writing. A Python script with no dependencies does everything that can be checked: it numbers every paragraph, sends incomplete work back, and rebuilds a working EPUB with its styling, images, links, footnotes and index.

Ask a language model to "summarize this book" and you get a report about the book, with no way to see what was left out. Here, every paragraph is accounted for.

## What it does to a page

Take this passage from an invented book on running computer systems. The agent labels every paragraph as a heading, point, example or filler, and every cut needs a reason:

| No. | Original paragraph | Label |
|---|---|---|
| 0001 | Test the Restore | **Heading** |
| 0002 | Let me start with a question. When did you last think about your backups? If you are like most people, the honest answer is that you would rather not say. | **Filler**: build-up |
| 0003 | A backup is only as good as the last time you restored it. The job can report success every night and still write files that nobody can read, and you will not find out until the day you need them. | **Point**: A backup only counts once restored; success reports can hide unreadable files |
| 0004 | It sounds obvious when you say it out loud. And yet it is remarkable how few teams ever do it. | **Filler**: comments on 0003 |
| 0005 | At a small publisher I worked with, the nightly backup had been green for two years. When a disk failed, they discovered that it had been copying an empty folder since an office move. | **Example**: Two years of green backups had copied an empty folder |
| 0006 | A hospital I visited later had much the same story, with a different folder and a different move. | **Filler**: second example of 0003 |
| 0007 | So restore one file every month, picked at random, onto a different machine. If that works, you have a backup. | **Point**: Restore one random file a month onto a different machine |
| 0008 | The lesson is simple: an untested backup is a hope, not a backup. | **Filler**: repeats 0003 |

Then it writes the short version from the author's own sentences. Each paragraph names the original it covers, so a skipped point gets caught:

> `0003` A backup is only as good as the last time you restored it. The job can report success every night and still write files that nobody can read.
>
> `0005` At a small publisher I worked with, the nightly backup had been green for two years. When a disk failed, they discovered that it had been copying an empty folder since an office move.
>
> `0007` So restore one file every month, picked at random, onto a different machine.

175 words became 75.

## How it works

```mermaid
flowchart TB
    subgraph one [1. Understand the book]
        direction LR
        A[Extract] --> B[Mark] --> C[Compare chapters]
    end
    subgraph two [2. Write it shorter]
        direction LR
        D[Write] --> E{Check}
        E -- fails --> D
        E -- passes --> F[Review] --> G[Compare again]
    end
    subgraph three [3. Check the accuracy]
        direction LR
        J[Sheets] --> K[Compare with the original] -- issue --> L[Writer fixes or disagrees] --> J
        K -- all settled --> M{Too many problems?} -- yes, check all again --> J
    end
    subgraph four [4. Make the new book]
        direction LR
        H[Rebuild] --> I[Report]
    end
    one --> two --> three --> four
    classDef script fill:#1f6feb,color:#fff,stroke:#1f6feb
    class A,E,H,I,J,M script
```

Blue steps are the script. The others are the agent.

- **A fresh helper for every chunk.** Each one gets the same instructions and about 4,000 words, so the last chapter is treated as carefully as the first.
- **Coverage is enforced.** If a draft skips a point, the check fails. If it still skips it after two fixes, the original paragraph goes back in, and the report says so.
- **Invention is flagged.** Names and numbers that are not in the source are reported.
- **The writer never reviews its own work.** A separate helper compares each chapter with the original.
- **The final text is checked, with proof.** After the last edit, a new helper compares every paragraph with the original in both directions and quotes both sides. The script checks that the quotes are real. A later edit makes that paragraph, and only that one, unchecked again.
- **The checker reports, the writer decides, a new checker confirms.** The checker changes nothing. The writer verifies each issue, then fixes it or says why not. If they cannot settle it, the original paragraph goes back in.
- **Lost "often" and "may" are found by the script.** It compares each sentence with the original and lists the limiting words that are gone. The writer settles each one, and the checker sees them too. A script can see that a word is gone, not whether it matters.
- **The check is measured.** Up to 20 known errors, most of them subtle, are planted on the sheets the checkers read, never in the book, and the report says how many were caught.
- **A poor result means another full check.** If a check finds real problems in more than 5% of the paragraphs, or catches fewer than 3 in 4 planted errors, the whole book is checked again by new helpers, at most three times.
- **Every result is a file.** An interrupted run continues where it stopped.

## Results so far

Words get cut in two ways: filler paragraphs are removed whole, and the paragraphs that stay lose their padding. Trials on one chapter each of three books, footnotes not counted:

| How the book is written | Filler paragraphs removed | Trimmed inside the rest | Length kept |
|---|---:|---:|---:|
| Loose and conversational | 17% | 23% | 60% |
| Practical, step by step | 8% | 31% | 61% |
| Dense and academic | 6% | 30% | 64% |

Each row adds up to 100% of the chapter's words.

The final lengths are closer together than expected. You never set a target, but the script does flag drafts far from a length it estimates from the labels, and that may pull different books towards the same size. Three chapters are too few to tell.

The trials changed the instructions more than the code:

- At first every book came out at 5 to 8% filler, padded or not, because paragraphs were judged one at a time. Requiring a reason for each cut separated them.
- Reviewers who compared drafts only with the labels missed ideas the labels had missed. Now they read the original too. In a test with one gap left in on purpose, a new reviewer found it and four more.

**The first whole book** had 43,000 words and kept 61% of them. Its accuracy checks taught the most:

| Check of the whole book | Paragraphs with a real problem | Planted errors caught |
|---|---:|---:|
| First: long sheets, mostly obvious planted errors | 1 of 657 | 19 of 20 |
| Second: short sheets, hints from the script, subtle planted errors | 67 of 679 | 16 of 20 |

The first check looked excellent and was not. It caught what is easy to see, and passed 1 paragraph in 10 with a small loss: "can" or "usually" gone, one of two effects missing, a reported view turned into a fact. So the second way is now the only way.

The writers' instructions changed too: they now name the words that are never padding. One chapter of 79 paragraphs was written again with them. The first version, already reviewed once, turned out to have a real problem in 11 paragraphs. The new one, not reviewed yet, had 2 after one check. It is about 10% longer. One chapter is too little to be sure.

The rebuild was tested on a 211,000-word public-domain book. With nothing cut, every word came back. With a third of the paragraphs removed, [EPUBCheck](https://www.w3.org/publishing/epubcheck/), the standard EPUB validator, found no errors that were not in the original.

## Use it

You need [Claude Code](https://claude.com/claude-code) and Python 3.10 or later. Open Claude Code in this folder and say:

> Condense this book: path/to/book.epub

The new EPUB and a length report land in `output/`. The original file is never changed.

The script also works on its own:

```
python condense.py extract book.epub    # number the paragraphs, split into chunks
python condense.py status WORK          # what is done, what is left
python condense.py check WORK drafts    # find skipped points and invented names
python condense.py check WORK wording   # list lost words such as "often" and "may"
python condense.py sheets WORK          # put the short version next to the original
python condense.py check WORK accuracy  # find paragraphs with an open issue or no check
python condense.py recheck WORK         # check the accuracy of the whole book again
python condense.py build WORK           # write the new EPUB
python condense.py report WORK          # length before and after, by chapter
```

`WORK` is the folder that `extract` prints.

## Limits

- **The script proves that a point is claimed, not that its meaning survived.** That depends on the agents that review and check it. The planted errors measure how many mistakes they catch, but real mistakes can be harder to see than planted ones, so read the number as an upper limit.
- **Small losses will remain, probably more than the report estimates.** On the one book measured, a full check missed about 1 in 5 subtle errors, but those errors were planted. A later side-by-side comparison of four short versions of one lecture found that the check had missed most of the small real losses.
- The limits for another full check (5%, 3 in 4) come from that one book and may need adjusting.
- The list of limiting words is English. In other languages the script gives no hints, and only the helpers look.
- EPUB only. Copy-protected files are refused.
- Made for books you learn from, such as technical, science, history, business and academic books. Not for novels.

Use it on books you own or that are in the public domain. A condensed book is still the author's work, so keep it to yourself unless you have the right to share it.

## Tests

```
python -m unittest
```

The tests build small EPUBs on the fly. To run them on real books too, set `EPUB_SAMPLES` to a folder of EPUB files. [Project Gutenberg](https://www.gutenberg.org) is a good source.

## Project structure

```
CLAUDE.md                       overview and rules for the agent
.claude/skills/condense-book/   the agent's instructions
├── SKILL.md                    the whole process, step by step
├── mark.md                     label each paragraph
├── compare.md                  find repeats and links between chapters
├── write.md                    write the short version
├── review.md                   check it against the original
├── plant.md                    plant known errors, to measure the check
├── verify.md                   check the final text, with quotes as proof
└── answer.md                   the writer answers each issue
condense.py                     the script
test_condense.py                its tests
```

Built with Claude Code, from a written design.

## Licence

[MIT](LICENSE)
