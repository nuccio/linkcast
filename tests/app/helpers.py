"""Constants shared by the service tests."""

TOKEN = "t" * 40
AUDIO = bytes(range(256)) * 8  # 2048 bytes
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
COVER = PNG_SIGNATURE + b"cover-bytes"
