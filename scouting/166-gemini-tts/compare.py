"""Build compare.html: one self-contained page, kept on the maintainer's Mac.

Standard library only: python3 -I scouting/166-gemini-tts/compare.py

The page has all its CSS and JavaScript inline, loads nothing from the network, and refers to the
audio by relative paths, so it only works next to the audio in OUT_DIR (default
~/linkcast-scouting/166-gemini-tts, override with SAMPLES_DIR). It is never committed, and neither
are the audio, the usage listings or the cost data: only these scripts and the README are.

Data: costs.py (catalog(): prices in force from 2027-01-01, rates, limits, the usage averages when
the two listings in OUT_DIR/usage/ exist) and the audio files on disk. The monthly costs are computed
live in the page from a volume (episodes a day), so every figure moves with the selector.
"""

import importlib.util
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_DIR = Path(os.environ.get("SAMPLES_DIR", Path.home() / "linkcast-scouting" / "166-gemini-tts"))

# file path (relative to OUT_DIR) -> (model key, voice, source of the sample)
PUBLIC = {
    "public/google/chirp3-hd-sadachbia.wav": ("chirp3hd", "Sadachbia", "Google docs demo (Chirp 3 HD page)"),
    "public/google/gemini-3p1-flash-callirrhoe.wav": ("gemini31flash", "Callirrhoe", "Google docs demo (Gemini-TTS page)"),
    "public/google/gemini-tts-flash-kore-fast.wav": ("gemini25flash", "Kore, fast", "Google docs demo (Gemini-TTS page)"),
    "public/google/gemini-tts-flash-lite-aoede-elated.wav": ("gemini25flashlite", "Aoede, elated", "Google docs demo (Gemini-TTS page)"),
    "public/google/gemini-tts-pro-callirhoe-amused.wav": ("gemini25pro", "Callirrhoe, amused", "Google docs demo (Gemini-TTS page)"),
    "public/elevenlabs/marcotrox.mp3": ("el-previews", "MarcoTrox", "ElevenLabs Italian page, voice preview"),
    "public/elevenlabs/marco.mp3": ("el-previews", "Marco", "ElevenLabs Italian page, voice preview"),
    "public/elevenlabs/carmelo-la-rosa.mp3": ("el-previews", "Carmelo La Rosa", "ElevenLabs Italian page, voice preview"),
    "public/elevenlabs/antonio-farina.mp3": ("el-previews", "Antonio Farina", "ElevenLabs Italian page, voice preview"),
    "public/elevenlabs/chris-basetta.mp3": ("el-previews", "Chris Basetta", "ElevenLabs Italian page, voice preview"),
}

# article samples of samples.py synth: <article>-<name>.mp3 -> model key and what was different
ARTICLE_SAMPLES = {
    "chirp3hd": ("chirp3hd", ""), "gemini25flash-host": ("gemini25flash", "prompt host"),
    "gemini25pro-host": ("gemini25pro", "prompt host"), "gemini31flash-host": ("gemini31flash", "prompt host"),
    "gemini25pro-journalist": ("gemini25pro", "prompt journalist"), "gemini25pro-plain": ("gemini25pro", "prompt plain"),
}


