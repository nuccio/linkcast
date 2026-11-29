# JavaScript test pages

Local pages that load real articles with JavaScript. A tool that reads only the downloaded HTML, with no headless browser, gets no article text from them. They test the rendering path of the extraction (Playwright) with real article text, and they can be reused by the other investigations (translation, speech), since each article is also available as JSON.

The text of the articles is never kept in the repository. `make_data.py` downloads the links of [`../articles.md`](../articles.md) once and writes the data into `data/`, which git ignores.

## Use

```bash
cd scouting/test-pages
uv run make_data.py
python3 -m http.server 8765 --bind 127.0.0.1
```

Then open `http://127.0.0.1:8765/`, which lists every article with its three pages.

| Page | What it tests |
| --- | --- |
| `article.html?id=NN` | No article text in the HTML; the whole article is built from `data/NN.json` with JavaScript |
| `article.html?id=NN&delay=5000` | The same, with the text inserted after 5 seconds (wait strategy) |
| `data/preview-NN.html` | The first 200 words are in the HTML and the JSON-LD declares the full `wordCount`; JavaScript appends the rest (preview of a longer article) |
| `data/NN.json` | The article as data: number, kind, source link, title, author, date, word count and paragraphs |

## Files

| File | Content |
| --- | --- |
| `make_data.py` | Builds `data/` from `../articles.md`: one request per article, with `robots.txt` checked and a pause between pages |
| `article.html`, `article.js`, `article.css` | The page that loads an article; the script inserts text with `textContent` only |
| `index.html` | The list of the test pages, from `data/index.json` |
| `.gitignore` | Keeps `data/` out of git |
