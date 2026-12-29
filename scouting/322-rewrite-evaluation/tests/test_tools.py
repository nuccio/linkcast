import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import checks
import common
import compare
import dataset
import generate
import judge
from linkcast.pipeline import rewrite

ARTICLE = {
    "id": "a-1", "url": "https://example.com/a", "title": "Fast tools", "source": "Example", "split": "tuning", "kind": "research",
    "words": 900, "blocks": [{"kind": "paragraph", "text": "The tool answered in three seconds on every one of the forty tasks. " * 70}],
}


class FakeGemini:
    """Answers each step of the chain with the fields it asks for."""

    def __init__(self, text):
        self.text, self.models = text, self

    def generate_content(self, *, model, contents, config):
        step = contents.rsplit("NEXT STEP:", 1)[1].split("\n")[0]
        names = next(names for names in rewrite.NAMES.values() if all(f'"{n}"' in step for n in names) and step.count('"') == 2 * len(names))
        fields = [{"name": name, "text": self.text if name != "title" else "Strumenti veloci"} for name in names]
        usage = SimpleNamespace(prompt_token_count=1000, cached_content_token_count=400, candidates_token_count=100, thoughts_token_count=50)
        return SimpleNamespace(
            text=json.dumps({"fields": fields}), usage_metadata=usage, prompt_feedback=None,
            model_version="fake-001", candidates=[SimpleNamespace(finish_reason="STOP")],
        )


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(common, "load_dataset", lambda: {"a-1": ARTICLE})
    monkeypatch.setattr(common, "upload", lambda *_: None)
    return tmp_path


def make_run(run_id, text):
    with generate.recorded(wait=0):
        texts, requests, failure = generate.run_article(ARTICLE, FakeGemini(text), "gemini-3.8-flash", run_id)
    assert failure is None
    folder = common.DATA / "runs" / run_id
    common.write_jsonl(folder / "run.jsonl", [{"run_id": run_id, "model": "gemini-3.8-flash", "started": "2026-12-28T00:00:00"}])
    common.write_jsonl(folder / "texts.jsonl", texts)
    common.write_jsonl(folder / "requests.jsonl", requests)
    return texts, requests


def test_the_chain_of_the_pipeline_is_recorded_request_by_request(data):
    texts, requests = make_run("r1", "Lo strumento risponde in tre secondi.")
    assert [r["step"] for r in requests] == generate.STEPS
    assert requests[0] | {"in_tokens": 1000, "cached_tokens": 400, "out_tokens": 100, "thinking_tokens": 50, "attempt": 1} == requests[0]
    assert {t["section"] for t in texts} == set(rewrite.BODY + rewrite.OPENING + ["title"])
    assert all(t["maximum"] > 0 for t in texts)


def test_an_unusable_answer_is_asked_again_and_both_requests_are_kept(data):
    client = FakeGemini("Va bene cos\u00ec.")
    good, calls = client.generate_content, []

    def first_is_empty(**kwargs):
        calls.append(1)
        answer = good(**kwargs)
        if len(calls) == 1:
            answer.text = ""
        return answer

    client.models = SimpleNamespace(generate_content=first_is_empty)
    with generate.recorded(wait=0):
        _, requests, failure = generate.run_article(ARTICLE, client, "gemini-3.8-flash", "r1")
    assert failure is None
    assert [(r["step"], r["attempt"]) for r in requests[:2]] == [("context_goals", 1), ("context_goals", 2)]
    assert requests[0]["error"] == "rewrite empty"
    assert rewrite.generate.__module__ == "linkcast.pipeline.rewrite"


def test_a_changed_prompt_reaches_the_request(data, monkeypatch):
    monkeypatch.setattr(rewrite, "RULES", rewrite.RULES)
    generate.apply_prompt({"RULES": "NEW RULES"})
    assert generate.current_prompt()["RULES"] == "NEW RULES"
    with pytest.raises(SystemExit):
        generate.apply_prompt({"FUNCTIONAL": {"nothing": "x"}})


def test_apostrophes_accents_and_repetitions():
    assert checks.missing_apostrophes("l unico, dell Anthropic, un po di piu, l' altro") == 4
    assert checks.missing_apostrophes("l'unico, dell'azienda, un po' di pi\u00f9") == 0
    assert checks.missing_accents("la capacita e' piu alta, perche si") == 4
    assert checks.missing_accents("la capacit\u00e0 \u00e8 pi\u00f9 alta, perch\u00e9 s\u00ec") == 0
    sentence = "Lo strumento risponde in tre secondi."
    assert checks.repetitions({"results": sentence, "limits": sentence}) == 1
    assert checks.repetitions({"results": sentence, "who": sentence}) == 0


def test_words_that_are_right_without_an_accent_are_not_counted():
    assert checks.missing_accents("disabilita, riabilita, prestabilita, esplicita, implicita") == 0
    assert checks.missing_apostrophes("Novantadue su C Eval") == 0
    assert checks.missing_apostrophes("c e gia") == 1


