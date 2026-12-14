"""
uac2 - control the ZOOM UAC-2's internal mixer (the protocol UAC-2 MixEfx uses).

    import uac2
    with uac2.Device() as dev:                       # blocking, for scripts
        state = dev.dump()
        p = uac2.BY_NAME["mix.loopback"]
        dev.send(uac2.msg_param(*p.key, p.encode("on")))

For GUIs and servers use uac2.Link (callback-driven), or uac2.SimLink for a simulated device.
Constants and the parameter table come from uac2.spec, which is generated from spec/uac2.json.
"""
from .protocol import *  # noqa: F401,F403
from .link import Device, Link, SimLink, list_ports, pick_port  # noqa: F401

__version__ = "0.1.0"
