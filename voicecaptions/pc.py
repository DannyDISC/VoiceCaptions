"""What this PC has: Windows, processor, graphics cards and their drivers.

The program uses it to choose the AI size and to say what is missing. Testers can send it with a
problem report, so it never has a person's name, a folder, a serial number or an address in it.
"""

from __future__ import annotations

import ctypes
import sys
import winreg
from dataclasses import dataclass
from pathlib import Path

from . import __version__

GB = 1024 ** 3
_CARDS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
_PROCESSOR = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
_AVX2 = 40   # PF_AVX2_INSTRUCTIONS_AVAILABLE


@dataclass(frozen=True)
class Card:
    name: str
    driver: str
    memory: int   # bytes of its own graphics memory; 0 when Windows does not say


def _values(key: str, names: tuple[str, ...]) -> list[object]:
    """Values from the Windows registry, None for each one that is not there."""
    values: list[object] = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as opened:
            for name in names:
                try:
                    values.append(winreg.QueryValueEx(opened, name)[0])
                except OSError:
                    values.append(None)
    except OSError:
        return [None] * len(names)
    return values


def _present() -> set[str] | None:
    """The registry numbers of the graphics cards that are in this PC now: Windows also remembers old ones."""
    manager, size = ctypes.WinDLL("cfgmgr32"), ctypes.c_ulong()
    group, only = _CARDS.rpartition("\\")[2], 0x100 | 0x200   # CM_GETIDLIST_FILTER_PRESENT and _CLASS
    if manager.CM_Get_Device_ID_List_SizeW(ctypes.byref(size), group, only):
        return None
    names = ctypes.create_unicode_buffer(size.value)
    if manager.CM_Get_Device_ID_ListW(group, names, size, only):
        return None
    drivers = [_values(rf"SYSTEM\CurrentControlSet\Enum\{name}", ("Driver",))[0] for name in names[:].split("\0") if name]
    return {str(driver).rpartition("\\")[2] for driver in drivers if driver}


def cards() -> list[Card]:
    """The graphics cards that Windows has a driver for, the one with the most memory first."""
    found = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _CARDS) as key:
            numbers = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
    except OSError:
        return []
    present = _present()
    for number in numbers:
        if present is not None and number not in present:
            continue
        name, driver, memory, device = _values(rf"{_CARDS}\{number}", (
            "DriverDesc", "DriverVersion", "HardwareInformation.qwMemorySize", "MatchingDeviceId"))
        # Only real cards: virtual screens, such as the one of Virtual Desktop, are not on the PCI bus.
        if number.isdigit() and name and str(device).upper().startswith("PCI\\"):
            found.append(Card(str(name), str(driver or "?"), memory if isinstance(memory, int) else 0))
    return sorted(dict.fromkeys(found), key=lambda card: -card.memory)


def memory_in_use() -> int:
    """How many bytes of graphics memory all programs use together, on the fullest card. 0 when Windows does not say."""
    class Value(ctypes.Structure):   # PDH_FMT_COUNTERVALUE_ITEM_W with a 64-bit number
        _fields_ = [("name", ctypes.c_wchar_p), ("status", ctypes.c_uint32), ("bytes", ctypes.c_int64)]

    try:
        pdh = ctypes.WinDLL("pdh")
        query, counter = ctypes.c_void_p(), ctypes.c_void_p()
        size, count = ctypes.c_uint32(), ctypes.c_uint32()
        if pdh.PdhOpenQueryW(None, None, ctypes.byref(query)):
            return 0
        try:
            path = r"\GPU Adapter Memory(*)\Dedicated Usage"
            if (pdh.PdhAddEnglishCounterW(query, path, None, ctypes.byref(counter))
                    or pdh.PdhCollectQueryData(query)):
                return 0
            answer = counter, 0x400, ctypes.byref(size), ctypes.byref(count)   # PDH_FMT_LARGE
            pdh.PdhGetFormattedCounterArrayW(*answer, None)   # only asks for the size
            buffer = ctypes.create_string_buffer(size.value)
            if not size.value or pdh.PdhGetFormattedCounterArrayW(*answer, buffer):
                return 0
            return max((value.bytes for value in (Value * count.value).from_buffer(buffer)), default=0)
        finally:
            pdh.PdhCloseQuery(query)
    except (OSError, AttributeError, ValueError):
        return 0


def processor() -> str:
    return " ".join(str(_values(_PROCESSOR, ("ProcessorNameString",))[0] or "unknown").split())


def processor_fits() -> bool:
    """The speech AI uses AVX2, which Intel has since 2013 and AMD since 2015. Without it, it crashes."""
    return bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(_AVX2))


def has_vulkan() -> bool:
    """Vulkan comes with the driver of the graphics card. Without it, the speech AI cannot start."""
    system = ctypes.create_unicode_buffer(260)
    ctypes.windll.kernel32.GetSystemDirectoryW(system, 260)
    return Path(system.value, "vulkan-1.dll").is_file()


def suggested_model() -> str:
    """The AI size for the first start: a game in VR needs most of the memory of a smaller card."""
    return "best" if any(card.memory >= 9.5 * GB for card in cards()) else "fast"


def describe() -> str:
    lines = [f"Voice Captions {__version__}", f"Windows build {sys.getwindowsversion().build}",
             f"Processor: {processor()}" + ("" if processor_fits() else " (no AVX2)")]
    for card in cards():
        memory = f", {card.memory / GB:.0f} GB" if card.memory >= GB else ""
        lines.append(f"Graphics card: {card.name}{memory}, driver {card.driver}")
    if not has_vulkan():
        lines.append("Vulkan is missing")
    return "\n".join(lines)
