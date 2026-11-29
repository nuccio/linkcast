# Results on the JavaScript test pages

Local run of `extract.py` on 2026-11-29 (macOS arm64) on the pages of `scouting/test-pages/` (PR #110), served on `127.0.0.1`. They are built from the seven articles of `scouting/articles.md`. The extracted text is not stored here.

| Pages | Method chosen | Words static | Words rendered / words in the source | Render time |
| --- | --- | --- | --- | --- |
| `article.html?id=01..07` | rendered (static < 150 words) | 4 | 426/400, 3939/3932, 519/506, 518/502, 2577/2560, 1641/1611, 488/471 | about 2.4 s |
| `article.html?id=02,07&delay=5000` | rendered | 4 | 3939/3932, 488/471 | about 7.6 s |
| `data/preview-01..07.html` | rendered (static < 80% of the declared length) | 214 to 331 | equal to the source within 9 words | about 2.4 s |

- Playwright recovers the whole article in every case, including the delayed one: the stable-word-count wait covers a 5 s delay.
- The declared-length check works on all seven previews: each has over 150 words in its HTML but less than 80% of its JSON-LD `wordCount`, so the static text alone would have been a truncated article.
- The rendered count is 7 to 30 words above the source because the page's byline and navigation link are extracted too.
- Chromium peaked at about 280 MB on these pages and at 310 MB on `quotes.toscrape.com/js/`.

## Memory measurement fix

The first version of `chromium_rss_mb()` summed every process on the Mac whose name contains "chrom". With other Chromium-based apps open, it reported about 2.5 GB. It now sums only the Playwright processes started by the run (descendants of the Python process). Re-measured after the fix: 310 MB on `quotes.toscrape.com/js/`, the same as the first run, so the earlier figures stand.
