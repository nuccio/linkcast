# Test articles

Real article pages for the scouting branches (extraction, translation, speech), given by the maintainer on 2026-11-29. Only the titles, kinds and links are kept here; the text of the articles is never stored in the repository. Titles not in English in the maintainer's list are translated.

| # | Kind | Title | Link |
| --- | --- | --- | --- |
| 1 | Paper | Letting Models Manage Their Own Context: Where We Stand | https://arxiv.org/abs/2611.34147 |
| 2 | Approach | Migrating our Messages API to Rust | https://www.anthropic.com/research/migrating-api-to-rust |
| 3 | Paper | NightWatch: Proactive Perception for Computer-Use Agents | https://huggingface.co/papers/2611.28947 |
| 4 | Paper | Demystifying the Autoresearch Harness: Context and Skills in Self-Evolving Agents | https://huggingface.co/papers/2611.28244 |
| 5 | Approach | Swarms, Flocks, Gangs: building, training and evaluating multi-agent systems | https://huggingface.co/blog/training-swarms |
| 6 | Approach | Mass Spec Skills for Google Antigravity | https://deepmind.google/blog/interpreting-mass-spectra-with-google-antigravity/ |
| 7 | Open source | llama.cpp benchmark dashboard for AMD Ryzen and Radeon | https://huggingface.co/blog/ggml-org/llamacpp-amd-bench |

## Notes

- Links 1, 3 and 4 are abstract pages (arXiv, Hugging Face Papers), not the full paper. An extractor run on them gets the abstract only; the full text is in the HTML or PDF version of the paper.
- Links 2, 5, 6 and 7 are blog posts, the expected kind of input.
- This file is on `main` so that every `scouting/<N>-<topic>` branch, created from `main`, has it; the scouting work itself stays on those branches.
