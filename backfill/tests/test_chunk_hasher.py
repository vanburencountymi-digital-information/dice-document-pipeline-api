import hashlib

from django.test import SimpleTestCase

from backfill.chunk_hasher import ChunkHasher


class ChunkHasherTests(SimpleTestCase):
    def test_it_hashes_and_counts_the_chunks_it_is_given(self) -> None:
        hasher = ChunkHasher()

        hasher.update(b"%PDF-1.4 ")
        hasher.update(b"hello")

        self.assertEqual(hasher.sha256, hashlib.sha256(b"%PDF-1.4 hello").hexdigest())
        self.assertEqual(hasher.size, len(b"%PDF-1.4 hello"))

    def test_nothing_fed_is_the_hash_of_nothing(self) -> None:
        hasher = ChunkHasher()

        self.assertEqual(hasher.sha256, hashlib.sha256(b"").hexdigest())
        self.assertEqual(hasher.size, 0)
