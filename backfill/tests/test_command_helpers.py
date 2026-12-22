from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase
from parameterized import parameterized

from accounts.tests.factories import ServiceAccountFactory
from backfill.management.command_helpers import document_label, get_service_account


class GetServiceAccountTests(TestCase):
    def test_it_returns_the_account_with_its_organization_loaded(self) -> None:
        account = ServiceAccountFactory()

        found = get_service_account(account.pk)

        self.assertEqual(found, account)
        with self.assertNumQueries(0):
            found.organization.name  # noqa: B018

    def test_an_id_with_no_account_is_refused_with_exit_code_1(self) -> None:
        with self.assertRaises(CommandError) as raised:
            get_service_account(999_999)

        self.assertEqual(str(raised.exception), "No service account with id 999999.")
        self.assertEqual(raised.exception.returncode, 1)


class DocumentLabelTests(SimpleTestCase):
    @parameterized.expand([(0, "0 documents"), (1, "1 document"), (2, "2 documents")])
    def test_it_counts_documents(self, count: int, expected: str) -> None:
        self.assertEqual(document_label(count), expected)
