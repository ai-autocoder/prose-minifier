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

## A real book, before and after

[examples/soap-bubbles](examples/soap-bubbles) holds a whole book: *Soap-Bubbles and the Forces Which Mould Them* by C. V. Boys, three lectures given to young people in London in 1889 and 1890. You can open the [original](examples/soap-bubbles/soap-bubbles.epub) next to the [short version](examples/soap-bubbles/soap-bubbles%20%28condensed%29.epub), read the [report](examples/soap-bubbles/soap-bubbles%20%28condensed%29%20-%20report.txt), and look up every label, draft and verdict in its `work` folder.

One paragraph of the first lecture, 234 words:

> There is one more thing I should like to explain, and that is why I am going to show experiments at all. You will at once answer because it would be so dreadfully dull if I didn't. Perhaps it would. But that is not the only reason. I would remind you then that when we want to find out anything that we do not know, there are two ways of proceeding. We may either ask somebody else who does know, or read what the most learned men have written about it, which is a very good plan if anybody happens to be able to answer our question; or else we may adopt the other plan, and by arranging an experiment, try for ourselves. An experiment is a question which we ask of Nature, who is always ready to give a correct answer, provided we ask properly, that is, provided we arrange a proper experiment. An experiment is not a conjuring trick, something simply to make you wonder, nor is it simply shown because it is beautiful, or because it serves to relieve the monotony of a lecture; if any of the experiments I show are beautiful, or do serve to make these lectures a little less dull, so much the better; but their chief object is to enable you to see for yourselves what the true answers are to questions that I shall ask.

The same paragraph in the short version, 140 words:

> When we want to find out anything that we do not know, we may either ask somebody else who does know, or read what the most learned men have written about it, which is a very good plan if anybody happens to be able to answer our question; or else we may, by arranging an experiment, try for ourselves. An experiment is a question which we ask of Nature, who is always ready to give a correct answer, provided we arrange a proper experiment. It is not a conjuring trick, something simply to make you wonder; if any of the experiments I show are beautiful, or make these lectures a little less dull, so much the better; but their chief object is to enable you to see for yourselves what the true answers are to questions that I shall ask.

Most of the book is denser than that paragraph, so it shrank less:

| Chapter | Original words | Short version | Kept |
|---|---:|---:|---:|
| Preface | 285 | 233 | 82% |
| Lecture I | 7,286 | 5,058 | 69% |
| Lecture II | 6,662 | 5,288 | 79% |
| Lecture III | 6,735 | 5,484 | 81% |
| Practical hints | 8,436 | 7,851 | 93% |
| All of it | 29,404 | 23,914 | 81% |

The last chapter is instructions for repeating the experiments, with a size, a quantity or a warning in nearly every sentence.

The report estimates that 1 paragraph still has a problem nobody saw. That is probably too low. After the check had passed the whole book, reading three passages by hand found one more small loss: an explanation had kept its reason but lost its conclusion. It is fixed now.

