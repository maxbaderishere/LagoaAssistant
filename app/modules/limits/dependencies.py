"""FastAPI dependencies of the limits."""

from ipaddress import IPv6Address, ip_address, ip_network
from typing import Annotated

from fastapi import Depends, Request

from app.core.dependencies import DbDep
from app.modules.limits.service import LimitService


def get_limit_service(request: Request, session: DbDep) -> LimitService:
    """Return the limits for the request's session."""
    return LimitService(session, request.app.state.limit_settings)


LimitServiceDep = Annotated[LimitService, Depends(get_limit_service)]


def get_client_address(request: Request) -> str:
    """Return the address the sign-in limits count by.

    An IPv6 address is cut to its /64 network: one customer gets the whole
    network and could take a new address for every request.
    """
    host = request.client.host if request.client else "unknown"
    try:
        address = ip_address(host)
    except ValueError:
        # A proxy may pass on whatever the caller wrote; the key of a counter has a length limit
        return host[:64]
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ip_network((address.packed, 64), strict=False))
    return host


ClientAddressDep = Annotated[str, Depends(get_client_address)]
