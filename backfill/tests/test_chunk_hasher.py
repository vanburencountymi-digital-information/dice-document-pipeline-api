import hashlib
import io

from django.test import SimpleTestCase

from backfill.chunk_hasher import ChunkHasher, hash_chunks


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


class HashChunksTests(SimpleTestCase):
    def test_it_hashes_every_chunk_and_writes_none_by_default(self) -> None:
        hasher = hash_chunks(iter([b"%PDF-", b"1.4"]))

        self.assertEqual(hasher.sha256, hashlib.sha256(b"%PDF-1.4").hexdigest())
        self.assertEqual(hasher.size, 8)

    def test_it_copies_each_chunk_to_the_file_given(self) -> None:
        target = io.BytesIO()

        hasher = hash_chunks(iter([b"%PDF-", b"1.4"]), copy_to=target)

        self.assertEqual(target.getvalue(), b"%PDF-1.4")
        self.assertEqual(hasher.size, 8)
