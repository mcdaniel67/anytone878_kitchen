/* Firmware symbols for mods (D878UV V4.00). Every name here is resolved at link time from
 * annotations/names.txt (functions) and annotations/globals.txt (RAM globals) by patches/modbuild.py,
 * so a declaration only works if the name exists there. Add declarations as mods need them.
 * Builder symbols: MOD_RAM / MOD_RAM_END = this mod's private RAM slice (zeroed by nothing: the
 * mod must initialise it; at boot it holds whatever was there). */
#ifndef FW_H
#define FW_H
#include <stdint.h>

extern uint8_t MOD_RAM[] __attribute__((aligned(8)));   /* the builder aligns slices to 8 */
extern uint8_t MOD_RAM_END[];

/* RAM globals */
extern volatile uint16_t adc_pc0_rx_audio;     /* RX audio, 12-bit, refreshed by ADC DMA */
extern volatile uint8_t  ana_sq_open;          /* analog squelch (+CTCSS/DCS) open */
extern volatile uint8_t  ana_rx_audio_open;
extern volatile uint8_t  tim6_audio_mode;
extern volatile uint8_t  rf_tx_active;
extern volatile uint32_t rx_freq_10hz;
extern uint8_t *volatile rf_chan_rec;
extern volatile uint8_t  aprs_rx_frame_ready;
extern volatile uint8_t  aprs_rx_in_frame;
extern volatile uint8_t  aprs_rx_frame_len;
extern volatile uint8_t  aprs_rx_frame[300];
extern volatile uint16_t aprs_tx_holdoff;
extern volatile uint8_t  aprs_board_present;

/* functions */
void tim6_audio_zero_cross_period(void);
void tim6_set_rate(uint32_t period, uint32_t prescaler);
void TIM_Cmd(void *tim, int enable);
int  chan_is_digital(void);
void aprs_rx_frame_process(void);
void sigdec_select_for_channel(void);
int  ax25_fcs_check(volatile uint8_t *start, uint32_t offset);

#define TIM6 ((void *)0x40001000)

/* --- UI / keys / display (docs/ui.md) --- */
extern volatile uint8_t  screen_id;
extern volatile uint8_t  key_code;
extern volatile uint8_t  key_post_code;            /* key_post_wait posts this to p10 */
void key_post_wait(void);
extern volatile uint8_t  radio_settings[256];
extern volatile uint32_t disp_dirty_bits;
extern volatile uint16_t ui_fg_color, ui_bg_color;
extern void (*volatile key_fn_table[112])(void);  /* RAM dispatch, index = key function ID */
extern void *volatile lcd_bus_sem;                 /* OS_EVENT*: LCD + keypad share PE7-14 */
void ui_key_handler(void);
void ui_render(void);
void ui_activity_wake(void);
void ptt_press(void);
void app_event_post(uint32_t bits);
void lcd_set_window(uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1);
void lcd_write_cmd(uint32_t cmd);
void lcd_text_centered(int x0, int x1, int y, int font_h, const char *s, int flag);

/* --- RF / channel (OVERVIEW "RF") --- */
extern volatile uint32_t rx_freq_a, rx_freq_b;     /* a = main side, b = sub (rf_freq_select_active) */
extern volatile uint32_t tx_freq_a, tx_freq_b;
extern uint8_t *volatile cur_chan_rec;             /* main side's channel/VFO record */
extern uint8_t *volatile other_chan_rec;           /* sub side's channel/VFO record (name at +0x23, 16 bytes) */
extern void *volatile at1846_bus_sem;              /* OS_EVENT*: AT1846S bus */
uint32_t at1846_read_reg(uint32_t reg);
void at1846_write_reg(uint32_t reg, uint32_t val);
void at1846_vhf_frontend_set(int on);              /* unlocked: hold at1846_bus_sem */
void at1846_uhf_frontend_set(int on);
void at1846_profile_analog(void);                  /* unlocked: 12.5 kHz analog register profile, incl. page 1 (0x7F) */
void sides_reload_freqs(void);
void chan_apply(void);
/* --- Bluetooth module (UART4; docs/aprs.md "BLE data pipe") --- */
extern volatile uint8_t  bt_rxbuf[200];
extern volatile uint8_t  bt_rx_byte;           /* last UART4 byte (UART4_IRQHandler) */
void bt_uart4_rx_byte(void);
extern volatile uint8_t  bt_module_ok;         /* the board answered AT+VER? at boot */
extern volatile uint8_t  bt_data_len;          /* +DATA: payload length */
extern volatile uint8_t  bt_data_hdr;          /* +DATA: payload offset in bt_rxbuf */
extern volatile uint8_t  bt_q_count;           /* module commands queued, not yet sent */
extern void *volatile bt_q_sem;               /* OS_EVENT* bt_queue_cmd pends (no timeout) */
uint32_t OSSemAccept(void *sem);                /* non-blocking: count before the take, 0 = busy */
void bt_parse_at_response(void);
void bt_queue_cmd(uint32_t type, const char *cmd, uint32_t cmd_len, const uint8_t *payload, uint32_t payload_len);

