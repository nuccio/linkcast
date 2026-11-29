# Scouting

Technology scouting is the work of an issue with the `investigation` label: trying a library, an API or an approach before it becomes a normal issue. The rules are under "Scouting" in [the workflow document](../docs/maintainer-agent-workflow.md).

## Where the scouting work lives

Each investigation lives on its own branch `scouting/<N>-<topic>`, created from `main`, in the folder `scouting/<N>-<topic>/`, with a `README.md` that holds the method, the results and the recommendation. These branches are pushed and never merged into `main`, so their folders are not here.

## What is on `main`

Only material shared by several investigations, so that every new scouting branch starts with it:

| File | Content |
| --- | --- |
| [`articles.md`](articles.md) | Real article pages to try (title, kind, link), for extraction, translation and speech |
| [`test-pages/`](test-pages/README.md) | Local pages that load the articles of `articles.md` with JavaScript, and the articles as JSON; the data is generated locally and never committed |

Only titles and links are stored: the text of an article is never kept in the repository. A file added here is in English, like the rest of the repository, and gets a row in the table above.
