"""Fakes of the pipeline tests: a bucket with no network and no credentials."""

LINK_ID = "20261129-153012-k3f9qa"


class FakeBlob:
    def __init__(self, bucket, name):
        self.bucket, self.name = bucket, name

    def exists(self):
        return self.name in self.bucket.objects

    def download_as_bytes(self):
        data = self.bucket.objects[self.name]
        return data.encode("utf-8") if isinstance(data, str) else data

    def download_as_text(self):
        data = self.bucket.objects[self.name]
        return data.decode("utf-8") if isinstance(data, bytes) else data

    def upload_from_string(self, data, content_type=None):
        self.bucket.objects[self.name] = data


class FakeBucket:
    def __init__(self, objects=None):
        self.objects = dict(objects or {})

    def blob(self, name):
        return FakeBlob(self, name)


class FakeResponse:
    def __init__(self, status, body, content_type):
        self.status_code = status
        self.headers = {"content-type": content_type}
        self._body = body
        self.text = body.decode("utf-8", "replace")
        self.read_chunks = 0

    def iter_bytes(self, chunk_size=65536):
        for start in range(0, len(self._body), chunk_size):
            self.read_chunks += 1
            yield self._body[start : start + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeHttp:
    """Maps a URL to (status, body bytes, content type), or to "timeout"."""

    def __init__(self, pages):
        self.pages = dict(pages)
        self.requests = []

    def _response(self, url):
        import httpx

        self.requests.append(url)
        page = self.pages.get(url, (404, b"", "text/plain"))
        if page == "timeout":
            raise httpx.ConnectTimeout("x")
        return FakeResponse(*page)

    def get(self, url):
        return self._response(url)

    def stream(self, method, url):
        return self._response(url)


class FakeTranslation:
    def __init__(self, translated_text):
        self.translated_text = translated_text


class FakeTranslateResponse:
    def __init__(self, content):
        self.translations = [FakeTranslation("IT:" + content)]


class FakeTranslate:
    """Records every translate_text request; answers "IT:" plus the content."""

    def __init__(self, error=None):
        self.requests = []
        self.error = error

    def translate_text(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return FakeTranslateResponse(request["contents"][0])


class FakeTTSResponse:
    def __init__(self, audio_content):
        self.audio_content = audio_content


class FakeTTS:
    """Records every synthesize_speech call; answers b"MP3[" plus the text plus b"]"."""

    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def synthesize_speech(self, input, voice, audio_config):
        self.calls.append({"input": input, "voice": voice, "audio_config": audio_config})
        if self.error is not None:
            raise self.error
        text = input["text"] if isinstance(input, dict) else input.text
        return FakeTTSResponse(b"MP3[" + text.encode("utf-8") + b"]")
