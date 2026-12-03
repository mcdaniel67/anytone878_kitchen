"""tnc: KISS TNC on the USB serial port and over BLE (APRS/BT board, plain KISS on the module's ffe1 service; main menu
"TNC Mode"), AFSK1200, full AX.25 (APRS, BBS).
Includes aprs_rx (same demod and hooks, so either/or with aprs_rx and capture). Exit from USB: C0 06 'EXIT' C0."""
import importlib.util
import struct
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location("mod_aprs_rx_for_tnc", Path(__file__).resolve().parents[1] / "aprs_rx/mod.py")
APRS = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(APRS)

NAME = "tnc"
VERSION = 5
RAM = 3600
SOURCES = ["tnc.c"]
HOOKS = APRS.HOOKS + [
    dict(site=0x08081158, orig="17f054f9", asm="bl {tnc_rx_arm}",
         why="usb_pc_link_step -> usb_cdc_rx_arm: in TNC mode consume the packet as KISS, re-arm when there's room"),
    dict(site=0x080813E4, orig="fff722ff", asm="bl {tnc_p3}",
         why="task_p3 loop -> radio_quiesce_for_pc (every 10 ms): KISS output, CSMA + TX state machine"),
    dict(site=0x0806ED56, orig="fff787fb", asm="bl {tnc_prepare}",
         why="aprs_tx_frame_prepare -> aprs_build_tx_frame: our KISS frame instead of the stock one when keyed"),
    dict(site=0x080452A8, orig="fff73eff", asm="bl {tnc_menu_count}",
         why="menu_L1_show -> menu_top_hide_count: one more main-menu row, 'TNC Mode: Off/On'"),
    dict(site=0x08045A50, orig="fff796f8", asm="bl {tnc_menu_enter}",
         why="menu_L1_enter -> menu_goto_node(7, 1): Enter on our row toggles TNC mode"),
    dict(site=0x08038C0A, orig="fcf76cf9", asm="bl {tnc_icon}",
         why="menu renderer, top menu, selected row -> menu_icon_row: our icon on our row"),
    dict(site=0x08038C34, orig="fcf757f9", asm="bl {tnc_icon}",
         why="menu renderer, top menu, unselected row -> menu_icon_row"),
    dict(site=0x0803F8D8, orig="eff747fa", asm="bl {tnc_status_bar}",
         why="paint_standby -> status_bar_paint: red TNC in the status row while on"),
    dict(site=0x08072B6E, orig="02f054fb", asm="bl {tnc_bt_byte}",
         why="UART4_IRQHandler -> bt_uart4_rx_byte: own +DATA:00 parser, every byte, before stock (which drops bytes while busy)"),
    dict(site=0x0807518E, orig="fff789fc", asm="bl {tnc_bt_frame}",
         why="UART4 ISR, bt_data_len_step -> bt_parse_at_response on a complete +DATA frame: BLE KISS input"),
]
ICON = ["................", "...c.......c....", "..c..c.a.c..c...", ".c..c..a..c..c..",
        ".c..c..a..c..c..", ".c..c..a..c..c..", "..c..c.a.c..c...", "...c...a...c....",
        ".......a........", ".LLLLLLLLLLLLLL.", ".LDDDDDDDDDDDDL.", ".LDgDyDrDDkkkDL.",
        ".LDDDDDDDDDDDDL.", ".LLLLLLLLLLLLLL.", "..LL........LL..", "................"]   # = tnc.c ICON
ICON_PAL = dict(c=0x4F7A, a=0xE71C, L=0xAD55, D=0x2945, g=0x07E0, y=0xFFE0, r=0xF800, k=0x8410)

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
import afsk1200 as A  # noqa: E402

FEND, FESC, TFEND, TFESC = 0xC0, 0xDB, 0xDC, 0xDD
BIT = 0x20000E70                     # afsk_next_bit's output bit
HANDLE = 0x2000D9A8


KEYFILE = Path(__file__).resolve().parents[3] / "work" / "kerchunk.key"
PLACEHOLDER_KEY = b"Kerchunk-KEY-PH!"     # 16 bytes; tools/export_patchset.py finds and marks it


CODE_ABC = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"   # Crockford base32: no I L O U


