# Scouting #5: article extraction for static and JavaScript pages

Technology scouting for issue #5. This branch is never merged into `main`.

## What was tried

`extract.py` runs one pipeline for both cases. Trafilatura is the extractor in both, and the two cases differ only in whether the page is rendered with Playwright (headless Chromium) first. Readability (`readability-lxml`) was run next to it on the static HTML for comparison.

```bash
uv sync
uv run playwright install chromium
uv run python extract.py --out-dir out https://quotes.toscrape.com/js/
```

`--out-dir` writes one Markdown file per link (title, author, date, method, word counts and full text). Keep it outside the repository: the text of an article is never stored there.

## Selection rule

1. Check `robots.txt` for the user agent `LinkCastBot`; if disallowed, refuse (V2).
2. Download the HTML once and extract it with Trafilatura.
3. If the page declares itself paywalled (JSON-LD `isAccessibleForFree: false`), refuse (V2).
4. If the static text has at least 150 words and at least 80% of the length the page declares (JSON-LD `wordCount` or `articleBody`, when present), use it (**static**). The declared-length check was added by the maintainer after the first run.
5. Otherwise render the page with Playwright, with no cookies, no login, and images, fonts and media blocked. Poll the extracted word count once a second until it is stable for two polls, with a timeout of 20 s, and extract again (**rendered**).
6. If the page still has fewer than 150 words, the extraction fails and no episode is made. A login wall or a paywall ends here, because the pipeline never logs in or works around a wall.

Requests go one page at a time, with a pause between pages and an identifying user agent (V2).

## Results (2026-11-29, local run on macOS arm64, not on Cloud Run)

| Page | Method | Words static | Words rendered | Render time | Chromium peak RSS |
| --- | --- | --- | --- | --- | --- |
| quotes.toscrape.com/ | static | 212 | - | - | - |
| quotes.toscrape.com/js/ | rendered | 6 | 192 | 4.5 s | 311 MB |
| quotes.toscrape.com/js-delayed/ | rendered | 6 | 192 | 13.7 s | 314 MB |
| en.wikipedia.org/wiki/Podcast | static | 5608 | - | - | - |

- On the static HTML, Readability matched Trafilatura on Wikipedia (5566 vs 5608 words) but kept only 72 of 212 words on the quotes page. Trafilatura is the choice for both cases.
- The Python process peaked at about 140 MB, so one render needs about 450 MB in total. The RSS of the Chromium processes counts shared memory twice, so 311 MB is an upper estimate for macOS. Linux has not been measured.
- On Wikipedia, Trafilatura with `favor_recall=True` keeps the reference list, the further reading and the note markers such as `[1][2]`, about 100 lines that a voice should not read. The implementation has to drop them, for example with `favor_recall=False` or by cutting at the references heading.
- The stable-word-count wait handled the delayed page; `networkidle` alone would not, because the content arrives through a timer.

## Results on the shared test articles (2026-11-29, local run)

The seven real pages of `scouting/articles.md` on `main`, run with the declared-length check. One file per link, with metadata, word counts and a note on quality, is in [`results/`](results/README.md).

| # | Page | Method | Words static | Readability | Author / date found |
| --- | --- | --- | --- | --- | --- |
| 1 | arXiv abstract | static | 400 | 246 | yes / yes |
| 2 | Anthropic blog post | static | 3932 | 3930 | no / yes |
| 3 | Hugging Face Papers abstract | static | 506 | 0 | yes / yes |
| 4 | Hugging Face Papers abstract | static | 502 | 96 | yes / yes |
| 5 | Hugging Face blog post | static | 2744 | 2787 | yes / yes |
| 6 | Google DeepMind blog post | static | 1611 | 2055 | yes / yes |
| 7 | Hugging Face blog post | static | 513 | 487 | yes / yes |

- All seven pages carry their text in the downloaded HTML: Playwright was never needed, so this list does not test the JavaScript case.
- None of the seven pages declares a `wordCount` or an `articleBody` in JSON-LD, so the declared-length check never applied. It still needs a page that declares one.
- The four blog posts come out clean from start to end. Post 6 ends with the list of contributors and a call for applications, which a voice would read.
- The three abstract pages bring site boilerplate. arXiv adds its header ("View PDF HTML") and the arXivLabs footer. Hugging Face Papers adds the Librarian Bot note, a `curl` install command and the "Models citing this paper" lists. As the notes of `articles.md` say, they give the abstract only.
- Readability lost most of the text of the Hugging Face Papers pages (0 and 96 words), which confirms Trafilatura.
- Trafilatura's modes do not remove that boilerplate. `favor_precision` left the arXiv and Hugging Face footers in place, and it cut the DeepMind post from 1611 to 491 words, so it loses article text. Default and `favor_recall` gave the same counts on these pages. The boilerplate of a known site needs its own cleanup, or a link to the full paper (HTML version) in place of the abstract page.
- The texts were not committed, per `scouting/README.md` on `main`.

## Recommendation

- Static pages: httpx plus Trafilatura, in the current service, with no memory change.
- JavaScript pages: Playwright with headless Chromium plus Trafilatura, run only when the rule above calls for it. The current 512Mi is not enough: plan for 1 GiB, or 2 GiB for heavy pages. The Cloud Run file system is in memory, so Chromium runs with `--disable-dev-shm-usage`. Running the renderer as a separate service or job keeps the feed service at 512Mi.

## Open

- [ ] Measure memory, cold start and image size on Cloud Run (Linux). This is a maintainer run, because sessions never deploy.
- [ ] Add a real JavaScript-rendered article page: none of the seven shared test articles needs one.
- [ ] Find a page that declares `wordCount` or `articleBody`, to try the declared-length check.
- [ ] Decide whether the renderer is a separate Cloud Run service or job (this becomes a normal issue).
