"""``linkcast-ctl verify --env dev|prod`` (#278, design #283; ``prod``: #357): prove that it works.

It creates a test user with the mark ``test_user``, sends one article, checks
the episode as a podcast app would, and removes the user and what they produced.
The check ``Voice`` (#324, design #325) sends the start and the end of that
episode to Speech-to-Text and compares what it heard with the transcript.
It deletes only a user with that mark. The creation is ``welcome.create_user``,
the deletion of a link ``Links.delete`` of the page, the one of the counters
``removal.delete_counters``.

``Logs`` is ``FAILED`` only for an error that is ours: of entry or feed, one in a
request with our user agent; of a step, one when no link of another user was
updated since the start. Any other error is ``not checked``: others use ``prod``.

It never prints an address, a token, a title, a text, a word heard, a project id
or a service address: of an unexpected error, only its type.
"""

import base64
import difflib
import html
import json
import re
import subprocess
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from xml.etree import ElementTree

import requests

from linkcast import removal, welcome
from linkcast.pipeline import episode
from linkcast.pipeline.captions import _frame, mp3_seconds
from linkcast.pipeline import sections
from linkcast.pipeline.entry import users
from linkcast.pipeline.step import LINK_ID
from linkcast.ui.backend.links import FOLDERS, Links

# PEP 274: public domain, final, 467 words.
ARTICLE_URL = "https://peps.python.org/pep-0274/"
# The range of the words per minute of an episode (design #283, section 5).
WORDS_PER_MINUTE = (100, 190)
CHECKS = ("User", "Run", "Feed and MP3", "Duration", "Transcript", "Voice", "Access", "Removal", "Logs")
STEPS = ("extraction", "rewrite", "audio", "mp3", "feed")
# The states of an execution that has not ended, or may not have: ``UNKNOWN`` when it could not be read.
RUNNING = ("ACTIVE", "QUEUED", "UNKNOWN")
RUN_TIME, RUN_WAIT = 600, 10  # seconds: the limit of a run, the pause between two polls
STOP_TIME, STOP_WAIT = 300, 5
CALL_TIMEOUT = 30  # of one `gcloud workflows executions` call
LOG_WAIT = 30
USER_AGENT = "linkcast-verify"  # of our requests: the logs tell them from those of others
RANGE = (100, 199)
PODCAST_TRANSCRIPT = "{https://podcastindex.org/namespace/1.0}transcript"
CUE = re.compile(r"^(\d\d):(\d\d):(\d\d)\.(\d{3}) --> (\d\d):(\d\d):(\d\d)\.(\d{3})", re.MULTILINE)
LOG_TEXT = re.compile(r"^(ERROR|Traceback)|\[ERROR\]")
LOG_SEVERITIES = ("ERROR", "CRITICAL", "ALERT", "EMERGENCY")
# The check of the voice (#324).
PIECE_SECONDS = 10  # of the audio sent from the start, and from the end
MIN_WORDS = 8  # heard in a piece
MIN_MATCH = 50  # per cent of the words heard that are at their place
TOLERANCE = 3  # words between a word heard and its place in the transcript
RETRY_WAIT, SPEECH_TIMEOUT = 5, 60  # seconds
SPEECH_URL = "https://eu-speech.googleapis.com/v2/projects/{project}/locations/eu/recognizers/_:recognize"

WHAT_STAYS = """What stays:
  - the runs of the workflow (user id, article address): 90 days
  - Cloud Logging: 30 days
  - the deleted files, recoverable in Cloud Storage: 7 days
  - old versions of the Firestore documents: 1 hour
  - the run history in BigQuery (link ids, times, results): no end"""

sleep = time.sleep
clock = time.monotonic


def http_client():
    import httpx

    return httpx.Client(timeout=60, headers={"User-Agent": USER_AGENT})


class Failed(Exception):
    """A condition of a check is false; the message is safe to print."""


class NotChecked(Exception):
    pass


@dataclass
class Settings:
    project: str
    region: str
    pipeline_bucket: str
    feed_bucket: str
    address: str  # TEST_USER, normalized
    entry_url: str
    feed_url: str
    environment: str