def code_key(code):
    """The 16-byte key for an 8-character radio code: SHA-256("kerchunk:" + code)[:16]. Same as the web
    flasher (site/flasher.js codeKey) and the app (RadioCode.kt)."""
    import hashlib
    c = "".join(ch for ch in code.upper() if ch.isalnum()).replace("O", "0").replace("I", "1").replace("L", "1")
    assert len(c) == 8 and all(ch in CODE_ABC for ch in c), "a radio code is 8 characters, like K7QM-3XRP"
    return hashlib.sha256(b"kerchunk:" + c.encode()).digest()[:16]


def read_key():
    """work/kerchunk.key: an 8-character radio code (what you type into the app), or 32 hex digits."""
    t = KEYFILE.read_text().strip()
    if len(t) == 32 and all(ch in "0123456789abcdefABCDEF" for ch in t):
        return bytes.fromhex(t)
    return code_key(t)


def prebuild(gen):
    """Kerchunk's shared secret, compiled in: work/kerchunk.key (a radio code, created on first build;
    never committed: work/ is git-ignored). The app needs the same code (docs/remote.md)."""
    import os
    if os.environ.get("KERCHUNK_KEY") == "placeholder":    # public patch sets: the browser fills it in
        key = PLACEHOLDER_KEY
    else:
        KEYFILE.parent.mkdir(exist_ok=True)
        if not KEYFILE.exists():
            code = "".join(CODE_ABC[b & 31] for b in os.urandom(8))
            KEYFILE.write_text(code[:4] + "-" + code[4:] + "\n")
            KEYFILE.chmod(0o600)
            print("tnc: new radio code in %s: %s (type it into the Kerchunk app)" % (KEYFILE, KEYFILE.read_text().strip()))
        key = read_key()
    (gen / "remote_key.h").write_text("static const uint8_t REMOTE_KEY[16] = { %s };\n"
                                      % ", ".join("0x%02X" % b for b in key))


def kiss(cmd, body):
    out = bytearray([FEND, cmd])
    for b in body:
        out += bytes([FESC, TFEND]) if b == FEND else bytes([FESC, TFESC]) if b == FESC else bytes([b])
    return bytes(out + bytes([FEND]))


def unkiss(stream):
    frames, cur, esc = [], None, False
    for b in stream:
        if b == FEND:
            if cur:
                frames.append(bytes(cur))
            cur, esc = bytearray(), False
        elif cur is None:
            continue
        elif b == FESC:
            esc = True
        else:
            cur.append({TFEND: FEND, TFESC: FESC}.get(b, b) if esc else b)
            esc = False
    return frames


def hdlc(bits):
    """Data bits (bit-stuffed, flags unstuffed) -> frames incl. FCS."""
    out, reg, cur, ones, byte, n = [], 0, None, 0, 0, 0
    for b in bits:
        reg = ((reg << 1) | b) & 0xFF
        if reg == 0x7E:
            if cur and n == 7:
                out.append(bytes(cur))
            cur, ones, byte, n = bytearray(), 0, 0, 0
            continue
        if cur is None:
            continue
        if b:
            ones += 1
            if ones > 6:
                cur = None
                continue
        else:
            if ones == 5:
                ones = 0
                continue
            ones = 0
        byte |= b << n
        n += 1
        if n == 8:
            cur.append(byte)
            byte, n = 0, 0
    return out


