"""Generate a synthetic /proc/bus/input/devices fixture from evdev constants.

Only generic placeholder names/ids; bitmaps are printed the way the kernel's
input_print_bitmap does (64-bit words, most significant first, unpadded).

With --extra it prints the devices whose grouping changed in input-remapper
2.2.0 instead (Uniq in the group key, key-less axis devices kept).
"""
import sys
from evdev import ecodes as e


def bitmap(bits):
    if not bits:
        return "0"
    words = [0] * (max(bits) // 64 + 1)
    for b in bits:
        words[b // 64] |= 1 << (b % 64)
    return " ".join(f"{w:x}" for w in reversed(words))


KEYBOARD_KEYS = set(range(1, 128)) | {e.KEY_F13}
CONSUMER_KEYS = {e.KEY_VOLUMEUP, e.KEY_VOLUMEDOWN, e.KEY_MUTE, e.KEY_PLAYPAUSE}
MACROPAD_KEYS = set(range(e.KEY_1, e.KEY_0 + 1)) | {e.KEY_A, e.KEY_LEFTCTRL, e.KEY_LEFTMETA}
MOUSE_KEYS = {e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE}


def dev(bus, vendor, product, name, phys, sysfs, handlers, ev, key=(), rel=(), abs_=(), uniq=""):
    lines = [
        f"I: Bus={bus:04x} Vendor={vendor:04x} Product={product:04x} Version=0111",
        f'N: Name="{name}"',
        f"P: Phys={phys}",
        f"S: Sysfs={sysfs}",
        f"U: Uniq={uniq}",
        f"H: Handlers={handlers}",
        "B: PROP=0",
        f"B: EV={bitmap(ev)}",
    ]
    if key:
        lines.append(f"B: KEY={bitmap(key)}")
    if rel:
        lines.append(f"B: REL={bitmap(rel)}")
    if abs_:
        lines.append(f"B: ABS={bitmap(abs_)}")
    return "\n".join(lines) + "\n"


USB = "/devices/pci0000:00/0000:00:14.0/usb1"
KBD_EV = {e.EV_SYN, e.EV_KEY, e.EV_MSC, e.EV_LED, e.EV_REP}
blocks = [
    dev(0x19, 0, 1, "Power Button", "PNP0C0C/button/input0",
        "/devices/LNXSYSTM:00/LNXPWRBN:00/input/input0", "kbd event0",
        {e.EV_SYN, e.EV_KEY}, {e.KEY_POWER}),
    dev(0x11, 1, 1, "fixture-laptop-keyboard", "isa0060/serio0/input0",
        "/devices/platform/i8042/serio0/input/input1", "sysrq kbd leds event1",
        KBD_EV, KEYBOARD_KEYS),
    dev(0x3, 0x1111, 0x2222, "fixture-keyboard", "usb-0000:00:14.0-1/input0",
        f"{USB}/1-1/1-1:1.0/0003:1111:2222.0001/input/input2", "sysrq kbd leds event2",
        KBD_EV, KEYBOARD_KEYS),
    dev(0x3, 0x1111, 0x2222, "fixture-keyboard Consumer Control", "usb-0000:00:14.0-1/input1",
        f"{USB}/1-1/1-1:1.1/0003:1111:2222.0002/input/input3", "kbd event3",
        {e.EV_SYN, e.EV_KEY}, CONSUMER_KEYS),
    dev(0x3, 0x1111, 0x2222, "fixture-keyboard", "usb-0000:00:14.0-2/input0",
        f"{USB}/1-2/1-2:1.0/0003:1111:2222.0003/input/input4", "sysrq kbd leds event4",
        KBD_EV, KEYBOARD_KEYS),
    dev(0x3, 0x3333, 0x4444, "fixture-mouse", "usb-0000:00:14.0-3/input0",
        f"{USB}/1-3/1-3:1.0/0003:3333:4444.0004/input/input5", "mouse0 event5",
        {e.EV_SYN, e.EV_KEY, e.EV_REL, e.EV_MSC}, MOUSE_KEYS,
        {e.REL_X, e.REL_Y, e.REL_WHEEL}),
    dev(0x3, 0x5555, 0x6666, "fixture-macropad", "usb-0000:00:14.0-4/input0",
        f"{USB}/1-4/1-4:1.0/0003:5555:6666.0005/input/input6", "kbd event6",
        KBD_EV, MACROPAD_KEYS),
    dev(0x3, 0x1, 0x1, "input-remapper keyboard", "input-remapper",
        "/devices/virtual/input/input7", "sysrq kbd event7",
        {e.EV_SYN, e.EV_KEY}, KEYBOARD_KEYS),
    dev(0x3, 0x1111, 0x2222, "input-remapper fixture-keyboard forwarded", "",
        "/devices/virtual/input/input8", "sysrq kbd leds event8",
        KBD_EV, KEYBOARD_KEYS),
    dev(0x6, 0x2345, 0x6789, "fixture-virtual-keyboard", "",
        "/devices/virtual/input/input9", "sysrq kbd event9",
        {e.EV_SYN, e.EV_KEY}, KEYBOARD_KEYS),
]
BT = "/devices/virtual/misc/uhid"
extra = [
    # identical Bluetooth keyboards on one adapter: only Uniq tells them apart
    dev(0x5, 0x0a0a, 0x0c0c, "fixture-bt-keyboard", "00:00:00:00:00:01",
        f"{BT}/0005:0A0A:0C0C.0001/input/input40", "sysrq kbd leds event40",
        KBD_EV, KEYBOARD_KEYS, uniq="00:00:00:00:00:0a"),
    dev(0x5, 0x0a0a, 0x0c0c, "fixture-bt-keyboard", "00:00:00:00:00:01",
        f"{BT}/0005:0A0A:0C0C.0002/input/input41", "sysrq kbd leds event41",
        KBD_EV, KEYBOARD_KEYS, uniq="00:00:00:00:00:0b"),
    # a keyboard whose second interface only reports a wheel (no keys)
    dev(0x3, 0x0e0e, 0x0f0f, "fixture-combo Keyboard", "usb-0000:00:14.0-5/input0",
        f"{USB}/1-5/1-5:1.0/0003:0E0E:0F0F.0006/input/input50", "sysrq kbd leds event50",
        KBD_EV, KEYBOARD_KEYS),
    dev(0x3, 0x0e0e, 0x0f0f, "fixture-combo", "usb-0000:00:14.0-5/input1",
        f"{USB}/1-5/1-5:1.1/0003:0E0E:0F0F.0007/input/input51", "event51",
        {e.EV_SYN, e.EV_REL}, (), {e.REL_WHEEL}),
    # an axis-only sensor on its own
    dev(0x18, 0x0101, 0x0202, "fixture-accelerometer", "i2c-fixture/input0",
        "/devices/platform/fixture-accel/input/input52", "event52",
        {e.EV_SYN, e.EV_ABS}, (), (), {e.ABS_X, e.ABS_Y, e.ABS_Z}),
]
sys.stdout.write("\n".join(extra if sys.argv[1:] == ["--extra"] else blocks))
