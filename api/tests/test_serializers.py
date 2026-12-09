from django.test import SimpleTestCase

from api.serializers import (
    NO_FINISHED_RESULT_CODE,
    NO_FINISHED_RESULT_DETAIL,
    NoFinishedResultSerializer,
)


class NoFinishedResultSerializerTests(SimpleTestCase):
    def test_body_is_the_detail_and_the_code_and_nothing_else(self) -> None:
        self.assertEqual(
            NoFinishedResultSerializer.body(),
            {"detail": NO_FINISHED_RESULT_DETAIL, "code": NO_FINISHED_RESULT_CODE},
        )

    def test_body_is_a_plain_dict_so_it_can_be_an_exceptions_detail(self) -> None:
        # DRF turns a dict detail into the whole response body; anything else is wrapped.
        self.assertIs(type(NoFinishedResultSerializer.body()), dict)
