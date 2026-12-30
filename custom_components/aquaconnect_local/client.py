"""Local HTTP client for the Hayward AquaConnect (AQ-CO-HOMENET). No Home Assistant imports."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
import html
import re

import aiohttp

MENU, RIGHT, MINUS, PLUS = "02", "01", "05", "06"
_HEATER_PAGE = re.compile(r"(Pool|Spa) (Heater\s?\d?)", re.I)

LED_STATES = {"3": None, "4": "off", "5": "on", "6": "blink"}

_KEY_CELL = re.compile(
    r"""<td[^>]*\bid="Key_(\d\d)"[^>]*WebsProcessKey\("(\w\w)"\)[^>]*>(.*?)</td>""",
    re.I | re.S,
)
_STATUS = re.compile(r"<body[^>]*>(.*?)xxx(.*?)xxx\s*([3-6CDEFSTUVcdef]{12})\s*xxx", re.I | re.S)

_SELECTED = re.compile(r'<span class="WBON">(.*?)</span>', re.I | re.S)


class AquaConnectError(Exception):
    """The device could not be reached, or did not do what was asked."""


class MenuInterrupted(AquaConnectError):
    """Menu reading stopped to let a command through."""


@dataclass(frozen=True)
class Key:
    """One labelled indicator on the panel, and the button that drives it."""

    index: int
    code: str
    name: str
    shared: bool  # several indicators cycle through one button (Pool/Spa/Spillover)

    @property
    def is_heater(self) -> bool:
        return not self.shared and re.fullmatch(r"heater\s?\d?", self.name, re.I) is not None


@dataclass(frozen=True)
class Status:
    line1: str
    line2: str
    leds: tuple[str | None, ...]
    check_system: bool
    marked: str = ""  # line 2 with the highlighted field in []; RIGHT may move only that

    @property
    def page(self) -> tuple[str, str, str]:
        return self.line1, self.line2, self.marked


@dataclass(frozen=True)
class Setpoint:
    """A heater page in the Settings menu, for example 'Pool Heater1 / 86°F'."""

    page: str
    body: str  # Pool or Spa
    heater: str  # name of the heater's own button
    value: int | None  # None = Off
    unit: str | None


def heater_enabled(status: Status, key: Key) -> bool | None:
    """Whether a heater may run. None if this page does not tell.

    A heater's light only means "calling for heat": it goes out at the set temperature. The
    display tells the difference: "Heater1 / Manual Off", or "Heater1 / Auto Control".
    """
    if status.leds[key.index] in ("on", "blink"):
        return True
    if status.line1.lower() == key.name.lower() and status.line2:
        return status.line2.lower() != "manual off"
    return None


def parse_setpoint(status: Status) -> Setpoint | None:
    if not (page := _HEATER_PAGE.fullmatch(status.line1)):
        return None
    if status.line2.lower() == "off":
        value, unit = None, None
    elif match := re.fullmatch(r"(\d+)\s*(°[FC])", status.line2, re.I):
        value, unit = int(match[1]), match[2].upper()
    else:
        return None
    return Setpoint(status.line1, page[1].title(), page[2].title(), value, unit)


def _text(raw: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", raw)).split())


def parse_keys(page: str) -> list[Key]:
    """Read the panel layout from the device's own web page."""
    cells = [(int(i), code.upper(), _text(name)) for i, code, name in _KEY_CELL.findall(page)]
    cells = [c for c in cells if c[2] and c[1] not in ("00", "XX")]
    codes = [c[1] for c in cells]
    return [Key(i, code, name.title(), codes.count(code) > 1) for i, code, name in cells]


def parse_status(page: str) -> Status:
    """Decode display text and LEDs. Each LED character carries two states, one per nibble."""
    if not (match := _STATUS.search(page)):
        raise AquaConnectError("Unexpected status response")
    line1, line2, raw = match.groups()
    nibbles = "".join(f"{ord(char):02x}" for char in raw)
    # The final nibble is a control flag, not an LED: 5/6 = Check System lit.
    # ponytail: 4/6 also ask the browser to reload the layout; we only read it at setup.
    return Status(
        _text(line1),
        _text(line2),
        tuple(LED_STATES.get(n) for n in nibbles[:-1]),
        nibbles[-1] in "56",
        _text(_SELECTED.sub(r"[\1]", line2)),
    )


