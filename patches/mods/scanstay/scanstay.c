/* scanstay: stopping a channel scan stays on the last channel that had activity.
 *
 * Stock (V4.00): during a channel scan (scan_state 2) Menu/OK runs scan_jump_last_active, which
 * selects scan_last_active_ch (in the current zone, else the first zone holding it, else a popup);
 * every other stop key runs scan_exit, which reverts to the zone's selected channel. This routes
 * ui_key_handler's scan_exit calls through the same jump when there was activity.
 *
 * scan_last_active_ch is only written where the *analog* squelch opens (scan_sq_activity), so when
 * the scan is parked right now (scan_parked: a DMR or analog signal) the parked channel is recorded
 * first. PTT (talkback / revert channel) and every non-key exit stay stock. */
#include "fw.h"

#define SCAN_CHANNEL  2
#define NONE          0xFF
#define SELECTED_SLOT 0x32      /* scan_idx: the zone's selected channel, not a list member */

static uint16_t parked_channel(void)
{
    if (scan_idx != SELECTED_SLOT)
        return scan_member_ch[scan_idx];
    return radio_settings[0x2C] ? zone_b_chans[zone_pos_b] : zone_a_chans[zone_pos_a];
}

void scanstay_exit(void)
{
    if (scan_state == SCAN_CHANNEL) {
        if (scan_parked) {
            uint16_t ch = parked_channel();
            if (ch != 0xFFFF)
                scan_last_active_ch = ch;
        }
        if (scan_last_active_ch != NONE) {
            scan_jump_last_active();
            if (scan_state == 0)
                return;             /* jumped */
            /* channel in no zone: stock showed its popup and kept scanning; stop the stock way */
        }
    }
    scan_exit();
}
