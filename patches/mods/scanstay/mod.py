"""scanstay: stopping a channel scan with a key stays on the last channel that had activity
(the stock Menu/OK behaviour, scan_jump_last_active), instead of reverting to the zone's selected
channel. Stopping while parked on a signal (analog or DMR) stays on that channel. PTT is stock."""

NAME = "scanstay"
VERSION = 1
RAM = 0
SOURCES = ["scanstay.c"]
HOOKS = [
    dict(site=0x080114CC, orig="54f062f8", asm="bl {scanstay_exit}",
         why="ui_key_handler -> scan_exit: long-press key code 0x1C while scanning"),
    dict(site=0x080115B6, orig="53f0edff", asm="bl {scanstay_exit}",
         why="ui_key_handler -> scan_exit: Up/Down long press while scanning"),
    dict(site=0x080115D2, orig="53f0dfff", asm="bl {scanstay_exit}",
         why="ui_key_handler -> scan_exit: Exit / digits / other non-PF keys while scanning"),
    dict(site=0x08011616, orig="53f0bdff", asm="bl {scanstay_exit}",
         why="ui_key_handler -> scan_exit: PF/P key whose function isn't 1/9/18/27/28 (e.g. Scan)"),
]


def test(e, m, fw):
    calls = []

    def jump(e):
        calls.append(("jump", e.r16(fw["scan_last_active_ch"])))
        if found:
            e.w8(fw["scan_state"], 0)

    e.stub(fw["scan_jump_last_active"], jump)
    e.stub(fw["scan_exit"], lambda e: calls.append(("exit",)))
    sy = m["syms"]

    def run(state, parked, last, idx=0, side=0, found_=True):
        nonlocal found
        found = found_
        calls.clear()
        e.w8(fw["scan_state"], state); e.w8(fw["scan_parked"], parked)
        e.w16(fw["scan_last_active_ch"], last); e.w8(fw["scan_idx"], idx)
        e.w8(fw["radio_settings"] + 0x2C, side)
        e.call(sy["scanstay_exit"])
        return list(calls), e.r16(fw["scan_last_active_ch"])

    found = True
    for i, ch in enumerate((7, 8, 9, 0x22)):
        e.w16(fw["scan_member_ch"] + 2 * i, ch)
    e.w8(fw["zone_pos_a"], 5); e.w16(fw["zone_a_chans"] + 10, 0x40)
    e.w8(fw["zone_pos_b"], 2); e.w16(fw["zone_b_chans"] + 4, 0x41)

    assert run(2, 0, 0x11) == ([("jump", 0x11)], 0x11), "activity earlier -> stock jump"
    assert run(2, 1, 0x11, idx=3) == ([("jump", 0x22)], 0x22), "parked (DMR too) -> that member"
    assert run(2, 1, 0xFF, idx=0x32) == ([("jump", 0x40)], 0x40), "parked on the selected slot, side A"
    assert run(2, 1, 0xFF, idx=0x32, side=1) == ([("jump", 0x41)], 0x41), "parked on the selected slot, side B"
    assert run(2, 0, 0xFF) == ([("exit",)], 0xFF), "no activity -> stock revert"
    assert run(0, 0, 0x11) == ([("exit",)], 0x11), "not a channel scan -> stock"
    assert run(1, 1, 0x11, idx=3) == ([("exit",)], 0x11), "FM scan -> stock"
    assert run(2, 0, 0x11, found_=False) == ([("jump", 0x11), ("exit",)], 0x11), "in no zone -> stock exit after"
    return "activity -> jump (recorded or parked, A/B, selected slot); none / not channel scan / no zone -> stock scan_exit"
