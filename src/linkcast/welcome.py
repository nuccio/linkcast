"""The welcome episode (#267): a new user starts with one episode.

The template is in the feed bucket under ``welcome/``, one per project: the
title and the body (``welcome.txt``), the MP3, with its title and duration as
metadata, and the transcript. ``linkcast-ctl welcome publish`` writes it.
``create_user``, the one way a user is created, copies it into the folder of the
environment and creates the user and the link of that episode in one write. It
never logs a text, an address or a token.
"""

import secrets

from linkcast.pipeline.entry import users

PREFIX = "welcome/"
TEXT = PREFIX + "welcome.txt"
MP3 = PREFIX + "welcome.mp3"
VTT = PREFIX + "welcome.vtt"
VTT_TYPE = "text/vtt; charset=utf-8"


class NoTemplate(Exception):
    """The template is missing or not whole: ``linkcast-ctl welcome publish`` writes it."""


def template(bucket):
    """The MP3 and the transcript of the template, as blobs; ``NoTemplate`` when they are not there."""
    mp3, vtt = bucket.get_blob(MP3), bucket.get_blob(VTT)
    metadata = (mp3.metadata or {}) if mp3 is not None else {}
    if vtt is None or not metadata.get("title") or not metadata.get("duration"):
        raise NoTemplate("the welcome template is missing")
    return mp3, vtt


def _copy(bucket, source, name: str, content_type: str, metadata: dict | None = None) -> None:
    """Copy inside Cloud Storage, with the content type and the metadata given here alone."""
    blob = bucket.blob(name)
    blob.content_type = content_type
    if metadata is not None:
        blob.metadata = metadata
    token, _, _ = blob.rewrite(source)
    while token is not None:
        token, _, _ = blob.rewrite(source, token=token)


def create_user(
    database, bucket, environment: str, address: str, hashes: dict, page_url: str, now, test_user: bool = False
) -> None:
    """Create the user of this (normalized) address with their welcome episode.

    ``hashes`` holds the hashed tokens by field name, ``page_url`` the address of
    the web page, empty when there is none, ``now`` a UTC time. Raises
    ``Conflict`` when the user exists and ``NoTemplate`` when there is no
    template. The files are copied first, then user and link are created in one
    write: after a failure the call runs again, and a copy left behind is in no
    feed. No daily counter changes and no workflow starts. ``test_user`` adds the
    mark of the user of ``linkcast-ctl verify`` (#278) in the same write.
    """
    from google.api_core.exceptions import Conflict

    mp3, vtt = template(bucket)
    user = users.reference(database, environment, address)
    if user.get(**users.call_options()).exists:
        raise Conflict("the user exists")
    link_id = f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    title, duration = mp3.metadata["title"], mp3.metadata["duration"]
    metadata = {"title": title, **({"url": page_url} if page_url else {})}
    _copy(bucket, vtt, f"{environment}/{link_id}.vtt", VTT_TYPE)
    _copy(bucket, mp3, f"{environment}/{link_id}.mp3", "audio/mpeg", metadata)
    # The fields of a processed link of the workflow; no step ran, so no output.
    link = {
        "url": page_url,
        "brief": "",
        "user": address,
        "environment": environment,
        "execution": "",
        "status": "processed",
        "stage": "feed",
        "outputs": {},
        "metadata": {"title": title, "duration": duration},
        "created": now,
        "updated": now,
    }
    batch = database.batch()
    mark = {"test_user": True} if test_user else {}
    batch.create(user, {**users.entry(environment, address, hashes, now), **mark})
    batch.create(database.collection("links").document(link_id), link)
    batch.commit()


def parse(text: str) -> tuple[str, str] | None:
    """The title (the first line) and the body of a template file, or None."""
    lines = text.removeprefix("\ufeff").replace("\r\n", "\n").split("\n")
    title, body = lines[0].strip(), "\n".join(lines[1:]).strip()
    return (title, body) if title and body else None


def publish(bucket, speech, voice: str, title: str, body: str) -> int:
    """Write the template, with the voice and the rules of the other episodes; return its seconds.

    The MP3 is written last. A failure of the speech API is a ``StepError``.
    """
    from linkcast.pipeline.audio import synthesize
    from linkcast.pipeline.captions import mp3_seconds, webvtt
    from linkcast.pipeline.episode import assemble, timeline
    from linkcast.pipeline.spoken import body_speech, opening_speech

    # The shape of a rewrite output: the request line, the title, the brief, the body.
    rewrite = f"\n{title}\n\n{body}\n"
    (heading, _), spoken = opening_speech(rewrite), body_speech(rewrite)
    intro, article = synthesize(speech, voice, heading), synthesize(speech, voice, spoken)
    # The structure of every episode (#304), with no brief.
    audio = assemble(intro, b"", article)
    transcript = webvtt(timeline(audio, heading, "", spoken, article) or [])
    seconds = round(mp3_seconds(audio))
    if transcript is None or not seconds:
        raise NoTemplate("the duration of the audio could not be read")
    bucket.blob(TEXT).upload_from_string(f"{title}\n{body.strip()}\n", content_type="text/plain; charset=utf-8")
    bucket.blob(VTT).upload_from_string(transcript.encode("utf-8"), content_type=VTT_TYPE)
    mp3 = bucket.blob(MP3)
    mp3.metadata = {"title": title, "duration": str(seconds)}
    mp3.upload_from_string(audio, content_type="audio/mpeg")
    return seconds