/* --- channel scan (scanstay) --- */
extern volatile uint8_t  scan_state;           /* 0 off, 2 channel scan */
extern volatile uint8_t  scan_parked;          /* 1 = dwelling on activity */
extern volatile uint8_t  scan_idx;             /* scan_member_ch index; 0x32 = zone's selected channel */
extern volatile uint16_t scan_last_active_ch;  /* 0xFF = none */
extern volatile uint16_t scan_member_ch[50];
extern volatile uint16_t zone_a_chans[250];
extern volatile uint16_t zone_b_chans[250];
extern volatile uint8_t  zone_pos_a;
extern volatile uint8_t  zone_pos_b;
void scan_exit(void);
void scan_jump_last_active(void);

void settings_save_nand(void);                     /* radio_settings[0..0xEF] (+ zone channels) -> NAND 0x2500000 A/B */
void chan_rec_save_current(void);                  /* cur_chan_rec -> NAND (VFO block or its memory channel) */
void rf_cmd_post(uint32_t cmd);
void freq_10hz_to_bcd(uint32_t f, uint8_t *out);
void frontend_tune_pwm_write(uint32_t v);          /* RX tracking filter (TIM3 CCR1) */
extern volatile uint16_t rf_tune_cal_vhf[39], rf_tune_cal_220[6], rf_tune_cal_uhf[13];
void key_pf_vfo_mr(void);                          /* stock VF/MR toggle of the main side (screen 0/9 only) */

/* --- USB CDC link (docs/pc_link.md) --- */
extern volatile uint8_t  pc_buf[1024];             /* EP3 OUT packets land at [0..63] */
extern uint8_t usb_cdc_handle[];
extern volatile uint32_t usb_rx_pending_len;       /* low 16 bits = OUT packet length; stock clears it 32-bit */
extern volatile uint8_t  usb_rx_done;              /* OUT transfer complete, EP not re-armed yet */
extern volatile uint8_t  usb_dev_state;            /* 3 = configured */
extern volatile uint8_t  usb_tx_done;
extern volatile uint32_t usb_tx_len;
extern volatile uint8_t  powersave_active;
extern volatile uint16_t powersave_hold;
void usb_cdc_rx_arm(void *handle);
void usb_ep_tx_start(void *handle, uint32_t ep, const void *buf, uint32_t len);   /* copies the first packet at once */
void radio_quiesce_for_pc(void);

/* --- APRS TX (docs/aprs.md) --- */
extern volatile uint8_t  sig_seq_state;            /* != 0 while the AFSK frame is going out */
extern volatile uint8_t  aprs_tx_restore_after;
extern volatile uint8_t  aprs_tx_frame[500];       /* 0x7E, body, FCS, 0x7E; destroyed while sent */
extern volatile uint16_t aprs_tx_frame_len;        /* total incl. both flags */
extern volatile uint32_t aprs_tx_freq_10hz;
extern volatile uint8_t  aprs_preamble_flags;     /* APRS setting: flags before a frame */
extern volatile uint32_t tx_freq_10hz;
void aprs_build_tx_frame(void);

/* --- menus (docs/ui.md) --- */
extern const char *const *volatile list_items;
extern volatile uint32_t list_count;
extern volatile uint32_t list_cursor;
uint32_t menu_top_hide_count(uint32_t n);
uint32_t menu_top_vis_to_id(uint32_t vis);
void menu_goto_node(uint32_t node, uint32_t redraw);
extern volatile uint8_t  menu_icon_shift;          /* top-menu icon slot +1 for IDs >= 8 */
/* one menu row's icon: clears around it, blits the 16x16 RGB565 icon at SPI flash addr to (ix, iy) */
uint32_t menu_icon_row(int x0, int y, int w, int h, int ix, int iy, uint32_t addr);
void lcd_bus_put_byte(uint32_t b);                 /* LCD 8080 bus: caller drives CS PB12, RS PB10, WR PB13 */
void GPIO_SetBits(void *port, uint32_t pins);
void GPIO_ResetBits(void *port, uint32_t pins);
#define GPIOB ((void *)0x40010C00)
void status_bar_paint(void);                       /* top status row, screens < 0x0D */
uint32_t lcd_draw_text(uint32_t x, uint32_t y, int w, int h, int font, const char *s, int a7, int a8);
void lcd_fill_rect_rounded(uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1, uint32_t color);

/* --- uC/OS-II --- */
extern void *volatile OSTCBPrioTbl[64];
extern volatile uint32_t OSTime;                   /* 5 ms ticks since boot (also after a warm reset) */
void OSSemPend(void *ev, uint32_t timeout, uint8_t *err);
uint32_t OSSemPost(void *ev);
void OSTimeDly(uint32_t ticks);                    /* 5 ms ticks */
uint32_t OSTaskCreate(void (*task)(void *), void *arg, uint32_t *ptos, uint32_t prio);
#endif
