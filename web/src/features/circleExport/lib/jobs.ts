import type { BackupJobStatus } from "../types";

/** How often to look again while an export or import runs. */
export const JOB_POLL_MS = 5000;

/** Whether an export or import is still queued or running. */
export function isActiveJob(status: BackupJobStatus) {
	return status === "pending" || status === "running";
}

export function hasActiveJob(items: { status: BackupJobStatus }[] | undefined) {
	return Boolean(items?.some((item) => isActiveJob(item.status)));
}
