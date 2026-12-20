"""Durable job runner. Extraction is injected; this module makes no network calls."""
import asyncio
import logging

log = logging.getLogger(__name__)


async def process_one(store, extractor, timeout=45.0):
    """No default provider: only an explicitly configured extractor may run jobs."""
    event = await asyncio.to_thread(store.claim)
    if event is None:
        return False
    try:
        existing = await asyncio.to_thread(store.preferences,event["user_id"],("active",))
        output = await asyncio.wait_for(extractor(event,existing),timeout=timeout)
        await asyncio.to_thread(store.finish,event,output)
    except asyncio.CancelledError:
        await asyncio.to_thread(store.fail,event,"worker_stopped")
        raise
    except Exception as exc:
        code = "extraction_timeout" if isinstance(exc,(TimeoutError,asyncio.TimeoutError)) else "invalid_output" if isinstance(exc,ValueError) else "provider_unavailable"
        await asyncio.to_thread(store.fail,event,code)
        log.warning("Memory extraction deferred: event=%s code=%s",event["id"],code)
    return True


_task = None


def start_memory_worker():
    global _task
    if _task and not _task.done():
        return
    async def run():
        from .memory_write_store import get_memory_write_store
        from .memory_extraction import extract_memory
        while True:
            try:
                store = await asyncio.to_thread(get_memory_write_store)
                if not await process_one(store, extract_memory):
                    await asyncio.sleep(1)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.warning("Memory worker temporarily unavailable")
                await asyncio.sleep(2)
    _task = asyncio.create_task(run())


async def stop_memory_worker():
    global _task
    if _task:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        _task = None