def test(e, m, fw):
    r = APRS.test(e, m, fw)                      # TNC off: exactly aprs_rx (also initialises the demod slice)
    s = m["syms"]
    posts, events, gotos, arms, sent = [], [], [], [], []
    e.stub(fw["rf_cmd_post"], lambda e: posts.append(e.arg(0)))
    e.stub(fw["app_event_post"], lambda e: events.append(e.arg(0)))
    e.stub(fw["menu_goto_node"], lambda e: gotos.append((e.arg(0), e.arg(1))))
    e.stub(fw["usb_cdc_rx_arm"], lambda e: arms.append(e.arg(0)))
    usb_completes = [1]                           # 0: the host never collects IN packets (port not open)
    e.stub(fw["usb_ep_tx_start"], lambda e: sent.append(e.read(e.arg(2), e.arg(3))) or
           (e.w8(fw["usb_tx_done"], 1) if usb_completes[0] else None))
    e.stub(fw["radio_quiesce_for_pc"], lambda e: None)
    bt = [0]
    e.stub(fw["bt_board_present"], lambda e: bt[0])
    REC = 0x20010000
    RS = fw["radio_settings"]
    saves = []
    e.stub(fw["settings_save_nand"], lambda e: saves.append("settings"))
    e.stub(fw["chan_rec_save_current"], lambda e: saves.append("chan"))
    e.stub(fw["sides_reload_freqs"], lambda e: None)
    e.stub(fw["chan_apply"], lambda e: None)
    tn = lambda: m["ram"] + e.read(m["ram"], m["ram_len"]).find(b"TNC1")
    lbl = lambda i: e.read(e.r32(e.r32(fw["list_items"]) + 4 * i), 16).split(b"\0")[0]

    # --- menu: the real hide count / vis->ID map, analog/digital, with/without BT board
    ITEMS = 0x20011000
    for i in range(12):
        e.write(0x20011100 + 16 * i, b"item%d\0" % i)
        e.w32(ITEMS + 4 * i, 0x20011100 + 16 * i)
    e.w32(fw["cur_chan_rec"], REC)
    for digital in (0, 1):
        for bt[0] in (0, 1):
            e.w8(REC + 8, digital)
            e.w32(fw["list_items"], ITEMS)
            c = e.call(s["tnc_menu_count"], 12)
            stock = e.call(fw["menu_top_hide_count"], 12)
            assert c == stock + 1, (digital, bt[0], c, stock)
            assert e.call(fw["menu_top_vis_to_id"], c - 1) == 12
            assert lbl(e.call(fw["menu_top_vis_to_id"], c - 1)) == b"TNC Mode: Off"
            assert [lbl(e.call(fw["menu_top_vis_to_id"], v)) for v in range(stock)] == \
                [b"item%d" % e.call(fw["menu_top_vis_to_id"], v) for v in range(stock)]
    e.w8(REC + 8, 0)
    e.w8(REC + 0x21, 0)                           # APRS Receive off: only TNC mode starts the demod
    e.w32(fw["list_count"], c)
    e.w32(fw["list_cursor"], 2)
    e.call(s["tnc_menu_enter"], 7, 1)
    assert gotos == [(7, 1)] and not posts, "other rows: stock goto"
    # boot with no saved TNC mode: nothing happens
    e.w8(RS + 0x54, 0)
    e.w8(RS + 0x2D, 1)                            # dual watch on
    e.w8(REC + 8, 0x5D)                           # main channel digital (DMR VFO)
    for _ in range(101):
        e.call(s["tnc_p3"])
    assert not saves and not posts and e.r8(tn() + 4) == 0, "boot without TNC mode"
    e.w32(fw["list_cursor"], c - 1)
    e.call(s["tnc_menu_enter"], 7, 1)
    assert gotos == [(7, 1)] and lbl(12) == b"TNC Mode: On", "our row toggles (label at once)"
    e.call(s["tnc_p3"])                           # p3 applies it
    assert e.r8(tn() + 4) == 1 and posts == [1] and events
    assert e.r8(RS + 0x2D) == 0 and e.r8(REC + 8) == 0x5C, "dual watch off, channel analog"
    assert e.r8(RS + 0x54) == 0x8F and e.r8(RS + 0x55) == 1 and saves == ["settings"], "originals saved"

    # --- RX: demod on a non-APRS analog channel; frames to the host as KISS (incl. one too long for stock)
    e.w8(fw["tim6_audio_mode"], 0)
    e.call(s["aprs_sigdec"])
    assert e.r8(fw["tim6_audio_mode"]) == 5, "TNC mode must start the demod on any analog channel"
    e.w8(fw["usb_dev_state"], 3)
    e.w8(fw["usb_tx_done"], 1)
    f1 = A.ax25_ui("N0CALL-1", "BBS", [], b"esc \xc0 fend \xdb fesc")
    f2 = A.ax25_ui("N0CALL-2", "BBS", ["WIDE1-1"], bytes(range(256)) + b"x" * 30)       # 300+ bytes
    audio = [0.0] * 960
    for f in (f1, f2):
        audio += A.modulate(f, 9600, amp=0.45, noise=0.03) + [0.0] * 1500
    for i, v in enumerate(audio):
        e.w16(fw["adc_pc0_rx_audio"], min(255, max(0, int(128 + 120 * v))) << 4)
        e.run_from(0x08004A4C, regs=dict(r0=5), stack=(0x4444, 0x08000101))
        if i % 96 == 95:
            e.call(s["aprs_p14"])
            e.call(s["tnc_p3"])
    for _ in range(20):
        e.call(s["tnc_p3"])
    assert all(len(p) <= 63 for p in sent), "IN packets must stay below 64 (no ZLP)"
    got = unkiss(b"".join(sent))
    assert got == [b"\0" + f1[:-2], b"\0" + f2[:-2]], [g[:20] for g in got]

    # --- TX: KISS in over two packets + params, CSMA, the stock prepare + bit pump put it on air
    e.w8(fw["ana_sq_open"], 0)
    e.w8(fw["rf_tx_active"], 0)
    e.w8(fw["sig_seq_state"], 0)
    e.w32(fw["tx_freq_10hz"], 43000000)            # RF parked on the sub side (dual watch): must not matter
    e.w32(fw["tx_freq_a"], 14439000)
    e.w32(fw["rx_freq_a"], 14439000)
    e.w32(fw["aprs_tx_freq_10hz"], 14480000)
    e.w8(fw["aprs_preamble_flags"], 0x3C)
    t1 = A.ax25_ui("N0CALL", "APRS", [], b"hello \xc0\xdb world")[:-2]
    t2 = A.ax25_ui("N0CALL", "CQ", ["WIDE2-2"], b"second frame " * 15)[:-2]
    stream = kiss(0x02, b"\xff") + kiss(0x01, b"\x1e") + kiss(0x00, t1) + kiss(0x00, t2)
    pk = [stream[i:i + 64] for i in range(0, len(stream), 64)]
    posts.clear()

    def out_packet(p):
        e.write(fw["pc_buf"], p)
        e.w32(fw["usb_rx_pending_len"], len(p))
        arms.clear()
        e.call(s["tnc_rx_arm"], HANDLE)
        assert e.r32(fw["usb_rx_pending_len"]) == 0, "stock must not dispatch the packet"
        return bool(arms)
    i, armed, aired = 0, True, []
    for _ in range(60):
        if armed and i < len(pk):                   # host -> radio: a packet only lands once the EP is armed
            armed = out_packet(pk[i])
            i += 1
        elif not armed:
            arms.clear()                            # usb_rx_done still 1: stock calls the arm hook each loop
            e.call(s["tnc_rx_arm"], HANDLE)
            armed = bool(arms)
        e.w8(fw["ana_sq_open"], 1)                  # busy channel: never keys
        e.call(s["tnc_p3"])
        assert 0x16 not in posts
        e.w8(fw["ana_sq_open"], 0)
        e.call(s["tnc_p3"])
        if 0x16 in posts:
            posts.clear()
            assert e.r32(fw["aprs_tx_freq_10hz"]) == 14439000, "TX on the channel frequency"
            assert e.r8(fw["aprs_preamble_flags"]) == 45, "TXDELAY 30 -> 45 flags"
            assert e.r8(fw["aprs_tx_restore_after"]) == 1
            e.w8(fw["sig_seq_state"], 14)
            e.call(fw["aprs_tx_frame_prepare"])     # rf task: the stock function with our hook inside
            e.call(fw["afsk_state_reset"])
            bits = []
            for _ in range(20000):
                if e.r8(fw["afsk_tx_done"]):
                    break
                e.call(fw["afsk_next_bit"])        # DMA1_Channel7_IRQHandler's pair: bit, then NRZI/stuff-count reset
                bits.append(e.r8(BIT))
                e.call(fw["afsk_bit_advance"])
            aired += hdlc(bits)
            e.w8(fw["sig_seq_state"], 0)
            e.call(s["tnc_p3"])
            assert e.r32(fw["aprs_tx_freq_10hz"]) == 14480000 and e.r8(fw["aprs_preamble_flags"]) == 0x3C, "restored"
        if len(aired) == 2:
            break
    want = [t + struct.pack("<H", A.crc16_x25(t)) for t in (t1, t2)]
    assert aired == want, [a[:24] for a in aired]

    # --- main side with a repeater offset: frame dropped, never keyed
    drops = e.r32(m["ram"] + e.read(m["ram"], m["ram_len"]).find(b"TNC1") + 68)
    e.w32(fw["tx_freq_a"], 14939000)
    posts.clear()
    assert out_packet(kiss(0x00, t1))
    for _ in range(5):
        e.call(s["tnc_p3"])
    assert 0x16 not in posts, "keyed with TX != RX"
    assert e.r32(m["ram"] + e.read(m["ram"], m["ram_len"]).find(b"TNC1") + 68) == drops + 1
    e.w32(fw["tx_freq_a"], 14439000)

    # --- BLE: 'K' payloads through the real UART4 receive path -> decoder -> air; RX frames -> phone
    from unicorn.arm_const import UC_ARM_REG_SP
    queued, parsed = [], []
    e.stub(fw["bt_parse_at_response"], lambda e: parsed.append(1))
    e.stub(fw["bt_queue_cmd"], lambda e: queued.append((e.arg(0), e.read(e.arg(1), e.arg(2)),
                                                        e.read(e.arg(3), e.r32(e.u.reg_read(UC_ARM_REG_SP))))))
    RXB = fw["bt_rxbuf"]
    sem_free = [1]
    e.w32(fw["bt_q_sem"], 0x20012000)
    e.stub(fw["OSSemAccept"], lambda e: sem_free[0])
    e.stub(fw["OSSemPost"], lambda e: None)

    def uart(data):                               # what UART4_IRQHandler does per byte
        e.w8(fw["bt_rx_len"], 0)
        e.w8(fw["bt_rx_hold"], 0)
        for c in data:
            e.w8(fw["bt_rx_byte"], c)
            e.w8(RXB + e.r8(fw["bt_rx_len"]), c)
            e.call(s["tnc_bt_byte"])

    def ble_write(payload):                       # the module: phone wrote payload to ffe3
        parsed.clear()
        uart(b"+DATA:00,%02d\r\n" % len(payload) + payload)
        assert parsed == [1], "stock parser must still run once per frame"
        assert e.r8(fw["bt_data_hdr"]) == 13 and e.r8(fw["bt_data_len"]) == len(payload)

    def air_one():
        for _ in range(400):
            e.call(s["tnc_p3"])
            if 0x16 in posts:
                break
        assert 0x16 in posts, "BLE frame never keyed"
        posts.clear()
        e.w8(fw["sig_seq_state"], 14)
        e.call(fw["aprs_tx_frame_prepare"])
        e.call(fw["afsk_state_reset"])
        bits = []
        for _ in range(20000):
            if e.r8(fw["afsk_tx_done"]):
                break
            e.call(fw["afsk_next_bit"])
            bits.append(e.r8(BIT))
            e.call(fw["afsk_bit_advance"])
        e.w8(fw["sig_seq_state"], 0)
        e.call(s["tnc_p3"])
        return hdlc(bits)

    t3 = A.ax25_ui("N0CALL-7", "APRS", ["WIDE1-1"], b"!4730.00N/12200.00W>ble \xc0 +PTT=P")[:-2]
    k3 = kiss(0x00, t3)
    posts.clear()
    chunks = [k3[i:i + 20] for i in range(0, len(k3), 20)]      # 20-byte writes, plain KISS
    for c in chunks:
        ble_write(c)
        assert len(c) < 3 or e.r8(RXB + 15) == 0, "PTT-accessory match byte blanked"
    assert air_one() == [t3 + struct.pack("<H", A.crc16_x25(t3))], "BLE KISS -> air"
    # stock busy with another line (bt_rx_hold: it drops every byte) while a frame arrives: ours still gets it
    t5 = A.ax25_ui("N0CALL-5", "APRS", [], b">while stock was busy")[:-2]
    k5 = kiss(0x00, t5)
    e.w8(fw["bt_rx_len"], 0)
    e.w8(fw["bt_rx_hold"], 1)
    for c in b"+APRS:\x7e\x01\x02junk\r\n" + b"+DATA:00,%02d\r\n" % len(k5) + k5:
        e.w8(fw["bt_rx_byte"], c)
        e.call(s["tnc_bt_byte"])
    e.w8(fw["bt_rx_hold"], 0)
    assert air_one() == [t5 + struct.pack("<H", A.crc16_x25(t5))], "frame received while stock dropped bytes"
    ble_write(b"\r\n+PTT=P")                    # a PTT-accessory message in TNC mode: KISS noise, never PTT
    assert e.read(RXB + 13, 8) == b"\r\n\0PTT=P"
    for _ in range(5):
        e.call(s["tnc_p3"])
    assert 0x16 not in posts, "no KISS frame in it: nothing keyed"

    e.w8(fw["bt_module_ok"], 1)
    e.w8(RS + 0xB1, 1)                            # Bluetooth on: received frames go out over BLE
    e.w8(fw["usb_dev_state"], 0)
    f4 = A.ax25_ui("N0CALL-9", "APZ", [], b"to the phone \xc0\xdb" + b"y" * 120)
    audio = [0.0] * 960 + A.modulate(f4, 9600, amp=0.45, noise=0.03) + [0.0] * 1500
    queued.clear()
    for i, v in enumerate(audio):
        e.w16(fw["adc_pc0_rx_audio"], min(255, max(0, int(128 + 120 * v))) << 4)
        e.run_from(0x08004A4C, regs=dict(r0=5), stack=(0x4444, 0x08000101))
        if i % 96 == 95:
            e.call(s["aprs_p14"])
            e.w8(fw["bt_q_count"], 1)             # queue busy: nothing new may be queued
            n = len(queued)
            e.call(s["tnc_p3"])
            assert len(queued) == n
            e.w8(fw["bt_q_count"], 0)
            sem_free[0] = 0                       # queue semaphore held elsewhere: p3 must not pend it
            e.call(s["tnc_p3"])
            assert len(queued) == n
            sem_free[0] = 1
            e.call(s["tnc_p3"])
    for _ in range(20):
        e.call(s["tnc_p3"])
    assert queued and all(q[0] == 0x1B and q[1] == b"DATA=00,%02d" % len(q[2])
                          and len(q[2]) <= 20 for q in queued), queued[:2]
    # bt_send_at puts "AT+" cmd "\r\n" payload "\r\n" into a 40-byte buffer (0x2000B584 on the UV;
    # 0x2000B5AC, the queue's type array, follows): a longer line corrupts the queue (crashed on hardware)
    assert max(3 + len(q[1]) + 2 + len(q[2]) + 2 for q in queued) <= 40
    assert unkiss(b"".join(q[2] for q in queued)) == [b"\0" + f4[:-2]], "phone gets the frame"
    e.w8(fw["usb_dev_state"], 3)

    # --- remote (Kerchunk): hello / auth / status / key over BLE, replies as cmd 6 frames
    import os
    key = PLACEHOLDER_KEY if os.environ.get("KERCHUNK_KEY") == "placeholder" else read_key()
    posted_keys = []
    e.stub(fw["key_post_wait"], lambda e: posted_keys.append(e.r8(fw["key_post_code"])))
    e.w8(fw["bt_q_count"], 0)

    def rpc(payload):
        queued.clear()
        ble_write(kiss(0x06, payload))
        for _ in range(40):
            e.call(s["tnc_p3"])
        frames = unkiss(b"".join(q[2] for q in queued))
        assert all(len(q[2]) <= 20 for q in queued)
        return [f[1:] for f in frames if f[:1] == b"\x06"]

    assert rpc(b"RS") == [], "no session: ignored"
    assert rpc(b"RL" + bytes(16)) == [b"rL\x00"], "wrong key"
    assert rpc(b"RS") == [], "still no session"
    assert rpc(b"RL" + key) == [b"rL\x01"], "right key"
    e.w32(fw["rx_freq_a"], 14439000); e.w32(fw["tx_freq_a"], 14439000)
    e.w32(fw["rx_freq_b"], 14652000); e.w32(fw["tx_freq_b"], 14652000)
    e.write(REC + 0x23, b"APRS 144.39\0\0\0\0\0")
    e.w32(fw["other_chan_rec"], REC + 0x80)
    e.write(REC + 0x80 + 0x23, b"Simplex 2m\0\0\0\0\0\0")
    e.w32(fw["at1846_bus_sem"], 0x20012100)
    e.stub(fw["at1846_read_reg"], lambda e: 0x5A00 if e.arg(0) == 0x1B else 0)
    st = rpc(b"RS")
    assert len(st) == 1 and st[0][:2] == b"rS", st
    f = st[0][2:]
    assert struct.unpack_from("<4I", f) == (14439000, 14439000, 14652000, 14652000)
    assert f[20] == 0x5A and f[21] == 1, "rssi from 0x1B >> 8, TNC on"
    assert f[22:38].rstrip(b"\0") == b"APRS 144.39" and f[38:54].rstrip(b"\0") == b"Simplex 2m"
    assert rpc(b"RK\x0f") == [b"rK\x0f"] and posted_keys == [0x0F]
    assert rpc(b"RK\x18") == [b"rK\x18"] and posted_keys == [0x0F], "PTT never injected"
    for _ in range(1600):
        e.call(s["tnc_p3"])
    assert rpc(b"RS") == [], "session closed after 15 s idle"

    # --- USB connected but nobody reading (IN never collected): drop for USB, never re-start the endpoint
    usb_completes[0] = 0                          # (re-stubbing would hook the address twice)
    e.w8(fw["usb_tx_done"], 1)
    sent.clear()
    audio = [0.0] * 960 + A.modulate(f1, 9600, amp=0.45, noise=0.03) + [0.0] * 1500
    for i, v in enumerate(audio):
        e.w16(fw["adc_pc0_rx_audio"], min(255, max(0, int(128 + 120 * v))) << 4)
        e.run_from(0x08004A4C, regs=dict(r0=5), stack=(0x4444, 0x08000101))
        if i % 96 == 95:
            e.call(s["aprs_p14"])
            e.call(s["tnc_p3"])
    for _ in range(60):
        e.call(s["tnc_p3"])
    assert len(sent) == 1, "one IN packet, then no transfer on the busy endpoint: %r" % sent
    assert e.r16(tn() + 26) == 0, "frame released after the USB wait (klen)"
    usb_completes[0] = 1
    e.w8(fw["usb_tx_done"], 1)

    # --- menu icon: stock draw first, then our 16x16 over our row's slot (both backgrounds); others untouched
    import modemu
    from unicorn.arm_const import UC_ARM_REG_SP
    lcd, row = [], []
    e.stub(fw["menu_icon_row"], lambda e: row.append(e.r32(e.u.reg_read(UC_ARM_REG_SP) + 8)) or 7)
    e.stub(fw["lcd_bus_put_byte"], lambda e: lcd.append(e.arg(0) & 0xFF))
    for f in ("GPIO_SetBits", "GPIO_ResetBits", "lcd_set_window", "lcd_write_cmd"):
        e.stub(fw[f], lambda e: None)

    def icon(addr):                               # 7 args: r0-r3 + 3 on the stack at entry SP
        lcd.clear(); row.clear()
        e.write(modemu.SP, struct.pack("<3I", 5, 30, addr))
        assert e.call(s["tnc_icon"], 5, 27, 0x10, 0x16) == 7 and row == [addr]
        return bytes(lcd)
    e.call(s["tnc_menu_count"], 12)
    for shift in (0, 1):
        e.w8(fw["menu_icon_shift"], shift)
        for sel, bg in ((0, 0x0000), (0x2000, 0x0254)):
            got = icon(0x1A0000 + sel + 0x200 * (11 + shift))
            want = b"".join(struct.pack(">H", ICON_PAL.get(ICON[y][x], bg)) for x in range(16) for y in range(16))
            assert got == want, "icon pixels (shift %d, sel %#x)" % (shift, sel)
        assert icon(0x1A0000 + 0x200 * (10 + shift)) == b"", "APRS icon must stay stock"
    e.w32(fw["list_items"], 0x080A23D0)
    assert icon(0x1A0000 + 0x200 * 11) == b"", "other menus' lists: untouched"
    e.call(s["tnc_menu_count"], 12)

    # --- EXIT leaves TNC mode; off = stock arm, packet left for the stock link
    posts.clear(); saves.clear()
    assert out_packet(kiss(0x06, b"EXIT"))
    assert posts == [1] and e.call(s["tnc_menu_count"], 12) and lbl(12) == b"TNC Mode: Off"
    assert e.r8(RS + 0x2D) == 1 and e.r8(REC + 8) == 0x5D and e.r8(RS + 0x54) == 0, "originals back"
    assert saves == ["settings", "chan"]

    # --- power cycle in TNC mode: comes back on, channel (reloaded with its own mode) made analog again
    e.w8(tn() + 17, 2)                            # kiss.py on: request
    e.call(s["tnc_p3"])
    assert e.r8(tn() + 4) == 1 and e.r8(RS + 0x54) == 0x8F
    e.w32(fw["OSTime"], 5000)
    e.call(s["tnc_p3"])
    e.w32(fw["OSTime"], 3)                        # warm reset: RAM state survives, OSTime restarts
    e.w8(REC + 8, 0x5D)
    saves.clear()
    for _ in range(100):
        e.call(s["tnc_p3"])
    assert e.r8(tn() + 4) == 0, "warm reset: off until the boot sync"
    e.call(s["tnc_p3"]); e.call(s["tnc_p3"])     # the step that saw the reset restarts the 100-loop delay
    assert e.r8(tn() + 4) == 1 and e.r8(REC + 8) == 0x5C and not saves, "warm reset: restored"
    e.w32(tn(), 0)                                # power cycle: RAM state gone, settings page reloaded as saved
    e.w8(REC + 8, 0x5D)
    saves.clear()
    for _ in range(100):
        e.call(s["tnc_p3"])
    t = tn()
    assert e.r8(t + 4) == 0
    e.call(s["tnc_p3"])
    assert e.r8(t + 4) == 1 and e.r8(REC + 8) == 0x5C and e.r8(RS + 0x2D) == 0 and not saves, "restored at boot"
    e.w8(REC + 1, 0x77)                           # user switched channel meanwhile: don't touch it on exit
    e.w8(REC + 8, 0x5C)
    e.w8(t + 17, 1)
    e.call(s["tnc_p3"])
    assert e.r8(t + 4) == 0 and e.r8(REC + 8) == 0x5C and e.r8(RS + 0x2D) == 1 and saves == ["settings"]

    # --- status row: red TNC while on, erased once after
    drawn, fills = [], []
    e.stub(fw["status_bar_paint"], lambda e: None)
    e.stub(fw["lcd_draw_text"], lambda e: drawn.append((e.arg(0), e.read(e.r32(e.u.reg_read(UC_ARM_REG_SP) + 4), 4), e.r16(fw["ui_fg_color"]))))
    e.stub(fw["lcd_fill_rect_rounded"], lambda e: fills.append((e.arg(0), e.arg(2))))
    e.w8(fw["screen_id"], 0)
    e.w16(fw["ui_fg_color"], 0xFFFF)
    e.call(s["tnc_status_bar"])
    assert not drawn and not fills, "off: nothing"
    e.w8(t + 4, 1)
    e.call(s["tnc_status_bar"]); e.call(s["tnc_status_bar"])
    assert drawn == [(0x58, b"TNC\0", 0xF800)] * 2 and e.r16(fw["ui_fg_color"]) == 0xFFFF
    e.w8(t + 4, 0)
    e.call(s["tnc_status_bar"]); e.call(s["tnc_status_bar"])
    assert fills == [], "leaving TNC mode must not paint over the stock status row"
    e.write(fw["pc_buf"], b"\xd0d\x04\0")
    e.w32(fw["usb_rx_pending_len"], 8)
    arms.clear()
    e.call(s["tnc_rx_arm"], HANDLE)
    assert arms == [HANDLE] and e.r32(fw["usb_rx_pending_len"]) == 8, "TNC off: stock link untouched"
    return r + "; TNC: menu row on the real vis->ID map (ana/dig, BT), RX->KISS (escapes, 300 B frame), " \
        "KISS->CSMA->stock prepare+bit pump->HDLC == frame+FCS (2 packets, TXDELAY), freq/preamble restored, offset refused, BLE (plain KISS chunks via our UART4 byte parser -> air, also while stock drops bytes, PTT-accessory byte blanked, RX -> queued KISS chunks (<= 20 B: bt_send_at's 40-byte line) only on an empty queue and a free queue semaphore; remote login (wrong key refused)/status/key, nothing without a session, idle timeout, PTT never injected; USB not read -> dropped, endpoint never re-started), icon, EXIT; mode: dual watch/digital off and back, persisted, restored at boot, status row"
