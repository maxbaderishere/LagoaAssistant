from collections.abc import Iterator

from app.core.exceptions import AppError


def test_every_error_has_a_code_of_its_own() -> None:
    def family(error: type[AppError]) -> Iterator[type[AppError]]:
        yield error
        for child in error.__subclasses__():
            yield from family(child)

    codes = [error.code for error in family(AppError)]

    assert len(set(codes)) == len(codes)
