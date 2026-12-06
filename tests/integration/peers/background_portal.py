"""A stand-in org.freedesktop.portal.Desktop Background portal for the tests: owns the
portal's name on the session bus it is started on, writes each RequestBackground call to
a file, and answers as told (grant / deny / silent / error).

Usage: background_portal.py MODE LOG_FILE
"""

import asyncio
import json
import sys

from dbus_next import DBusError, Message
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, method

NAME = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"


class Background(ServiceInterface):
    def __init__(self, bus, mode, log):
        super().__init__("org.freedesktop.portal.Background")
        self.bus, self.mode, self.log = bus, mode, log
        self.sender = None

    def note_sender(self, msg):
        if msg.member == "RequestBackground":
            self.sender = msg.sender

    @method()
    def RequestBackground(self, parent_window: "s", options: "a{sv}") -> "o":  # noqa: F722, F821 - D-Bus type signatures
        plain = {key: value.value for key, value in options.items()}
        with open(self.log, "w") as fh:
            json.dump({"parent_window": parent_window, "options": plain}, fh)
        if self.mode == "error":
            raise DBusError("org.freedesktop.portal.Error.NotAllowed", "not allowed here")
        sender = self.sender.lstrip(":").replace(".", "_")
        handle = f"{PATH}/request/{sender}/{plain['handle_token']}"
        if self.mode != "silent":
            code = 0 if self.mode == "grant" else 1
            asyncio.get_running_loop().call_later(0.05, self.respond, handle, code)
        return handle

    def respond(self, handle, code):
        self.bus.send(Message.new_signal(handle, "org.freedesktop.portal.Request", "Response",
                                         "ua{sv}", [code, {}]))


async def main(mode, log):
    bus = await MessageBus().connect()
    service = Background(bus, mode, log)
    bus.add_message_handler(service.note_sender)
    bus.export(PATH, service)
    await bus.request_name(NAME)
    print("ready", flush=True)
    await bus.wait_for_disconnect()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
