import io
import struct
import unittest
from email.message import Message
from types import SimpleNamespace

from transcriber.display_cover import fetch_cover, dimensions, MAX_COVER_BYTES
from transcriber.display_relay import DisplayError


class Response(io.BytesIO):
    status = 200

    def __init__(self, data, kind="image/png"):
        super().__init__(data)
        self.headers = Message()
        self.headers["Content-Type"] = kind
        self.headers["Content-Length"] = str(len(data))


class DisplayCoverTests(unittest.TestCase):
    def setUp(self):
        self.manifest = SimpleNamespace(identity=SimpleNamespace(item_id="book"))
        self.calls = []
        self.png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", 256, 384) + bytes(9)

    def source(self, response):
        def open_request(request, timeout):
            self.calls.append((request, timeout))
            return response
        return SimpleNamespace(config=SimpleNamespace(base_url="http://192.168.1.1"),
                               timeout=10, opener=SimpleNamespace(open=open_request))

    def test_only_granted_book_cover_and_bearer(self):
        self.assertEqual(fetch_cover(self.source(Response(self.png)), self.manifest, "secret"),
                         ("image/png", self.png))
        request, timeout = self.calls[0]
        self.assertEqual(request.full_url, "http://192.168.1.1/api/items/book/cover?width=256")
        self.assertEqual(request.get_header("Authorization"), "Bearer secret")
        self.assertEqual(timeout, 3)

    def test_invalid_and_oversized_artwork(self):
        oversized = self.png[:16] + struct.pack(">II", 1025, 100) + self.png[24:]
        for response in (Response(b"not image"), Response(self.png, "text/html"),
                         Response(oversized), Response(bytes(MAX_COVER_BYTES + 1))):
            with self.assertRaises(DisplayError):
                fetch_cover(self.source(response), self.manifest, "secret")
        with self.assertRaises(DisplayError):
            fetch_cover(self.source(Response(self.png)), self.manifest, "")

    def test_jpeg_header_dimensions(self):
        data = b"\xff\xd8\xff\xc0\x00\x08\x08\x01\x80\x01\x00\x03"
        self.assertEqual(dimensions(data, "image/jpeg"), (256, 384))
        with self.assertRaises(DisplayError):
            dimensions(b"\xff\xd8\xff\xc0\x00\xff", "image/jpeg")


if __name__ == "__main__":
    unittest.main()
