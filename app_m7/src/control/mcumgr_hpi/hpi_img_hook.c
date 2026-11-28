/*
 * Copyright (c) 2026 Protocentral Electronics
 * SPDX-License-Identifier: MIT
 *
 * Tell the indicator service an M7 image upload is in progress (L5 control).
 *
 * The stock MCUmgr img group does the upload; its DFU status hooks
 * (CONFIG_MCUMGR_GRP_IMG_STATUS_HOOKS) report each chunk. This callback only
 * observes -- it never rejects a chunk -- and the indicator keeps the update
 * pattern up while chunks keep arriving. The M4 and ESP32-C6 updates need no
 * hook: their services already report that they are busy.
 */

#include <zcbor_common.h>   /* must precede the mcumgr callback headers */

#include <zephyr/init.h>
#include <zephyr/kernel.h>
#include <zephyr/mgmt/mcumgr/mgmt/callbacks.h>
#include <zephyr/mgmt/mcumgr/grp/img_mgmt/img_mgmt_callbacks.h>

#include "services/indicator_service.h"

static enum mgmt_cb_return hpi_img_cb(uint32_t event, enum mgmt_cb_return prev_status,
				      int32_t *rc, uint16_t *group, bool *abort_more,
				      void *data, size_t data_size)
{
	ARG_UNUSED(prev_status);
	ARG_UNUSED(rc);
	ARG_UNUSED(group);
	ARG_UNUSED(abort_more);
	ARG_UNUSED(data);
	ARG_UNUSED(data_size);

	if (event == MGMT_EVT_OP_IMG_MGMT_DFU_STARTED ||
	    event == MGMT_EVT_OP_IMG_MGMT_DFU_CHUNK_WRITE_COMPLETE) {
		hpi_indicator_note_m7_update();
	}
	return MGMT_CB_OK;
}

static struct mgmt_callback hpi_img_hook = {
	.callback = hpi_img_cb,
	.event_id = MGMT_EVT_OP_IMG_MGMT_ALL,
};

static int hpi_img_hook_init(void)
{
	mgmt_callback_register(&hpi_img_hook);
	return 0;
}

SYS_INIT(hpi_img_hook_init, APPLICATION, CONFIG_APPLICATION_INIT_PRIORITY);
