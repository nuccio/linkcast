"""The text of an episode as it is spoken: one definition for the speech steps and the transcript.

The output of the rewrite step has the request line, the Italian title, the
brief on one line (may be empty) and the body, one paragraph per line (#191).
The ``mp3`` step speaks the title and the brief, one request each, and the
``audio`` step the body; ``episode.py`` says how they are joined. The ``feed``
step publishes the same pieces as the transcript of the episode (#182), so
they are defined here and nowhere else.
"""

def read_rewrite(ctx) -> str | None:
    """The output of the rewrite step for the link, or None when it does not exist."""
    return ctx.read_text(f"{ctx.environment}/rewrite/{ctx.link_id}.txt", "rewrite output")


def parts(rewrite: str) -> tuple[str, str, str]:
    """The title, the brief and the body of the rewrite output; each may be empty."""
    lines = rewrite.split("\n", 3) + ["", "", ""]
    return lines[1].strip(), lines[2].strip(), lines[3]


def brief(rewrite: str) -> str:
    return parts(rewrite)[1]


def opening_speech(rewrite: str) -> tuple[str, str]:
    """What the mp3 step speaks: the title as a sentence of its own, and the brief; each may be empty."""
    title, intro, _ = parts(rewrite)
    if title and title[-1] not in ".!?":
        title += "."
    return title, intro


def body_speech(rewrite: str) -> str:
    """What the audio step speaks from the rewrite output: the body."""
    return parts(rewrite)[2]
