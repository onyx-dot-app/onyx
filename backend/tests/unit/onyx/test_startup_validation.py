"""Tests for startup validation in no-vector-DB mode.

Verifies that DISABLE_VECTOR_DB raises RuntimeError when combined with
incompatible settings (MULTI_TENANT).
"""

from unittest.mock import patch

import pytest


class TestValidateNoVectorDbSettings:
    @patch("onyx.main.DISABLE_VECTOR_DB", False)
    def test_no_error_when_vector_db_enabled(self) -> None:
        from onyx.main import validate_no_vector_db_settings

        validate_no_vector_db_settings()

    @patch("onyx.main.DISABLE_VECTOR_DB", True)
    @patch("onyx.main.MULTI_TENANT", False)
    def test_no_error_when_no_conflicts(self) -> None:
        from onyx.main import validate_no_vector_db_settings

        validate_no_vector_db_settings()

    @patch("onyx.main.DISABLE_VECTOR_DB", True)
    @patch("onyx.main.MULTI_TENANT", True)
    def test_raises_on_multi_tenant(self) -> None:
        from onyx.main import validate_no_vector_db_settings

        with pytest.raises(RuntimeError, match="MULTI_TENANT"):
            validate_no_vector_db_settings()


class TestValidatePlaygroundSettings:
    @pytest.mark.parametrize(
        ("playground", "cap", "refuses"),
        [
            (True, 0, True),
            (True, -1, True),
            (True, None, True),
            (True, 10, False),
            (False, 0, False),
        ],
    )
    def test_the_playground_needs_a_positive_cap(
        self, playground: bool, cap: int | None, refuses: bool
    ) -> None:
        from onyx.main import validate_playground_settings

        with (
            patch("onyx.main.IS_PLAYGROUND", playground),
            patch("onyx.main.PLAYGROUND_DAILY_SIGNUP_CAP", cap),
        ):
            if refuses:
                with pytest.raises(RuntimeError, match="PLAYGROUND_DAILY_SIGNUP_CAP"):
                    validate_playground_settings()
            else:
                validate_playground_settings()
