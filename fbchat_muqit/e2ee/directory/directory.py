"""Cache-aware offline integration seam for device-list retrieval."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable

from ..transport import JID, Node
from .cache import DeviceListCache
from .errors import DeviceListResponseError
from .model import ObservedDeviceList
from .parser import parse_device_list_result
from .request import build_device_list_requests

Fetch = Callable[[tuple[Node, ...]], Awaitable[object]]

class DeviceDirectory:
    def __init__(self, fetch: Fetch, *, cache: DeviceListCache | None = None) -> None:
        self._fetch = fetch
        self._cache = cache or DeviceListCache()

    async def discover(
        self, jids: Iterable[JID], *, iq_id: str, to: JID, refresh: bool = False
    ) -> tuple[ObservedDeviceList, ...]:
        values = tuple(jids)
        cached: dict[JID, ObservedDeviceList] = {}
        missing = values
        if not refresh:
            cached = {
                jid: result
                for jid in values
                if (result := self._cache.get(jid)) is not None
            }
            missing = tuple(jid for jid in values if jid not in cached)
            if not missing:
                return tuple(cached[jid] for jid in values)
        requests = build_device_list_requests(
            values if refresh else missing, iq_id=iq_id, to=to
        )
        response = await self._fetch(requests)
        if isinstance(response, Node):
            response_nodes = (response,)
        else:
            try:
                response_nodes = tuple(response)
            except TypeError as exc:
                raise DeviceListResponseError(
                    "fetch must return a Node or iterable of Nodes"
                ) from exc
        results: list[ObservedDeviceList] = []
        for node in response_nodes:
            results.extend(parse_device_list_result(node))
        for result in results:
            self._cache.put(result)
        observed = {result.owner_key: result for result in results}
        if refresh:
            return tuple(observed[jid] for jid in values if jid in observed)
        return tuple(
            observed[jid] if jid in observed else cached[jid]
            for jid in values
            if jid in observed or jid in cached
        )

    def get(self, owner: JID) -> ObservedDeviceList | None:
        return self._cache.get(owner)

    def clear(self, owner: JID | None = None) -> None:
        self._cache.clear(owner)