[EPUBCheck](https://www.w3.org/publishing/epubcheck/), the standard EPUB validator, finds no errors in either book.

## How it works

```mermaid
flowchart TB
    subgraph one [1. Understand the book]
        direction LR
        A[Extract] --> T[Write one trial chunk] --> B[Mark] --> C[Compare chapters]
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
- **One chunk is written first, as a trial.** If more than 80% of it stays, the agent stops and asks whether the book is worth condensing.
- **Coverage is enforced.** If a draft skips a point, the check fails. If it still skips it after two fixes, the original paragraph goes back in, and the report says so.
- **Invention is flagged.** Names and numbers that are not in the source are reported.
- **The writer never reviews its own work.** A separate helper compares each chapter with the original.
- **The final text is checked, with proof.** After the last edit, a new helper gives a verdict on every sentence of the original: still there, rightly cut, or a problem. It also looks for claims the author never made. Each verdict quotes the text, and the script checks that the quotes are real. A later edit makes that paragraph, and only that one, unchecked again.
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

These lengths are close together, and the script flags drafts far from a length it estimates from the labels. An earlier version of this page said that the flag might pull different books towards the same size. A test found no sign of that. Four writers condensed the same chunk of a chatty lecture, and four others the same chunk of a dense scientific book, half of them without the flag. Both books are in the public domain, so you can repeat the test:

- **Chatty:** Lecture II of *The Chemical History of a Candle* by Michael Faraday, [Project Gutenberg no. 14474](https://www.gutenberg.org/ebooks/14474)
- **Dense:** 4,000 words from the middle of Chapter IV of *The Origin of Species*, 6th edition, by Charles Darwin, [Project Gutenberg no. 2009](https://www.gutenberg.org/ebooks/2009). `extract` names this chunk `c11-03`.

| Text | Kept, with the flag | Kept, without the flag |
|---|---:|---:|
| Chatty (Faraday) | 54.0%, 55.4% | 50.2%, 58.5% |
| Dense (Darwin) | 89.5%, 90.5% | 90.5%, 90.9% |

So a dense text keeps about 90% and a chatty one 50 to 59%, with or without the flag. Neither chunk had a single filler paragraph, which means that the share of filler does not tell you how far a text will shrink. The run used to stop when a book had under 5% filler. Now it writes one trial chunk and looks at the length.

One chunk is still only a hint. The trial chunk of the example book kept 72%, and the whole book 81%.

None of these trials was blind. The writers could see the instructions given to the main agent, and for the example book those named the target: 75% or less for the trial chunk. The lengths may be influenced by that.

The trials changed the instructions more than the code:

- At first every book came out at 5 to 8% filler, padded or not, because paragraphs were judged one at a time. Requiring a reason for each cut separated them.
- Reviewers who compared drafts only with the labels missed ideas the labels had missed. Now they read the original too. In a test with one gap left in on purpose, a new reviewer found it and four more.

**The first whole book** had 43,000 words and kept 61% of them. Its accuracy checks taught the most:

| Check of the whole book | Paragraphs with a real problem | Planted errors caught |
|---|---:|---:|
| First: long sheets, mostly obvious planted errors | 1 of 657 | 19 of 20 |
| Second: short sheets, hints from the script, subtle planted errors | 67 of 679 | 16 of 20 |

The first check looked excellent and was not. It caught what is easy to see, and passed 1 paragraph in 10 with a small loss: "can" or "usually" gone, one of two effects missing, a reported view turned into a fact. So the second way replaced it.

**One verdict per sentence.** The second way still asked for one verdict per paragraph, and in a paragraph of 600 words a single good quote was enough to pass. The check now asks for a verdict on every sentence. Both ways were tried on the four short versions of each chunk above:

| | Chatty text (Faraday) | Dense text (Darwin) |
|---|---:|---:|
| Real problems known | 34 | 11 |
| Found with one verdict per paragraph | 6 | 6 |
| Found with one verdict per sentence | 25 | 7 |
| False alarms per paragraph | not counted | 10 of 16 |
| False alarms per sentence | 8 of 37 | 7 of 14 |

On the dense text, the new check missed the rule that had been set beforehand. It had to find at least half of the real problems, twice as many as the old check, with at most 1 false alarm in 3. It found more than half, but only one more than the old check, and half of its issues were false alarms. The second condition could not be met: the old check had found 6 of 11, and twice 6 is 12. The check is used anyway because it did better than the old one on everything that was counted for both. A false alarm costs time, but the writer can reject it. The new check takes about twice as long, and it was tried on one chunk per book.

On the example book it caught 13 of 14 planted errors and found a real problem in 3 of 230 paragraphs.

The writers' instructions changed too: they now name the words that are never padding. One chapter of 79 paragraphs was written again with them. The first version, already reviewed once, turned out to have a real problem in 11 paragraphs. The new one, not reviewed yet, had 2 after one check. It is about 10% longer. One chapter is too little to be sure.

The rebuild was tested on the whole of the Darwin book, 211,000 words. With nothing cut, every word came back. With a third of the paragraphs removed, EPUBCheck found no errors that were not in the original.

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
- **Small losses will remain, probably more than the report estimates.** In the trials the check missed 9 of 34 real problems in one text and 4 of 11 in the other. Planted errors are easier: it caught 13 of 14 in the example book.
- The limits for another full check (5%, 3 in 4) come from the first whole book, which was checked paragraph by paragraph. They may need adjusting.
- The list of limiting words is English. In other languages the script gives no hints, and only the helpers look.
- When a caption or paragraph is rewritten, the spans inside it are lost, with their styles and IDs. Text that did not change keeps its markup.
- EPUB only. Copy-protected files are refused.
- Made for books you learn from, such as technical, science, history, business and academic books. Not for novels.

Use it on books you own or that are in the public domain. A condensed book is still the author's work, so keep it to yourself unless you have the right to share it.

## Tests

```
python -m unittest
```

Most tests build small EPUBs on the fly. One rebuilds the example book from its saved drafts and compares the result with the finished book, file by file. To test with other real books, set `EPUB_SAMPLES` to a folder of EPUB files. [Project Gutenberg](https://www.gutenberg.org) is a good source.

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
examples/                       a whole book, before and after, with all the work files
```

Built with Claude Code, from a written design.

## Licence

[MIT](LICENSE) for the tool. The example book is in the public domain in the United States, and where copyright ends 70 years after the author's death (Boys died in 1944).
