"""Provision and verify before the dashboard takes ownership of a gateway."""

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from typing import Any

from tekmar_tn4 import (
    BridgeClient,
    FirmwareImageUnavailableError,
    GatewayEndpoint,
    PeerFirmwareError,
    StockFirmwareError,
    TekmarError,
    TekmarTn4Client,
    install_firmware,
    open_gateway,
)


@asynccontextmanager
async def identified(endpoint: GatewayEndpoint) -> AsyncIterator[BridgeClient]:
    async with endpoint.connect() as wire:
        bridge = BridgeClient(wire)
        await bridge.identify()
        yield bridge


async def stock_at_factory_speed(endpoint: GatewayEndpoint) -> GatewayEndpoint | None:
    if endpoint.port is not None or endpoint.baudrate == 9600:
        return None  # A transparent TCP bridge controls its own physical baud rate.
    factory = GatewayEndpoint.serial(endpoint.address, baudrate=9600)
    try:
        async with identified(factory):
            pass
    except StockFirmwareError:
        return factory
    except (OSError, TimeoutError, TekmarError):
        pass
    return None


async def finish_programming[T](
    endpoint: GatewayEndpoint, operation: Coroutine[Any, Any, T]
) -> T:
    """Keep the UART until the installer finishes, even if its caller leaves."""
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # A follower only listens. A programmer must finish before capture
        # can reopen the link. The installer bounds each ROM exchange.
        if endpoint.waiting_for_update:
            task.cancel()
        cleanup = asyncio.gather(task, return_exceptions=True)
        while not cleanup.done():
            with suppress(asyncio.CancelledError):
                await asyncio.shield(cleanup)
        raise


@asynccontextmanager
async def managed_gateway(
    endpoint: GatewayEndpoint, allow_stock: bool, notify: Callable[[str, str], None]
) -> AsyncIterator[BridgeClient | TekmarTn4Client]:
    if endpoint.waiting_for_update:
        notify("waiting", "Waiting for another client's firmware update")
    else:
        notify("checking", "Checking gateway firmware")
    image = True
    peer = False
    stock_endpoint = endpoint
    async with AsyncExitStack() as stack:
        try:
            try:
                updated = await finish_programming(endpoint, install_firmware(endpoint))
            except PeerFirmwareError:
                peer = True
                updated = False
            except FirmwareImageUnavailableError:
                image = False
                updated = False
            app: BridgeClient | TekmarTn4Client = await stack.enter_async_context(
                identified(endpoint)
            )
        except StockFirmwareError:
            stock = True
        except TimeoutError:
            factory = await stock_at_factory_speed(endpoint)
            if factory is None:
                raise
            stock_endpoint, stock = factory, True
        else:
            stock = False
            if peer:
                notify("peer", "Another client installed a different firmware build")
            elif not image:
                notify("missing_image", "No bundled firmware image installed")
            elif updated:
                notify("current", "Gateway firmware updated and verified")
            else:
                notify("current", "Gateway firmware matches the bundled image")
        if stock:
            notify(
                "manual" if image else "stock_missing_image", "Stock firmware detected"
            )
            if not allow_stock:
                raise StockFirmwareError("Waiting for the 482 to enter update mode")
            app = await stack.enter_async_context(
                open_gateway(stock_endpoint, vendor=True)
            )
        yield app