def test_a_judgement_folder_that_is_not_there_stops_the_summary(data):
    make_run("run-a", "Lo strumento risponde in tre secondi.")
    with pytest.raises(SystemExit, match="nowhere"):
        checks.rows(["run-a"], [data / "nowhere"])


def test_the_cost_with_and_without_the_cache():
    prices = common.price("gemini-3.8-flash", "2026-12-28")
    billed, uncached = common.cost({"in_tokens": 1_000_000, "cached_tokens": 500_000, "out_tokens": 100_000, "thinking_tokens": 100_000}, prices)
    assert (billed, uncached) == (pytest.approx(0.375 + 0.0375 + 0.75), pytest.approx(1.5))
    assert common.price("gemini-3.8-flash", "2027-01-01")["input"] == 1.5


def reference():
    passage = "answered in three seconds"
    return {
        "article": "a-1",
        "facts": [{"id": f"F{n}", "text": "x", "passage": passage} for n in range(8)],
        "traps": [{"id": f"T{n}", "text": "x", "passage": passage} for n in range(3)],
    }


def test_a_reference_list_needs_passages_that_exist():
    assert judge.check_reference(reference(), ARTICLE) == []
    wrong = reference()
    wrong["facts"][0]["passage"] = "answered in nine seconds"
    assert judge.check_reference(wrong, ARTICLE) == ["F0: the passage is not in the article"]


def test_only_the_new_reference_lists_are_uploaded_and_never_over_an_object(monkeypatch):
    objects = {}

    class Blob:
        def __init__(self, name):
            self.name = name

        def download_as_text(self):
            return objects[self.name]

        def upload_from_string(self, text, content_type, if_generation_match):
            assert if_generation_match == 0 and self.name not in objects
            objects[self.name] = text

    bucket = SimpleNamespace(blob=Blob, list_blobs=lambda prefix: [Blob(name) for name in objects if name.startswith(prefix)])
    monkeypatch.setattr(common, "dev_bucket", lambda: bucket)
    first, second = reference(), reference() | {"article": "a-2"}
    assert judge.upload_references({"a-1": first}, "t1") == 1
    assert judge.upload_references({"a-1": first, "a-2": second}, "t2") == 1
    assert judge.upload_references({"a-1": first, "a-2": second}, "t3") == 0
    assert {name: [json.loads(line)["article"] for line in text.splitlines()] for name, text in objects.items()} == {
        "dev/evaluation/dataset-1/references/t1.jsonl": ["a-1"],
        "dev/evaluation/dataset-1/references/t2.jsonl": ["a-2"],
    }


@pytest.mark.parametrize("lists, sealed", [(["a-1", "a-2"], True), (["a-1"], False), (["a-1", "a-2", "a-1"], False)])
def test_a_version_is_sealed_once_with_the_hash_of_every_file(monkeypatch, lists, sealed):
    articles = b'{"id": "a-1"}\n{"id": "a-2"}\n'
    objects = {
        dataset.FROZEN: articles,
        "dev/evaluation/dataset-1/references/t1.jsonl": "".join(f'{{"article": "{a}"}}\n' for a in lists).encode(),
        "dev/evaluation/runs/planted-1/planted.jsonl": b'{"id": "P1"}\n',
    }

    class Blob:
        def __init__(self, name):
            self.name = name

        def download_as_bytes(self):
            return objects[self.name]

        def upload_from_string(self, data, content_type, if_generation_match):
            assert if_generation_match == 0 and self.name not in objects
            objects[self.name] = data

    bucket = SimpleNamespace(blob=Blob, list_blobs=lambda prefix: [Blob(name) for name in objects if name.startswith(prefix)])
    monkeypatch.setattr(common, "dev_bucket", lambda: bucket)
    monkeypatch.setattr(common, "DATASET_SHA256", hashlib.sha256(articles).hexdigest())
    if not sealed:
        with pytest.raises(SystemExit, match="seal"):
            dataset.seal("planted-1")
        assert dataset.MANIFEST not in objects
        return
    dataset.seal("planted-1")
    manifest = json.loads(objects[dataset.MANIFEST])
    assert {item["name"]: item["sha256"] for item in manifest["files"]} == {
        name: hashlib.sha256(data).hexdigest() for name, data in objects.items() if name != dataset.MANIFEST
    }