def load_costs():
    spec = importlib.util.spec_from_file_location("costs", HERE / "costs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def samples_on_disk(keys: set[str]) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {k: [] for k in keys}
    for path in sorted(OUT_DIR.glob("brief*.*")):
        stem, _, key = path.stem.partition("-")
        if key in found and path.suffix in (".mp3", ".wav"):
            found[key].append({"src": path.name, "label": "brief 6, our text", "own": True, "brief": True, "voice": "", "text": "brief6"})
    for path in sorted(OUT_DIR.glob("[0-9][0-9]-*.mp3")):
        number, _, name = path.stem.partition("-")
        if name in ARTICLE_SAMPLES and ARTICLE_SAMPLES[name][0] in found:
            key, variant = ARTICLE_SAMPLES[name]
            label = f"article {int(number)}, our text" + (f" ({variant})" if variant else "")
            found[key].append({"src": path.name, "label": label, "own": True, "brief": False, "voice": "Sadachbia", "text": f"article{int(number)}"})
    for rel, (key, voice, source) in PUBLIC.items():
        if key in found and (OUT_DIR / rel).exists():
            found[key].append({"src": rel, "label": source, "own": False, "brief": False, "voice": voice})
    return found


def main() -> None:
    costs = load_costs()
    catalog = costs.catalog()
    samples = samples_on_disk({m["key"] for m in catalog["models"]})
    for model in catalog["models"]:
        if model["kind"] != "none" and not any(s["brief"] for s in samples[model["key"]]):
            if "No brief 6 sample yet" not in " ".join(model["notes"]):
                model["notes"].append("No brief 6 sample yet.")
    # The Italian text that was read, as the audio step builds it (title, then text), for the samples of our own text.
    spec = importlib.util.spec_from_file_location("samples", HERE / "samples.py")
    sm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sm)
    sm.OUT_DIR = OUT_DIR
    texts = {"brief6": sm.brief_text()}
    for numbers in {s["text"] for v in samples.values() for s in v if s.get("text", "").startswith("article")}:
        number = int(numbers.removeprefix("article"))
        if sm.italian_path(number).exists():
            texts[numbers] = sm.italian(number)
    data = json.dumps({"catalog": catalog, "samples": samples, "texts": texts}).replace("</", "<\\/")
    (OUT_DIR / "compare.html").write_text(PAGE.replace("__DATA__", data), encoding="utf-8")
    print(f"wrote {OUT_DIR / 'compare.html'} ({sum(len(v) for v in samples.values())} samples)")


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Voices for LinkCast: cost and samples</title>
<style>
:root{--bg:#fafafa;--fg:#1c1c1c;--mut:#666;--line:#ddd;--acc:#1a56db;--ok:#17803d;--no:#a33;--card:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--fg:#eee;--mut:#9a9a9a;--line:#333;--acc:#6ea0ff;--ok:#5ec27f;--no:#e88;--card:#202020}}
*{box-sizing:border-box}body{margin:0;font:15px/1.4 system-ui,sans-serif;background:var(--bg);color:var(--fg)}
main{max-width:980px;margin:0 auto;padding:1em}h1{font-size:1.3em;margin:.2em 0 .6em}h2{font-size:1.05em}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:.8em 1em;margin:.7em 0}
.top b{font-size:1.15em}.mut{color:var(--mut)}.ok{color:var(--ok)}.amber{color:#b7791f}.no{color:var(--no)}
.bar{display:flex;flex-wrap:wrap;gap:.6em 1em;align-items:center}
button,select{font:inherit;padding:.25em .6em;border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--fg)}
button.on{background:var(--acc);color:#fff;border-color:var(--acc)}input[type=range]{width:12em}
.row{display:grid;grid-template-columns:7em 1fr 8em 6em 7em;gap:.4em .8em;align-items:center;padding:.5em .6em;border-top:1px solid var(--line);cursor:pointer}
.row.head{cursor:default;font-weight:600;color:var(--mut);border-top:0}.row:not(.head):hover{background:rgba(127,127,127,.1)}
.detail{padding:.4em 1em 1em;border-top:1px dashed var(--line)}.detail dt{font-weight:600;margin-top:.5em}.detail dd{margin:0}
.sample{display:flex;flex-wrap:wrap;gap:.4em .8em;align-items:center;margin:.4em 0}.sample audio{max-width:100%}
.txt{white-space:pre-wrap;max-height:16em;overflow:auto;padding:.4em .6em;border:1px solid var(--line);border-radius:6px;font-size:.9em}details.text{margin:0 0 .5em}.tag{font-size:.8em;padding:0 .5em;border-radius:99px;border:1px solid var(--line)}.tag.own{border-color:var(--ok);color:var(--ok)}
details summary{cursor:pointer;font-weight:600}table{border-collapse:collapse}td,th{border:1px solid var(--line);padding:.2em .5em;text-align:left}
@media (max-width:640px){.row{grid-template-columns:1fr 1fr;grid-template-areas:"n n" "c f" "p b"}
.row.head{display:none}.row .n{grid-area:n;font-weight:600}.row .c{grid-area:c}.row .f{grid-area:f}.row .p{grid-area:p}.row .b{grid-area:b}}
</style></head><body><main>
<h1>Voices for LinkCast: cost and samples</h1>
<details class="card" id="texts"><summary>Text read in every brief 6 sample</summary></details>
<div class="card top" id="top"></div>
<div class="card bar"><span>Episodes a day:</span>
<button data-d="2">2</button><button data-d="5">5</button>
<input type="range" id="slider" min="1" max="10" step="1"><b id="dval"></b>
<span class="mut">| Provider:</span><span id="filters"></span>
<span class="mut">| Speed:</span><select id="speed"><option>1</option><option>1.25</option><option>1.5</option><option>1.75</option><option>2</option></select></div>
<div class="card" id="list" style="padding:0"></div>
<details class="card"><summary>Inputs and price lists</summary><div id="inputs"></div></details>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
const D = JSON.parse(document.getElementById('data').textContent), C = D.catalog, S = D.samples, T = D.texts;
const $ = id => document.getElementById(id), el = (t, c, x) => { const e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; return e; };
let perDay = 5, provider = 'All', open = null, speed = 1, current = null;
const player = new Audio();
const usd = v => v.toFixed(2) + ' USD';
function cost(m, n) {  // monthly figures for n episodes; null when there is no usage data or no price
  const u = C.usage; if (!u || m.kind === 'none') return null;
  const chars = n * u.mean_chars, seconds = chars * m.spc, r = {chars, minutes: seconds / 60};
  if (m.kind === 'chirp') { r.cost = Math.max(0, chars - m.free_chars) * m.per_char; r.covers = chars <= m.free_chars; r.plan = ''; }
  else if (m.kind === 'gemini') { r.cost = chars / C.text_chars_per_token / 1e6 * m.text_price + seconds * C.audio_tokens_per_second / 1e6 * m.audio_price; r.covers = false; r.plan = ''; }
  else { let best = null; C.eleven_plans.forEach(p => { const inc = m.plan_col === 3 ? p.turbo : p.v4; if (p.name === 'Free' && chars > inc) return; const extra = Math.max(0, chars - inc), v = p.usd + extra / 1000 * m.per_1k; if (!best || v < best.v) best = {v, name: p.name + (extra ? ' + ' + Math.round(extra).toLocaleString() + ' extra characters' : '')}; }); r.cost = best.v; r.covers = chars <= m.free_chars; r.plan = best.name; }
  return r;
}
function freeState(m, r) {  // [text, class, tooltip] of the free tier column
  if (m.provider === 'ElevenLabs') return ['not usable', 'mut', 'The Free API plan is non-commercial only and cannot use Voice Library voices (MarcoTrox), so the pipeline cannot use it.'];
  if (!m.free_chars) return ['none', 'mut', 'This model has no free tier.'];
  const share = Math.min(1, m.free_chars / r.chars);
  return share >= 1 ? ['covers it', 'ok', ''] : ['covers ' + Math.floor(share * 100) + '%', 'amber', 'The free tier covers this share of the monthly characters.'];
}
function setSpeed(a) { a.defaultPlaybackRate = a.playbackRate = speed; }
function play(src, btn) {
  if (current && current.btn) current.btn.textContent = '▶';
  if (current && current.src === src && !player.paused) { player.pause(); current = null; return; }
  player.src = src; setSpeed(player); player.play(); current = {src, btn}; if (btn) btn.textContent = '❚❚';
}
player.addEventListener('ended', () => { if (current && current.btn) current.btn.textContent = '▶'; current = null; });
function renderTop() {
  const t = $('top'); t.textContent = '';
  if (!C.usage) { t.append(el('b', '', 'No usage data yet'), el('div', 'mut', 'Costs need the two listings of the dev bucket in usage/ (see the README). The samples and the rates below already work.')); return; }
  const rows = C.models.map(m => [m, cost(m, perDay * 30)]).filter(x => x[1] && isFinite(x[1].cost)).sort((a, b) => a[1].cost - b[1].cost);
  const [m, r] = rows[0]; const chirp = rows.find(x => x[0].key === 'chirp3hd');
  t.append(el('div', 'mut', `At ${perDay} episodes a day (${perDay * 30} a month), prices in force from ${C.prices_from}:`));
  const b = el('div'); b.append(el('b', '', m.name), ' costs ', el('b', '', usd(r.cost) + ' a month'), r.plan ? ` (${r.plan} plan)` : '', ' — free tier coverage: ');
  const fs = freeState(m, r), fb = el('b', fs[1], fs[0]); fb.title = fs[2]; b.append(fb); t.append(b);
  if (chirp && chirp[0] !== m) t.append(el('div', 'mut', `Chirp 3 HD, today's voice: ${usd(chirp[1].cost)} a month.`));
  t.append(el('div', 'mut', `About ${Math.round(r.minutes)} minutes of audio and ${Math.round(r.chars).toLocaleString()} characters a month.`));
}
function renderList() {
  const list = $('list'); list.textContent = '';
  const head = el('div', 'row head'); ['Provider', 'Model', 'Monthly cost', 'Free tier coverage', 'Brief 6'].forEach(h => head.append(el('div', '', h))); list.append(head);
  C.models.filter(m => provider === 'All' || m.provider === provider).forEach(m => {
    const r = cost(m, perDay * 30), row = el('div', 'row');
    row.append(el('div', 'mut', m.provider), el('div', 'n', m.name));
    row.append(el('div', 'c', r ? usd(r.cost) + (r.plan ? ` (${r.plan})` : '') : (m.kind === 'none' ? 'n/a' : '—')));
    const f = el('div', 'f', '—'); if (r) { const fs = freeState(m, r); f.textContent = fs[0]; f.className = 'f ' + fs[1]; f.title = fs[2]; } row.append(f);
    const p = el('div', 'p'), brief = (S[m.key] || []).find(s => s.brief);
    if (brief) { const b = el('button', '', '▶'); b.title = 'Play brief 6'; b.addEventListener('click', e => { e.stopPropagation(); play(brief.src, b); }); p.append(b); } else p.append(el('span', 'mut', 'none'));
    row.append(p); row.addEventListener('click', () => { open = open === m.key ? null : m.key; renderList(); }); list.append(row);
    if (open === m.key) list.append(detail(m, r));
  });
}
function detail(m, r) {
  const d = el('div', 'detail'), dl = el('dl');
  const add = (k, v) => { dl.append(el('dt', '', k), el('dd', '', v)); };
  add('Price basis', `${m.basis} (price lists read ${C.price_read})`);
  add('Limit per request', m.limits);
  add('Free tier', m.free_terms);
  if (r) add('At this volume', `${Math.round(r.minutes)} minutes and ${Math.round(r.chars).toLocaleString()} characters a month, ${usd(r.cost)}${r.plan ? ' on the ' + r.plan + ' plan' : ''}; seconds per character from: ${m.spc_source}`);
  if (m.notes.length) { const dt = el('dt', '', 'Notes'), dd = el('dd'); const ul = el('ul'); m.notes.forEach(n => ul.append(el('li', '', n))); dd.append(ul); dl.append(dt, dd); }
  d.append(dl, el('b', '', 'Sample: brief 6, the same text for every model'));
  const all = S[m.key] || [], list = all.filter(s => s.brief), extra = all.filter(s => !s.brief);
  const addSample = (box, s) => {
    const row = el('div', 'sample'), a = document.createElement('audio'); a.controls = true; a.preload = 'none'; a.src = s.src; a.addEventListener('play', () => { player.pause(); setSpeed(a); });
    const sel = el('select'); [1, 1.25, 1.5, 1.75, 2].forEach(v => sel.append(new Option(v + '\u00D7', v))); sel.value = speed; sel.addEventListener('change', () => { a.defaultPlaybackRate = a.playbackRate = Number(sel.value); });
    row.append(el('span', 'tag ' + (s.own ? 'own' : ''), s.own ? 'our text' : 'vendor demo'), s.label + (s.voice ? ' \u2014 ' + s.voice : ''), a, sel); box.append(row);
  };
  if (!list.length) d.append(el('div', 'mut', 'No brief 6 sample for this model yet.'));
  list.forEach(s => addSample(d, s));
  if (extra.length) { const x = el('details'); x.append(el('summary', 'mut', 'Other samples, with different texts (' + extra.length + ')')); extra.forEach(s => addSample(x, s)); d.append(x); }
  return d;
}
function renderInputs() {
  const x = $('inputs'), u = C.usage; x.textContent = '';
  const ul = el('ul');
  if (u) [`${u.episodes} dev episodes, ${u.outliers} over 20 minutes (${Math.round(u.outlier_minutes_share * 100)}% of all minutes; they are paid for too, the pipeline does not cut long articles)`,
    `Mean of the others: ${u.mean_minutes.toFixed(1)} minutes, about ${Math.round(u.mean_chars).toLocaleString()} characters (translation bytes of ${u.matched} matched episodes + ${u.brief_chars} for the brief); mean with outliers ${u.mean_minutes_all.toFixed(1)} minutes; MP3 ${u.bitrate_kbps} kbit/s`,
    'Scenarios: 5 episodes a day (DIGEST_MAX_ITEMS=5, 150 a month) and 2 a day (60 a month), projected from the mean episode: there is less than a month of data'].forEach(t => ul.append(el('li', '', t)));
  else ul.append(el('li', '', 'No usage data yet.'));
  x.append(ul, el('b', '', `Price lists (read ${C.price_read}; prices in force from ${C.prices_from})`));
  const pl = el('ul'); Object.entries(C.links).forEach(([k, v]) => { const li = el('li'), a = el('a', '', k); a.href = v; a.rel = 'noreferrer'; li.append(a, ' — ' + v); pl.append(li); });
  const plans = el('li', '', 'ElevenLabs API plans (USD a month, characters included for the v4 class / the Turbo class): ' + C.eleven_plans.map(p => `${p.name} ${p.usd}, ${p.v4.toLocaleString()} / ${p.turbo.toLocaleString()}`).join('; '));
  pl.append(plans); x.append(pl);
}
function renderAll() { $('dval').textContent = perDay + ' a day'; $('slider').value = perDay; document.querySelectorAll('button[data-d]').forEach(b => b.classList.toggle('on', Number(b.dataset.d) === perDay)); renderTop(); renderList(); }
document.querySelectorAll('button[data-d]').forEach(b => b.addEventListener('click', () => { perDay = Number(b.dataset.d); renderAll(); }));
$('slider').addEventListener('input', e => { perDay = Number(e.target.value); renderAll(); });
$('speed').addEventListener('change', e => { speed = Number(e.target.value); setSpeed(player); document.querySelectorAll('audio').forEach(setSpeed); document.querySelectorAll('.sample select').forEach(s => { s.value = speed; }); });
['All', ...new Set(C.models.map(m => m.provider))].forEach(p => { const b = el('button', '', p); b.addEventListener('click', () => { provider = p; document.querySelectorAll('#filters button').forEach(x => x.classList.toggle('on', x === b)); renderList(); }); if (p === 'All') b.classList.add('on'); $('filters').append(b); });
(function () {
  const box = $('texts');
  box.append(el('div', 'mut', 'The same text for every model (brief 6 of the digest, title first).'), el('div', 'txt', T.brief6));
})();
renderInputs(); renderAll();
</script></body></html>
"""

if __name__ == "__main__":
    main()
