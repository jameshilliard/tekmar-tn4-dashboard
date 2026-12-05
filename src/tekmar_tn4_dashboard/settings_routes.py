"""Operator UI endpoints; no device I/O when opening a dialog or previewing."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException
from tekmar_tn4 import TekmarError

from .settings_service import (
    ApplyRequest,
    ChangeRequest,
    ChangeResult,
    DeviceSettings,
    Review,
    Route,
    SettingConflict,
    SettingsService,
)


@contextmanager
def _http_errors() -> Iterator[None]:
    try:
        yield
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc
    except TimeoutError as exc:
        raise HTTPException(
            504,
            "Device change not verified before timeout; read the current setting. No automatic retry.",
        ) from exc
    except (SettingConflict, OSError, TekmarError, RuntimeError) as exc:
        raise HTTPException(409, str(exc) or type(exc).__name__) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def settings_routes(
    service: SettingsService, operator: Callable[..., None]
) -> APIRouter:
    router = APIRouter()
    guarded = [Depends(operator)]

    @router.get("/api/peers/{key}/settings")
    async def settings(key: Route) -> DeviceSettings:
        with _http_errors():
            return service.list(key)

    @router.post("/api/settings/preview", dependencies=guarded)
    async def preview(change: ChangeRequest) -> Review:
        with _http_errors():
            return service.preview(change)

    @router.post("/api/settings/apply", dependencies=guarded)
    async def apply(request: ApplyRequest) -> ChangeResult:
        with _http_errors():
            return await service.apply(request)

    return router
