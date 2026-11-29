# Scouting #11: Italian voice samples

Technology scouting for issue #11, asked for directly by the maintainer on 2026-11-29. This branch is never merged into `main`.

`samples.py` makes one short MP3 sample per Italian (`it-IT`) voice of Cloud Text-to-Speech, so the maintainer can choose by listening. It translates an original English text of four sentences (a date, a number, a name, a quotation and a question) into Italian with Cloud Translation, then synthesizes it with every voice.

```bash
python3 -I samples.py
```

- It uses the restricted scouting key (see "API key for scouting" in `scouting/README.md`) and the synchronous `synthesizeSpeech`, which accepts the key and returns the audio directly; nothing is written to the bucket.
- Output in `samples/`, ignored by git: one `<voice>.mp3` per voice, `text.txt` and `index.html` with one player per voice.
- Run of 2026-11-29: 40 voices (Chirp3 HD, Neural2, Standard, Wavenet), 40 samples, no failures, 3.7 MB; the Italian text is 311 characters, so about 12,500 characters were synthesized in all.

## Open

- [ ] The maintainer listens and records the chosen voice in a comment on #11.
- [x] Episodes use Long Audio Synthesis: the maintainer's run of 2026-11-29 (`scouting/16-progress/probe.py --gcloud-login --voice it-IT-Chirp3-HD-Sadachbia`) shows that it accepts the chosen voice.
- [ ] Choice (2026-11-29): male Chirp3 HD voices, favourite `it-IT-Chirp3-HD-Sadachbia`, possibly a different voice per episode; the rotation rule is open, see the comment on #11.
- [ ] #11 asks for samples from real articles translated by #8; these come from an original text instead.
