from django.conf import settings
from django.core.files.storage import default_storage
from django.test import TestCase

from accounts.tests.factories import ServiceAccountFactory
from backfill.adapters.pdf_storage_writer import PdfStorageWriterAdapter
from backfill.bundle.validator import BundleValidator
from backfill.bundle.zip_reader import ZipReader
from backfill.import_errors import ImportRefused
from backfill.tests.helpers import BundleBuilder, use_temporary_storage


class PdfStorageWriterAdapterTests(TestCase):
    @classmethod
    def setUpTestData(cls) -> None:
        cls.account = ServiceAccountFactory()

    def setUp(self) -> None:
        use_temporary_storage(self)
        self.builder = BundleBuilder(self.account, pipeline=settings.PIPELINE_VERSION)
        self.entry = self.builder.add_document(original=b"%PDF o", final=b"%PDF f")
        self.result = BundleValidator().validate(self.builder.build(), self.account).results[0]

    def store(self, adapter: PdfStorageWriterAdapter):  # noqa: ANN201
        with ZipReader(self.builder.build()) as archive:
            return adapter.store_document(archive, self.result, self.account.id)

    def test_it_stores_both_pdfs_and_remembers_only_the_final(self) -> None:
        adapter = PdfStorageWriterAdapter()

        paths = self.store(adapter)

        self.assertEqual(adapter.written_finals, [paths.final])
        self.assertTrue(default_storage.exists(paths.original))
        self.assertTrue(default_storage.exists(paths.final))

    def test_removing_deletes_the_finals_and_never_an_original(self) -> None:
        adapter = PdfStorageWriterAdapter()
        paths = self.store(adapter)

        adapter.remove_written_finals()

        self.assertFalse(default_storage.exists(paths.final))
        self.assertTrue(default_storage.exists(paths.original))

    def test_a_final_is_remembered_even_if_its_copy_fails(self) -> None:
        # The final's bytes change after the checks, so its copy is refused part-way.
        path = self.entry["files"]["final"]["path"]
        self.builder.members[path] = b"%PDF X"
        adapter = PdfStorageWriterAdapter()

        with self.assertRaises(ImportRefused):
            self.store(adapter)

        self.assertEqual(len(adapter.written_finals), 1)
        self.assertFalse(default_storage.exists(adapter.written_finals[0]))