def expect(condition, reason: str) -> None:
    if not condition:
        raise Failed(reason)


def counts(errors: Counter) -> str:
    return ", ".join(f"{name}: {count}" for name, count in sorted(errors.items()))


def services(environment: str) -> list[str]:
    """The services of a run; the web page is not used."""
    return [f"linkcast-entry-{environment}", f"linkcast-feed-{environment}"] + [
        f"linkcast-step-{step}-{environment}" for step in STEPS
    ]


def pieces(data: bytes) -> tuple[bytes, bytes]:
    """The first and the last ``PIECE_SECONDS`` of an MP3, in whole frames."""
    at, frames = 0, []
    while 0 <= at < len(data) - 3:
        frame = _frame(data, at)
        if frame is None:
            at = data.find(b"\xff", at + 1)
            continue
        frames.append((data[at : at + frame[0]], frame[1]))
        at += frame[0]

    def take(ordered) -> list[bytes]:
        taken, seconds = [], 0.0
        for content, length in ordered:
            seconds += length
            if seconds > PIECE_SECONDS:
                break
            taken.append(content)
        return taken

    return b"".join(take(frames)), b"".join(reversed(take(reversed(frames))))


def words(text: str) -> list[str]:
    """Lower case, no accents, no punctuation; an apostrophe splits too."""
    plain = unicodedata.normalize("NFKD", text.lower())
    return re.findall(r"[^\W_]+", "".join(c for c in plain if not unicodedata.combining(c)))


def transcript_words(transcript: str) -> list[str]:
    """The words of the cues of a WebVTT file, without its times."""
    lines = []
    for block in re.split(r"\n\s*\n", transcript.replace("\r\n", "\n")):
        _, timing, rest = block.partition("-->")
        if timing:
            lines += rest.split("\n")[1:]
    return words(html.unescape("\n".join(lines)))


def match(heard: list[str], said: list[str]) -> int:
    """The per cent of the words ``heard`` that are at their place from the start of ``said``."""
    near = said[: len(heard) + TOLERANCE]  # no word further on can count
    blocks = difflib.SequenceMatcher(None, heard, near, autojunk=False).get_matching_blocks()
    return 100 * sum(size for a, b, size in blocks if abs(a - b) <= TOLERANCE) // len(heard)


def is_error(entry: dict) -> bool:
    return entry.get("severity") in LOG_SEVERITIES or bool(LOG_TEXT.search(entry.get("textPayload") or ""))


