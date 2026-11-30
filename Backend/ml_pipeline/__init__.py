from __future__ import annotations

from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from .api.predict_service import get_price_prediction

__all__ = ["get_price_prediction"]


def __getattr__(name: str) -> Any:
    if name == "get_price_prediction":
        from .api.predict_service import get_price_prediction

        return get_price_prediction
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
