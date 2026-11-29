# Results on the shared test articles

One file per link of `scouting/articles.md` on `main`, from a local run of `extract.py` on 2026-11-29 (macOS arm64). Each file holds the metadata, the method, the word counts and a note on quality, but not the extracted text.

| File | Link | Method | Words |
| --- | --- | --- | --- |
| [01](01.md) | https://arxiv.org/abs/2611.34147 | static | 400 |
| [02](02.md) | https://www.anthropic.com/research/migrating-api-to-rust | static | 3932 |
| [03](03.md) | https://huggingface.co/papers/2611.28947 | static | 506 |
| [04](04.md) | https://huggingface.co/papers/2611.28244 | static | 502 |
| [05](05.md) | https://huggingface.co/blog/training-swarms | static | 2744 |
| [06](06.md) | https://deepmind.google/blog/interpreting-mass-spectra-with-google-antigravity/ | static | 1611 |
| [07](07.md) | https://huggingface.co/blog/ggml-org/llamacpp-amd-bench | static | 513 |

The same articles loaded with JavaScript, from the test pages of PR #110: [`test-pages.md`](test-pages.md).