class Verification:
    def __init__(self, settings: Settings, clients, gcloud, now):
        """``gcloud(argv, **options)`` runs one command and returns its result."""
        self.settings, self.clients, self.gcloud, self.now = settings, clients, gcloud, now
        self.database = clients.firestore
        self.links = Links(
            self.database,
            clients.storage.bucket(settings.pipeline_bucket),
            clients.storage.bucket(settings.feed_bucket),
            settings.environment,
        )
        self.http = http_client()
        self.results: dict[str, str] = {}
        self.interrupted = False
        self.tokens: dict[str, str] = {}
        self.execution = self.welcome_id = ""
        self.seen: set[str] = set()  # the ids of the links of the test user

    # ------------------------------------------------------------------ the flow

    def run(self) -> int:
        started = self.now()
        user = self.user_reference().get()
        if user.exists:
            if user.to_dict().get("test_user") is not True:
                print("linkcast-ctl: the user TEST_USER has no mark test_user: nothing changed")
                return 1
            print("removing what an interrupted run left", flush=True)
            self.check("Removal", self.remove)
            if self.results["Removal"] != "ok":
                print(f"Removal: {self.results['Removal']}")
                return 1
        self.run_checks()
        print("removing the test user", flush=True)
        self.check("Removal", self.check_removal, after_interrupt=True)
        self.check("Logs", lambda: self.check_logs(started))
        for name in CHECKS:
            print(f"{name}: {self.results[name]}")
        print(WHAT_STAYS)
        failed = any(result.startswith("FAILED") for result in self.results.values())
        return 1 if failed or self.interrupted else 0

    def run_checks(self) -> None:
        print("creating the test user", flush=True)
        self.check("User", self.create_user)
        if self.tokens:
            self.check("User", self.check_user)
        created = () if self.tokens else ("User",)
        self.check("Run", self.check_run, needs=created)
        self.check("Feed and MP3", self.check_feed, needs=(*created, "Run"))
        self.check("Duration", self.check_duration, needs=(*created, "Run", "Feed and MP3"))
        self.check("Transcript", self.check_transcript, needs=(*created, "Run", "Feed and MP3"))
        self.check("Voice", self.check_voice, needs=(*created, "Run", "Feed and MP3", "Transcript"))
        self.check("Access", self.check_access, needs=created)

    def check(self, name: str, function, needs=(), after_interrupt=False) -> None:
        """Run one check and keep its line."""
        if self.interrupted and not after_interrupt:
            self.results.setdefault(name, "not checked (interrupted)")
            return
        for needed in needs:
            if not self.results[needed].startswith("ok"):
                self.results[name] = f"not checked ({needed} failed)"
                return
        try:
            detail = function()
        except Failed as failure:
            result = f"FAILED ({failure})"
        except NotChecked as reason:
            result = f"not checked ({reason})"
        except KeyboardInterrupt:
            self.interrupted = True
            result = "not checked (interrupted)"
        except Exception as error:  # noqa: BLE001 - its text could hold an address or a token
            result = f"FAILED ({type(error).__name__})"
        else:
            result = f"ok ({detail})" if detail else "ok"
        self.results[name] = result

    # ------------------------------------------------------------------ the user

    def user_reference(self):
        return users.reference(self.database, self.settings.environment, self.settings.address)

    def create_user(self) -> None:
        tokens = {"feed": users.new_token(), "sending": users.new_token()}
        hashes = {f"{kind}_token": users.hash_token(token) for kind, token in tokens.items()}
        welcome.create_user(
            self.database,
            self.clients.storage.bucket(self.settings.feed_bucket),
            self.settings.environment,
            self.settings.address,
            hashes,
            "",
            self.now(),
            test_user=True,
        )
        self.tokens = tokens

    def my_links(self) -> dict[str, dict]:
        """The links of the test user, with all their fields."""
        found = {}
        for link_id in removal.find(self.clients, self.settings.environment, self.settings.address):
            snapshot = self.links.get(link_id, self.settings.address)
            if snapshot is not None:
                found[link_id] = snapshot.to_dict()
        self.seen.update(found)
        return found

    # ------------------------------------------------------------------ requests

    def feed_address(self, token: str) -> str:
        return f"{self.settings.feed_url}/feed/{token}/feed.xml"

    def get_feed(self):
        return self.http.request("GET", self.feed_address(self.tokens["feed"]))

    def send(self, token: str, body=None):
        """``POST /links``; with no body an accepted token still starts no run."""
        headers = {"Authorization": f"Bearer {token}"}
        return self.http.request("POST", f"{self.settings.entry_url}/links", headers=headers, json=body)

    def items(self) -> dict:
        """The items of the feed of the test user by episode name."""
        response = self.get_feed()
        expect(response.status_code == 200, f"the feed answered {response.status_code}")
        try:
            root = ElementTree.fromstring(response.content)
        except ElementTree.ParseError:
            raise Failed("the feed is not XML") from None
        expect(root.tag == "rss" and root.find("channel") is not None, "the feed is not RSS")
        return {item.findtext("guid"): item for item in root.find("channel").findall("item")}

    # ------------------------------------------------------------------ the checks

    def check_user(self) -> None:
        # The welcome episode is the one link with no execution.
        welcome_ids = [i for i, data in self.my_links().items() if data.get("execution") == ""]
        expect(len(welcome_ids) == 1, "no welcome episode")
        self.welcome_id = welcome_ids[0]
        expect(self.welcome_id in self.items(), "the welcome episode is not in the feed")

    def execution_command(self, verb: str, execution: str, *options: str):
        environment = self.settings.environment
        argv = [
            "gcloud", "workflows", "executions", verb, execution,
            f"--workflow=linkcast-episode-{environment}",
            f"--location={self.settings.region}",
            f"--project={self.settings.project}",
            *options,
        ]
        try:
            return self.gcloud(argv, timeout=CALL_TIMEOUT)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(argv, 124, "", "")

    def state(self, execution: str) -> str:
        result = self.execution_command("describe", execution, "--format=value(state)")
        if result.returncode != 0:
            if "NOT_FOUND" in (result.stderr or ""):
                return "NOT_FOUND"
            return "UNKNOWN"
        return result.stdout.strip()

    def check_run(self) -> None:
        print("sending the article and waiting for the episode (at most 10 minutes)", flush=True)
        response = self.send(self.tokens["sending"], {"url": ARTICLE_URL, "brief": ""})
        expect(response.status_code == 202, f"the entry answered {response.status_code}")
        self.execution = response.json()["execution"]
        deadline = clock() + RUN_TIME
        while True:
            sleep(RUN_WAIT)
            state = self.state(self.execution)
            if state not in RUNNING or clock() >= deadline:
                break
        mine = ((i, d) for i, d in self.my_links().items() if d.get("execution") == self.execution)
        self.link_id, link = next(mine, ("", {}))
        stage = link.get("stage") or "no step"
        expect(state != "UNKNOWN", "the state of the execution could not be read in 10 minutes")
        expect(state not in RUNNING, f"the time limit of 10 minutes passed at {stage}")
        error = link.get("error")
        if error:
            raise Failed(f"{error.get('step')}: {error.get('reason')}")
        expect(state == "SUCCEEDED", f"the execution ended {state} at {stage}")
        expect(link.get("status") == "processed", "the link is not processed")
        self.link = link

    def check_feed(self) -> None:
        items = self.items()
        expect(self.welcome_id in items and self.link_id in items, "an episode is missing in the feed")
        item = items[self.link_id]
        enclosure = item.find("enclosure")
        address = enclosure.get("url")
        whole = self.http.request("GET", address)
        expect(whole.status_code == 200, f"the MP3 answered {whole.status_code}")
        sizes = {int(enclosure.get("length")), int(whole.headers.get("Content-Length")), len(whole.content)}
        expect(len(sizes) == 1, "the sizes of the MP3 differ")
        first, last = RANGE
        part = self.http.request("GET", address, headers={"Range": f"bytes={first}-{last}"})
        expect(
            part.status_code == 206 and part.content == whole.content[first : last + 1],
            "the byte range of the MP3 is wrong",
        )
        self.audio = whole.content
        self.seconds = mp3_seconds(self.audio)
        transcript = item.find(PODCAST_TRANSCRIPT)
        self.transcript_address = None if transcript is None else transcript.get("url")

    def check_duration(self) -> str:
        metadata = self.link.get("metadata") or {}
        recorded = int(metadata["duration"])
        expect(abs(self.seconds - recorded) <= 2, "the measured and the recorded duration differ")
        words = round(int(metadata["rewrite_words"]) / recorded * 60)
        lowest, highest = WORDS_PER_MINUTE
        expect(lowest <= words <= highest, f"{words} words per minute, outside {lowest} to {highest}")
        return f"{words} words per minute"

    def check_transcript(self) -> None:
        expect(self.transcript_address, "no transcript in the feed")
        response = self.http.request("GET", self.transcript_address)
        expect(response.status_code == 200, f"the transcript answered {response.status_code}")
        kind = response.headers.get("Content-Type") or ""
        text = response.content.decode("utf-8", errors="replace")
        expect(kind.startswith("text/vtt") and text.startswith("WEBVTT"), "the transcript is not WebVTT")
        times = []
        for cue in CUE.findall(text):
            for hours, minutes, seconds, ms in (cue[:4], cue[4:]):
                times.append(int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(ms) / 1000)
        expect(times and times == sorted(times), "the times of the transcript are not in order")
        # No cue covers the final pause (#304).
        expect(abs(times[-1] + episode.FINAL_PAUSE - self.seconds) <= 0.5, "the transcript does not end with the audio")
        self.said = transcript_words(text)

    def check_voice(self) -> str:
        session = self.clients.recognition()
        found, good = [], True
        # The end is compared backwards, from the last word.
        for name, piece, step in zip(("start", "end"), pieces(self.audio), (1, -1)):
            heard = words(self.recognize(session, piece))
            if len(heard) < MIN_WORDS:
                found.append(f"{name} {len(heard)} words heard")
                good = False
                continue
            share = match(heard[::step], self.said[::step])
            found.append(f"{name} {share}%")
            good = good and share >= MIN_MATCH
        line = ", ".join(found)
        expect(good, line)
        return line

    def recognize(self, session, audio: bytes) -> str:
        """What Speech-to-Text hears in ``audio``; one second try when it is busy or does not answer."""
        url = SPEECH_URL.format(project=self.settings.project)
        body = {
            "config": {"autoDecodingConfig": {}, "model": "chirp_3", "languageCodes": ["it-IT"]},
            "content": base64.b64encode(audio).decode("ascii"),
        }
        for last in (False, True):
            try:
                response = session.post(url, json=body, timeout=SPEECH_TIMEOUT)
            except (requests.ConnectionError, requests.Timeout):
                if last:
                    raise
            else:
                status = response.status_code
                if status == 200:
                    break
                expect(not last and (status == 429 or status >= 500), f"Speech-to-Text answered {status}")
            sleep(RETRY_WAIT)
        results = response.json().get("results") or []
        return " ".join(r["alternatives"][0].get("transcript", "") for r in results if r.get("alternatives"))

    def another_episode(self) -> str | None:
        """The name of an episode of another user; only the field ``environment`` of its link is read."""
        environment = self.settings.environment
        prefix = f"{environment}/"
        mine = set(self.my_links())
        for blob in self.clients.storage.list_blobs(self.settings.feed_bucket, prefix=prefix):
            name, _, extension = blob.name[len(prefix) :].partition(".")
            if extension != "mp3" or name in mine or not LINK_ID.fullmatch(name):
                continue
            snapshot = self.database.collection("links").document(name).get(field_paths=["environment"])
            if snapshot.exists and snapshot.to_dict().get("environment") == environment:
                return name
        return None

    def check_access(self) -> None:
        feed, sending, wrong = self.tokens["feed"], self.tokens["sending"], users.new_token()
        for token, what in ((wrong, "a wrong token"), (sending, "the sending token")):
            status = self.http.request("GET", self.feed_address(token)).status_code
            expect(status == 404, f"the feed answered {status} to {what}")
        for token, what in ((wrong, "a wrong token"), (feed, "the feed token")):
            status = self.send(token).status_code
            expect(status == 401, f"the entry answered {status} to {what}")
        name = self.another_episode()
        if name is None:
            raise NotChecked(
                f"no episode of another user in {self.settings.environment}; the other refusals passed"
            )
        for extension in ("mp3", "vtt"):
            address = f"{self.settings.feed_url}/feed/{feed}/episodes/{name}.{extension}"
            status = self.http.request("GET", address).status_code
            expect(status == 404, f"the feed answered {status} for a {extension} file of another user")

    # ------------------------------------------------------------------ the removal

    def marked_entry(self):
        """The entry of the test user as it is now; None when there is none."""
        snapshot = self.user_reference().get()
        if not snapshot.exists:
            return None
        expect(snapshot.to_dict().get("test_user") is True, "the user has no mark test_user")
        return snapshot

    def stop_execution(self, execution: str) -> None:
        """Stop a run in progress and wait for its end, or the workflow would write its link again."""
        if self.state(execution) not in RUNNING:
            return
        self.execution_command("cancel", execution, "--quiet")
        deadline = clock() + STOP_TIME
        while True:
            sleep(STOP_WAIT)
            if self.state(execution) not in RUNNING:
                return
            if clock() >= deadline:
                raise Failed("an execution did not stop: nothing deleted")

    def remove(self) -> None:
        """Delete what the test user produced and, last, the user; only with the mark."""
        if self.marked_entry() is None:
            return
        executions = {self.execution} | {d.get("execution") for d in self.my_links().values()}
        for execution in sorted(e for e in executions if e):
            self.stop_execution(execution)
        for link_id in self.my_links():
            snapshot = self.links.get(link_id, self.settings.address)
            if snapshot is not None:
                self.links.delete(snapshot)
        environment = self.settings.environment
        user_id = users.user_id(environment, self.settings.address)
        removal.delete_counters(self.clients, environment, user_id)
        removal.delete_texts(self.clients, environment, user_id)
        entry = self.marked_entry()
        if entry is not None:
            entry.reference.delete(option=self.database.write_option(last_update_time=entry.update_time))

    def check_removal(self) -> None:
        self.remove()
        environment = self.settings.environment
        if self.tokens:
            expect(self.get_feed().status_code == 404, "the feed still accepts the token")
            expect(self.send(self.tokens["sending"]).status_code == 401, "the entry still accepts the token")
        expect(not self.user_reference().get().exists, "the user is still there")
        expect(not removal.find(self.clients, environment, self.settings.address), "a link is left")
        prefix = f"{users.user_id(environment, self.settings.address)}-"
        for name in removal.COUNTERS:
            left = [r for r in self.database.collection(name).list_documents() if r.id.startswith(prefix)]
            expect(not left, "a counter is left")
        texts = sections.reference(self.database, users.user_id(environment, self.settings.address))
        expect(not texts.get().exists, "the texts of the sections are left")
        for link_id in self.seen:
            feed = self.clients.storage.bucket(self.settings.feed_bucket)
            for extension in ("mp3", "vtt"):
                expect(feed.get_blob(f"{environment}/{link_id}.{extension}") is None, "a file is left")
            for folder in FOLDERS:
                left = self.clients.storage.list_blobs(
                    self.settings.pipeline_bucket, prefix=f"{environment}/{folder}/{link_id}."
                )
                expect(not list(left), "a file is left")

    # ------------------------------------------------------------------ the logs

    def check_logs(self, started) -> None:
        print(f"waiting {LOG_WAIT} seconds, then reading the logs", flush=True)
        sleep(LOG_WAIT)
        environment = self.settings.environment
        names = " OR ".join(f'"{name}"' for name in services(environment))
        query = (
            f'resource.type="cloud_run_revision" AND resource.labels.service_name=({names}) '
            f'AND timestamp>="{started:%Y-%m-%dT%H:%M:%SZ}" '
            'AND (severity>=ERROR OR textPayload=~"^(ERROR|Traceback)" OR textPayload:"[ERROR]")'
        )
        result = self.gcloud([
            "gcloud", "logging", "read", query,
            f"--project={self.settings.project}", "--format=json", "--limit=1000",
        ])
        try:
            entries = json.loads(result.stdout) if result.returncode == 0 else None
        except ValueError:
            entries = None
        if entries is None:
            raise NotChecked("the logs could not be read")
        ours, others, steps = Counter(), Counter(), Counter()
        for entry in entries:
            service = entry["resource"]["labels"]["service_name"]
            request = entry.get("httpRequest") or {}
            step = service.startswith("linkcast-step-")
            # The workflow retries a 503 of a step: if the retries fail, Run fails.
            if not is_error(entry) or (step and request.get("status") == 503):
                continue
            found = steps if step else ours if request.get("userAgent") == USER_AGENT else others
            found[service] += 1
        # A step request is the workflow's: it is ours unless a link of another user moved.
        if steps:
            (others if self.others_ran(started) else ours).update(steps)
        expect(not ours, counts(ours))
        if others:
            raise NotChecked(f"may be of other requests: {counts(others)}")

    def others_ran(self, started) -> bool:
        """Whether a link of another user of the environment was updated since the start."""
        since = started.replace(microsecond=0)  # as in the query of the logs
        query = self.database.collection("links").where(
            filter=self.clients.field_filter("updated", ">=", since)
        )
        return any(
            link.id not in self.seen and link.to_dict().get("environment") == self.settings.environment
            for link in query.select(["environment", "updated"]).stream()
        )
