from collections.abc import Generator

import pytest

from app.modules.auth.presentation.dependencies import code_sends, password_attempts


@pytest.fixture(autouse=True)
def _forget_password_attempts() -> Generator[None, None, None]:
    """The count lives in the process: one test's wrong passwords must not block the next one."""
    password_attempts.reset()
    code_sends.reset()
    yield