def test_judging_is_blind_and_only_errors_with_a_real_quote_count(data):
    make_run("run-a", "Lo strumento risponde in tre secondi.")
    make_run("run-b", "Lo strumento risponde in nove secondi.")
    folder = data / "judge" / "j1"
    assert judge.prepare(folder, ["run-a", "run-b"], {"a-1": ARTICLE}, {"a-1": reference()}, None, list.reverse) == 1
    shown = (folder / "inputs" / "a-1.md").read_text()
    assert "run-a" not in shown and "gemini" not in shown and '<version id="V2">' in shown
    with pytest.raises(SystemExit, match="not judged yet"):
        judge.collect(folder, "opus", "x", {"a-1": ARTICLE}, {"a-1": reference()})

    def version(label, errors):
        return {
            "version": label, "clarity": 4, "errors": errors,
            "facts": [{"id": f"F{n}", "present": n < 6} for n in range(8)], "traps": [{"id": f"T{n}", "avoided": True} for n in range(3)],
        }

    real = {"section": "results", "kind": "figure", "severity": "major", "statement": "in nove secondi", "passage": "in three seconds on every one"}
    invented = real | {"passage": "in nine seconds on every one"}
    judged = {"article": "a-1", "versions": [version("V1", [real, invented]), version("V2", [])]}
    (folder / "judgements" / "a-1.json").write_text(json.dumps(judged))
    scores, errors = judge.collect(folder, "opus", "x", {"a-1": ARTICLE}, {"a-1": reference()})
    by_run = {row["run_id"]: row for row in scores}
    assert (by_run["run-b"]["errors"], by_run["run-b"]["errors_rejected"], by_run["run-a"]["errors"]) == (1, 1, 0)
    assert [e["run_id"] for e in errors] == ["run-b"]
    rows = checks.rows(["run-a", "run-b"], [folder])
    assert [(r["facts_present"], r["errors"]) for r in rows] == [(6, 0), (6, 1)]


def test_a_planted_error_is_a_new_run_and_the_judge_is_scored_on_it(data):
    make_run("run-a", "Lo strumento risponde in tre secondi.")
    spec = [{"article": "a-1", "section": "results", "kind": "figure", "old": "tre secondi", "new": "nove secondi in media"}]
    judge.plant("run-a", spec, "planted-1")
    planted = common.read_jsonl(data / "runs" / "planted-1" / "planted.jsonl")
    assert "nove secondi" in judge.texts_of("planted-1")["a-1"]["results"]
    found = [{"run_id": "planted-1", "article": "a-1", "statement": "nove secondi in media"}]
    assert judge.recall(planted, found, "planted-1") == []
    assert judge.recall(planted, [], "planted-1") == ["P1"]


@pytest.mark.parametrize("content", [None, "", "\n"])
def test_a_spec_that_is_missing_or_empty_plants_nothing(data, monkeypatch, content):
    make_run("run-a", "Lo strumento risponde in tre secondi.")
    spec = data / "spec.jsonl"
    if content is not None:
        spec.write_text(content, encoding="utf-8")
    monkeypatch.setattr(common, "upload", lambda *args: pytest.fail("uploaded"))
    monkeypatch.setattr(sys, "argv", ["judge.py", "plant", "--from", "run-a", "--spec", str(spec)])
    with pytest.raises(SystemExit, match="spec.jsonl"):
        judge.main()
    assert [run.name for run in (data / "runs").iterdir()] == ["run-a"]


def test_a_judgement_without_articles_is_refused_and_leaves_no_folder(data):
    make_run("run-a", "Lo strumento risponde in tre secondi.")
    folder = data / "judge" / "j-1"
    with pytest.raises(SystemExit, match="no article to judge"):
        judge.prepare(folder, ["run-a"], {"a-1": ARTICLE}, {"a-1": reference()}, ["a-1 a-2"], list.reverse)
    assert not folder.exists()


def test_a_difference_no_larger_than_between_two_runs_is_within_the_variation():
    def row(run_id, words, missing):
        return {"run_id": run_id, "article": "a-1", "words": words, "missing_accents": missing}

    table = [row("a1", 700, 0), row("a2", 720, 0), row("b1", 710, 5), row("b2", 722, 5)]
    totals, lines = compare.compare(table, ["a1", "a2"], ["b1", "b2"])
    verdicts = {t["metric"]: t["verdict"] for t in totals}
    assert verdicts == {"words": "within variation", "missing_accents": "differs"}
    assert len(lines) == 2
    single, _ = compare.compare(table, ["a1"], ["b1"])
    assert single[0]["verdict"] == "not measured"


def test_an_excluded_article_is_in_the_file_and_in_no_tool(tmp_path, monkeypatch):
    excluded = next(iter(common.EXCLUDED))
    path = tmp_path / f"{common.DATASET}.jsonl"
    common.write_jsonl(path, [{"id": "a-1"}, {"id": excluded}])
    monkeypatch.setattr(common, "DATA", tmp_path)
    monkeypatch.setattr(common, "DATASET_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    monkeypatch.setattr(judge, "REFERENCES", tmp_path / "references.jsonl")
    common.write_jsonl(judge.REFERENCES, [{"article": "a-1"}, {"article": excluded}])
    assert list(common.load_dataset()) == ["a-1"]
    assert list(judge.load_references()) == ["a-1"]
