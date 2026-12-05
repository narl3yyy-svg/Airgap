"""Contacts over a serial radio (or a serial cable).

- :mod:`.route`: which way each contact is reached, radio or network (the
  one place that decides), and telling contacts our serial setting;
- :mod:`.device`: opening and closing the serial device, and its status;
- :mod:`.beacons`: finding contacts in radio range and dialing them;
- :mod:`.calls`: calls over a slow line (what it carries, compact voice).

The link protocol on the line itself is :mod:`airgap.transports.serial_link`.
"""

from airgap.core.radio.beacons import BeaconMixin
from airgap.core.radio.calls import RadioCallsMixin
from airgap.core.radio.device import DeviceMixin
from airgap.core.radio.route import RouteMixin


class RadioMixin(RouteMixin, DeviceMixin, BeaconMixin):
    """Everything about the radio, for :class:`MessagingBackend`."""


__all__ = ["RadioCallsMixin", "RadioMixin"]