class AquaConnectClient:
    def __init__(self, session: aiohttp.ClientSession, host: str) -> None:
        self._session = session
        self.url = f"http://{host}"
        self._lock = asyncio.Lock()
        self._commands_waiting = 0
        self._stranded = False  # we failed to leave the menus last time

    @asynccontextmanager
    async def _command(self) -> AsyncIterator[None]:
        """Hold the lock for something a person asked for; read_menu() makes way for it."""
        self._commands_waiting += 1
        try:
            await self._lock.acquire()
        finally:
            self._commands_waiting -= 1
        try:
            yield
        finally:
            self._lock.release()

    async def _request(self, method: str, path: str, body: str | None = None) -> str:
        try:
            async with self._session.request(
                method,
                f"{self.url}/{path}",
                data=body,
                headers={
                    "Connection": "close",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                resp.raise_for_status()
                return await resp.text(encoding="latin-1")
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise AquaConnectError(f"No usable answer from {self.url}: {err!r}") from err

    async def _status(self) -> Status:
        body = "Update Local Server&"
        try:
            return parse_status(await self._request("POST", "WNewSt.htm", body))
        except AquaConnectError:  # one retry: reads are harmless, and the box is slow
            return parse_status(await self._request("POST", "WNewSt.htm", body))

    async def keys(self) -> list[Key]:
        async with self._lock:
            return parse_keys(await self._request("GET", ""))

    async def status(self) -> Status:
        async with self._lock:
            return await self._status()

    async def _press(self, code: str) -> None:
        # Never retried: buttons toggle, so a repeat could undo the first press.
        await self._request("POST", "WNewSt.htm", f"KeyId={code}&")

    async def press(self, key: Key) -> None:
        async with self._command():
            await self._press(key.code)

    async def _press_and_check(
        self, code: str, done, tries: int = 8, delay: float = 0.5
    ) -> Status | None:
        """Press once and wait for done(). None if the controller never showed it."""
        try:
            await self._press(code)
        except AquaConnectError:
            pass  # the press may still have landed; the LEDs decide
        for _ in range(tries):
            await asyncio.sleep(delay)
            status = await self._status()
            if done(status):
                return status
        return None

    async def set_state(self, key: Key, on: bool) -> Status:
        """Press only if needed, and wait for the controller to confirm."""

        def done(status: Status) -> bool:
            led = status.leds[key.index]
            return led is not None and (led != "off") == on

        async with self._command():
            status = await self._status()
            if status.leds[key.index] is None:
                raise AquaConnectError(f"{key.name}: current state unknown, button not pressed")
            if done(status):
                return status
            # The box drops about 1 press in 10. A press that lands shows within a second, so
            # after 4 s of readings without a change it is safe to press once more.
            for _ in range(2):
                if confirmed := await self._press_and_check(key.code, done):
                    return confirmed
            raise AquaConnectError(f"{key.name}: pressed twice, but the controller did not react")

    async def set_heater(self, key: Key, on: bool, believed: bool | None) -> Status:
        """Enable or disable a heater. believed is what the display last said, if anything."""

        def done(status: Status) -> bool:
            return heater_enabled(status, key) is on

        async with self._command():
            status = await self._status()
            now = heater_enabled(status, key)
            if (believed if now is None else now) is on:
                return status
            # Each press shows the new state at once, so a wrong belief corrects itself.
            for _ in range(4):
                if confirmed := await self._press_and_check(key.code, done):
                    return confirmed
            raise AquaConnectError(
                f"{key.name}: the controller did not confirm; check the heater at the panel"
            )

    async def set_mode(self, keys: list[Key], target: Key) -> Status:
        """Step the button shared by keys until target is lit."""

        def lit(status: Status) -> set[str]:
            return {k.name for k in keys if status.leds[k.index] in ("on", "blink")}

        async with self._command():
            status = await self._status()
            if not (start := lit(status)):
                raise AquaConnectError("Current mode unknown, button not pressed")
            for _ in keys:
                now = lit(status)
                if target.name in now:
                    return status
                for _attempt in range(2):
                    if moved := await self._press_and_check(
                        target.code, lambda s: lit(s) and lit(s) != now
                    ):
                        break
                else:
                    raise AquaConnectError("Mode button pressed twice, but nothing changed")
                status = moved
                if lit(status) == start:
                    break  # full circle
            raise AquaConnectError(f"The controller does not offer {target.name} from this button")

    async def restart_spa(self, keys: list[Key], spa: Key) -> Status:
        """Restart the spa countdown by leaving spa mode for about a second.

        The controller stops the pump for 35 s at the first press, and the valves are slow, so no
        water moves. Staying in the other mode would drain the spa: once out, keep trying to return.
        """

        def lit(status: Status) -> set[str]:
            return {k.name for k in keys if status.leds[k.index] in ("on", "blink")}

        def in_spa(status: Status) -> bool:
            return lit(status) == {spa.name}

        async with self._command():
            if not in_spa(await self._status()):
                raise AquaConnectError("Not in spa mode, button not pressed")
            try:
                left = await self._press_and_check(
                    spa.code, lambda s: lit(s) and not in_spa(s), tries=32, delay=0.25
                )
            except AquaConnectError:
                left = None  # no reading: we may or may not have left
            for _ in range(20):
                try:
                    # Always look before pressing: in spa mode, a press would leave it.
                    status = await self._status()
                    if not in_spa(status):
                        status = await self._press_and_check(spa.code, in_spa, tries=12, delay=0.25)
                except AquaConnectError:
                    await asyncio.sleep(1)
                    continue
                if status and left:
                    return status
                if status:
                    raise AquaConnectError("Still in spa mode, but the timer may not have restarted")
            raise AquaConnectError("COULD NOT RETURN TO SPA MODE: press POOL/SPA at the panel")

    # --- Settings menu. The caller holds the lock for the whole visit. ---

    async def _press_until(self, code: str, done, what: str) -> Status:
        """Press once and wait for the display to settle on a page that satisfies done()."""
        # The box silently drops some presses (3 of about 35 in testing). An effect normally shows
        # within a second, so after 4+ seconds without one it is safe to press once more:
        # these keys show their exact result, unlike the equipment toggles. MENU and RIGHT change
        # nothing, so they get more tries: a long menu often meets two lost presses in a row.
        for _attempt in range(5 if code in (MENU, RIGHT) else 2):
            await self._press(code)
            last = None
            for _ in range(12):
                await asyncio.sleep(0.3)
                status = await self._status()
                if done(status) and status.page == last:
                    return status
                last = status.page
        raise AquaConnectError(f"{what}: display shows '{status.line1} {status.line2}'")

    async def _menu(self, title: str) -> Status:
        """MENU steps through the top-level menus; stop at the one named."""
        status = await self._status()
        for _ in range(7):
            before = status.line1
            status = await self._press_until(
                MENU,
                lambda s: s.line2.startswith("Menu") and s.line1 != before,
                "MENU key had no effect",
            )
            if status.line1 == title:
                return status
        raise AquaConnectError(f"{title} menu not found")

    async def _next_page(self, status: Status) -> Status:
        return await self._press_until(
            RIGHT, lambda s: s.page != status.page, "RIGHT key had no effect"
        )

    async def _leave_menu(self) -> None:
        for _ in range(3):
            try:
                await self._menu("Default")
            except AquaConnectError:
                continue
            self._stranded = False
            return
        self._stranded = True

    async def read_menu(self, title: str) -> list[Status]:
        """Read every page of a menu. Uses only MENU and RIGHT, which change nothing."""
        async with self._lock:
            status = await self._status()
            idle = status.line1 == "Default"  # its title lingers after a menu visit
            busy = "[" in status.marked or status.line2.lower().startswith(("menu", "+ to"))
            if busy and not (idle or self._stranded):
                raise AquaConnectError("Someone is using the menus")
            pages: list[Status] = []
            try:
                status = await self._menu(title)
                for _ in range(60):
                    if self._commands_waiting:
                        raise MenuInterrupted(f"{title} menu: stopped for a command")
                    status = await self._next_page(status)
                    # Past the clock, Settings holds only installer pages (wireless pairing...).
                    if status.line2 == "Menu" or status.line1 == "Set Day and Time":
                        return pages
                    pages.append(status)
                raise AquaConnectError(f"{title} menu did not end")
            finally:
                await self._leave_menu()

    async def set_setpoint(self, page: str, target: int) -> Setpoint:
        """Step a setpoint to target, checking the page and the value around every press."""
        async with self._command():
            try:
                status = await self._menu("Settings")
                for _ in range(16):
                    status = await self._next_page(status)
                    if status.line1 == page:
                        break
                current = parse_setpoint(status)
                if status.line1 != page or current is None:
                    raise AquaConnectError(f"{page} not found in the Settings menu")
                if current.value == target:
                    return current
                up = current.value is None or current.value < target
                for _ in range(60):
                    before = current.value
                    status = await self._press_until(
                        PLUS if up else MINUS,
                        lambda s: s.line1 != page
                        or ((new := parse_setpoint(s)) is not None and new.value != before),
                        f"{page} did not change",
                    )
                    current = parse_setpoint(status)
                    if status.line1 != page or current is None:
                        raise AquaConnectError(f"Display left {page} while adjusting it")
                    if current.value == target:
                        return current
                    if current.value is None or (current.value > target) == up:
                        break  # wrapped, passed the target, or hit Off
                    if before is not None and (current.value > before) != up:
                        break
                raise AquaConnectError(f"{page} stopped at {status.line2}, wanted {target}")
            finally:
                await self._leave_menu()
